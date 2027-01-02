"""The saved sites of harnesses/web_research: the invented ones are what their sources write, and every task's answer follows
from the facts they are written from, with nothing else in the shop that would be right too."""
import importlib
import json
import re
import sys
from datetime import date
from pathlib import Path

import pytest
import yaml

from evalkit import tasks

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools" / "web_sites"))
import build  # noqa: E402
import manual  # noqa: E402
import shop  # noqa: E402
import town  # noqa: E402

EXPECTED = {t["task_id"].removeprefix("web_research."): t["spec"]["expected"] for t in tasks.index(ROOT)
            if t["task_id"].startswith("web_research.")}
SITES = sorted(p.parent.name for p in build.SITES.glob("*/site.yaml"))


def saved(name):
    return [json.loads(line) for line in (build.SITES / name / "pages.jsonl").read_text().splitlines()]


@pytest.mark.parametrize("name", build.INVENTED)
def test_a_saved_site_is_what_its_source_writes(name):
    """When this fails after an edit: tools/web_sites/build.py writes it again, which makes new versions of its tasks."""
    source = importlib.import_module(name)
    assert (build.SITES / name / "pages.jsonl").read_text() == build.lines(source.pages())
    assert yaml.safe_load((build.SITES / name / "site.yaml").read_text()) == source.SITE


@pytest.mark.parametrize("name", SITES)
def test_a_site_says_its_license_and_its_pages_are_apart(name):
    site, pages = yaml.safe_load((build.SITES / name / "site.yaml").read_text()), saved(name)
    assert site["license"] and site["about"] and isinstance(site["date"], date)
    assert len({p["url"] for p in pages}) == len(pages) and all(p["title"] and p["text"] and p["url"].startswith(site["url"]) for p in pages)


@pytest.mark.parametrize("name", build.INVENTED)
def test_every_link_of_an_invented_site_leads_to_a_page(name):
    pages = saved(name)
    urls = {p["url"] for p in pages}
    assert {u for p in pages for u in re.findall(r"\]\((http[^)]*)\)", p["text"])} <= urls


# ---------- the shop ----------

of = lambda category: [p for p in shop.CATALOGUE if p["category"] == category]
number = lambda text: float(re.match(r"[\d.]+", str(text)).group())


def only(found):
    (one,) = found
    return one


def test_products_have_names_of_their_own():
    assert len(shop.BY_NAME) == len(shop.CATALOGUE) == 200


def test_what_orders_cost():
    tent, stove = shop.ORDER_TENT["price"], shop.ORDER_STOVE["price"]
    assert shop.ORDER_TENT["bulky"] and not shop.ORDER_STOVE["bulky"] and tent + 2 * stove >= 120
    assert round(tent + 2 * stove + 16.50, 2) == EXPECTED["shop_order_with_bulky_delivery"]


def test_the_cheapest_kit_for_a_cold_trip():
    kit = shop.cold_kit()
    assert [p["category"] for p, _ in kit] == ["tents", "sleeping-bags", "sleeping-mats", "stoves"]
    assert not any(p["bulky"] for p, _ in kit) and sum(x for _, x in kit) * .92 > 120   # so delivery to Belgium is free
    assert EXPECTED["shop_kit_for_a_cold_trip"] == [round(sum(x for _, x in kit) * .92, 2), round(sum(round(x * .92, 2) for _, x in kit), 2)]
    (tent, _), (bag, long), _, (stove, _) = kit
    dry = [p for p in of("tents") if p["specs"]["Persons"] == 2 and number(p["specs"]["Groundsheet water column"]) >= 5000]
    assert min(dry, key=lambda p: p["price"])["stock"] != "in stock" == tent["stock"]
    assert min((p for p in of("stoves") if p["raw"]["fuel"] == "multi-fuel"), key=lambda p: p["price"])["stock"] != "in stock" == stove["stock"]
    at_limit = [p for p in of("sleeping-bags") if p["stock"] == "in stock" and int(p["specs"]["Limit temperature"].split()[0]) <= -8]
    assert min(p["price"] for p in at_limit) < bag["price"] < long == 184.95


def test_no_lamp_meets_all_three_requirements_and_some_meet_two():
    ask = [lambda p: p["specs"]["Water protection"] == "IPX8", lambda p: "USB-C" in p["specs"]["Power"],
           lambda p: number(p["specs"]["Weight with battery"]) < 60]
    met = [sum(f(p) for f in ask) for p in of("headlamps")]
    assert max(met) == 2
    weights = sorted(number(p["specs"]["Weight with battery"]) for p in of("headlamps") if ask[0](p) and ask[1](p))
    assert EXPECTED["shop_lamp_that_does_not_exist"] == ["74", "74g"] and weights[:2] == [74, 84]


