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


def test_the_cheapest_light_tent():
    two = [p for p in of("tents") if p["specs"]["Persons"] == 2 and number(p["specs"]["Groundsheet water column"]) >= 5000]
    fit = sorted((p for p in two if number(p["specs"]["Weight"]) < 1700), key=lambda p: p["price"])
    assert fit[0]["name"] == EXPECTED["shop_cheapest_light_tent"] and fit[0]["price"] < fit[1]["price"]
    assert min(two, key=lambda p: p["price"]) is not fit[0]   # the cheapest is too heavy


def test_versions_stock_and_successor():
    long = only(v for v in shop.LONG_BAG["variants"] if v[0] == "Long")
    assert number(long[2]) == EXPECTED["shop_long_version_weight"] != number(shop.LONG_BAG["variants"][1][2])
    assert only(v for v in shop.CLUB_PACK["variants"][1:] if v[1] == "in stock")[0] == EXPECTED["shop_colour_in_stock"]
    assert number(shop.NEW_LAMP["specs"]["Runtime at 30 lumens"]) == EXPECTED["shop_successor_of_discontinued_lamp"]
    assert shop.GONE_LAMP not in shop.BY_NAME


def test_what_orders_cost():
    tent, stove, pack = shop.ORDER_TENT["price"], shop.ORDER_STOVE["price"], shop.CLUB_PACK["price"]
    assert shop.ORDER_TENT["bulky"] and not shop.ORDER_STOVE["bulky"] and tent + 2 * stove >= 120
    assert round(tent + 2 * stove + 16.50, 2) == EXPECTED["shop_order_with_bulky_delivery"]
    assert pack * shop.CLUB_DISCOUNT > 10 and round(pack * 0.92, 2) == EXPECTED["shop_club_price_or_voucher"]


def test_no_lamp_meets_all_three_requirements_and_some_meet_two():
    ask = [lambda p: p["specs"]["Water protection"] == "IPX8", lambda p: "USB-C" in p["specs"]["Power"],
           lambda p: number(p["specs"]["Weight with battery"]) < 60]
    met = [sum(f(p) for f in ask) for p in of("headlamps")]
    assert max(met) == 2 and EXPECTED["shop_lamp_that_does_not_exist"] == "none"


def test_the_power_bank_for_a_flight():
    big = [p for p in of("power-banks") if p["raw"]["mah"] >= 20000 and p["raw"]["watt"] >= 45]
    allowed = [p for p in big if shop.watt_hours(p) <= shop.PLANE_WH]
    assert min(p["price"] for p in allowed) == EXPECTED["shop_power_bank_for_a_flight"] > min(p["price"] for p in big)


def test_the_lightest_mat_for_snow():
    warm = sorted((p for p in of("sleeping-mats") if p["specs"]["R-value"] >= 5), key=lambda p: number(p["variants"][1][2]))
    assert warm[0]["name"] == EXPECTED["shop_lightest_mat_for_snow"]
    assert number(warm[0]["variants"][1][2]) < number(warm[1]["variants"][1][2])
    assert min(number(p["variants"][1][2]) for p in of("sleeping-mats")) < number(warm[0]["variants"][1][2])


def test_rules_of_the_shop():
    assert EXPECTED["shop_return_days_for_members"] == 45 and EXPECTED["shop_warranty_on_a_zip"] == 2 < shop.BRANDS["Aldra"]
    assert EXPECTED["shop_spare_poles_by_year"] == "SP-4471"
    page = only(p for p in saved("shop") if p["url"].endswith("/help/spare-poles"))["text"]
    assert f"| {shop.REVISED_TENT['name']} | 2024 and before | SP-4471 |" in page


# ---------- the town and the documentation ----------

def test_the_town():
    assert EXPECTED["town_recycling_centre_winter_hours"][0] == "14:00" and date(2027, 1, 16).weekday() == 5
    assert EXPECTED["town_rubble_cost"] == 2 * 28.5 + 2 * 9
    assert EXPECTED["town_second_parking_permit"] == 95
    # the week of 28 December has the blue bag; Friday of that week is 1 January, which moves to the 4th
    assert EXPECTED["town_moved_waste_collection"] == "2027-01-04" and town.pmd_days("Molenstraat")[1] == date(2027, 1, 15)


def test_the_documentation():
    notes = {r["version"]: " ".join(r["notes"]) for r in manual.releases()}
    assert only(v for v, n in notes.items() if "now 900 seconds" in n) == EXPECTED["docs_release_that_changed_a_default"][0]
    assert sorted(v for v, n in notes.items() if "TH-2291" in n) == ["5.8.7", "6.1.3"]
    assert EXPECTED["docs_fix_in_an_older_series"][0] == "5.8.7"
    assert "`cache.spill_dir` to `cache.overflow_dir`" in notes["4.0.0"]
    assert f"`cache.overflow_dir` is now `{EXPECTED['docs_setting_renamed_twice']}`" in notes["6.0.0"]
    assert EXPECTED["docs_memory_with_a_module"] == 4 + 3


# ---------- Wikipedia ----------

def has(title, *lines):
    """The saved article holds these lines."""
    text = re.sub(r"\]\(http[^)]*\)", "]", only(p for p in saved("wikipedia") if p["title"] == f"{title} - Wikipedia")["text"])
    for line in lines:
        assert line in text, (title, line)


def test_the_answers_on_wikipedia_follow_from_the_saved_articles():
    has("2026 New York City Marathon", "| Men | Andreas Almgren (2:06:01) |")
    has("Andreas Almgren", "| Born | 12 June 1995 |")
    assert EXPECTED["wikipedia_marathon_winner_birth_date"] == "1995-06-12"
    has("2026 Booker Prize", "by English author [M. John Harrison]")
    has("M. John Harrison", "The Sunken Land Begins to Rise Again won the 2020 [Goldsmiths Prize]")
    assert EXPECTED["wikipedia_booker_winner_earlier_novel"][0] == "The Sunken Land Begins to Rise Again"
    has("Route du Rhum", "The current record is 6d 13h 27m 40s", "2022 record of 6d 19h 47m 25s")
    assert EXPECTED["wikipedia_sailing_record_margin"] == (19 * 3600 + 47 * 60 + 25) - (13 * 3600 + 27 * 60 + 40)
    has("MLS Cup 2026", "| Attendance | 54,620 |")
    has("MLS Cup 2025", "| Attendance | 21,556 |")
    assert EXPECTED["wikipedia_attendance_difference"] == 54620 - 21556
    has("Eurovision Song Contest Asia", "| Venue | One Bangkok Forum Bangkok, Thailand |", "| Malaysia | 152 | Thailand | 62 |")
    assert EXPECTED["wikipedia_song_contest_jury_points"] == 62
    has("World Chess Championship 2026", "| | Rating: 2710 (World No. 26) | Rating: 2782 (World No. 4) |")
    assert EXPECTED["wikipedia_chess_rating_gap"] == 2782 - 2710
    has("2026 World Aquatics Swimming Championships (25 m)", "| 100 m backstroke | Pieter Coetze South Africa | 47.89 WR |")
    has("2024 World Aquatics Swimming Championships (25 m)", "| 100 m backstroke | Miron Lifintsev Neutral Athletes B | 48.76 WJ |")
    assert EXPECTED["wikipedia_swimming_time_difference"] == 4876 - 4789
    has("113th Grey Cup", "; Montreal Alouettes 10 7 7 6 30 ; Edmonton Elks 7 14 10 6 37")
    assert EXPECTED["wikipedia_grey_cup_second_half"] == 7 + 6


def test_every_wikipedia_page_names_its_source_and_license():
    for p in saved("wikipedia"):
        assert p["revision"] and re.search(rf"revision {p['revision']}, by its authors \(\S+\?action=history\), CC BY-SA 4\.0\.$", p["text"])