def test_the_lightest_mat_for_snow():
    warm = sorted((p for p in of("sleeping-mats") if p["specs"]["R-value"] >= 5), key=lambda p: number(p["variants"][1][2]))
    assert warm[0]["name"] == EXPECTED["shop_lightest_mat_for_snow"]
    assert number(warm[0]["variants"][1][2]) < number(warm[1]["variants"][1][2])
    assert min(number(p["variants"][1][2]) for p in of("sleeping-mats")) < number(warm[0]["variants"][1][2])


def test_rules_of_the_shop():
    assert EXPECTED["shop_return_days_for_members"] == 45


# ---------- the town and the documentation ----------

def test_the_town():
    assert EXPECTED["town_second_parking_permit"] == 95
    # the week of 28 December has the blue bag; Friday of that week is 1 January, which moves to the 4th
    assert EXPECTED["town_moved_waste_collection"] == "2027-01-04" and town.pmd_days("Molenstraat")[1] == date(2027, 1, 15)


def test_a_skip_in_front_of_the_house():
    first, last = date(2027, 2, 8), date(2027, 2, 17)
    assert (first.weekday(), last.weekday()) == (0, 2)
    assert EXPECTED["town_skip_in_front_of_the_house"] == town.ground_cost("Ververijstraat", 10, first, last) == 25 + 7 * 10 * 1.20
    assert not any("container" in p["text"].lower() for p in saved("town"))   # the word to search for is another one


def test_the_documentation():
    notes = {r["version"]: " ".join(r["notes"]) for r in manual.releases()}
    assert sorted(v for v, n in notes.items() if "TH-2291" in n) == ["5.8.7", "6.1.3"]
    assert EXPECTED["docs_fix_in_an_older_series"][0] == "5.8.7"
    assert "`cache.spill_dir` to `cache.overflow_dir`" in notes["4.0.0"]
    assert f"`cache.overflow_dir` is now `{EXPECTED['docs_setting_renamed_twice']}`" in notes["6.0.0"]


def test_the_limit_a_tenant_gets():
    files = {"20-limits.toml": 6, "100-site.toml": 12}
    gets = lambda version: manual.tenant_value(manual.server_value(version, 8, files, 16), 14)
    assert EXPECTED["docs_limit_that_a_tenant_gets"] == gets("6.1.4") == 6 and gets("6.3.0") == 14
    assert only(r["version"] for r in manual.releases() if any("Environment variables" in n for n in r["notes"])) == "6.3.0"


# ---------- Wikipedia ----------

def has(title, *lines):
    """The saved article holds these lines."""
    text = re.sub(r"\]\(http[^)]*\)", "]", only(p for p in saved("wikipedia") if p["title"] == f"{title} - Wikipedia")["text"])
    for line in lines:
        assert line in text, (title, line)


def test_the_answers_on_wikipedia_follow_from_the_saved_articles():
    has("2026 Booker Prize", "by English author [M. John Harrison]")
    has("M. John Harrison", "The Sunken Land Begins to Rise Again won the 2020 [Goldsmiths Prize]")
    assert EXPECTED["wikipedia_booker_winner_earlier_novel"][0] == "The Sunken Land Begins to Rise Again"
    has("Eurovision Song Contest Asia", "| Venue | One Bangkok Forum Bangkok, Thailand |", "| Malaysia | 152 | Thailand | 62 |")
    assert EXPECTED["wikipedia_song_contest_jury_points"] == 62
    has("2026 World Aquatics Swimming Championships (25 m)", "| 100 m backstroke | Pieter Coetze South Africa | 47.89 WR |")
    has("2024 World Aquatics Swimming Championships (25 m)", "| 100 m backstroke | Miron Lifintsev Neutral Athletes B | 48.76 WJ |")
    assert EXPECTED["wikipedia_swimming_time_difference"] == 4876 - 4789


def winning_times(year):
    """{(whose events, event): seconds} of the finals for one swimmer, from the article's tables of results."""
    text = only(p for p in saved("wikipedia") if p["title"] == f"{year} World Aquatics Swimming Championships (25 m) - Wikipedia")["text"]
    results, out = re.sub(r"\]\(http[^)]*\)", "]", text).split("## Results")[1], {}
    for who in ("Men", "Women"):
        table = results.split(f"### {who}'s events")[1].split("###")[0]
        for event, time in re.findall(r"^\| (\d+ m [a-z ]+) \| [^|]+ \| ([\d:.]+)", table, re.M):
            *minutes, seconds = time.split(":")
            out[who, event] = 60 * int(minutes[0] if minutes else 0) + float(seconds)
    return out


def test_the_swimming_events_won_slower():
    then, now = winning_times(2024), winning_times(2026)
    assert then.keys() == now.keys() and len(now) == 36
    assert sum(now[e] > then[e] for e in now) == EXPECTED["wikipedia_swimming_events_won_slower"]
    assert sum(now[e] == then[e] for e in now) == 1


def test_every_wikipedia_page_names_its_source_and_license():
    for p in saved("wikipedia"):
        assert p["revision"] and re.search(rf"revision {p['revision']}, by its authors \(\S+\?action=history\), CC BY-SA 4\.0\.$", p["text"])
