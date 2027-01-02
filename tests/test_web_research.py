"""The web_research harness: its search engine, its page reader, what a model's odd calls do, and how an answer gets from the
model to the grade. Nothing opens a connection."""
import json
import socket
from datetime import date
from pathlib import Path

import pytest
import yaml

from conftest import harness_task
from evalkit import graders, harness, runner, tasks
from test_harness_grading import Model, calls, text

ROOT = Path(__file__).resolve().parent.parent
WEB = harness.module(ROOT, "web_research")
SITES = ROOT / "harnesses/web_research/sites"
TASKS = [t for t in tasks.index(ROOT) if (t["spec"].get("harness") or {}).get("name") == "web_research"]
LONG = "\n".join(f"Line {n} of the long page." for n in range(1000))
PAGES = [
    ("https://a.example", "Home", "See [the rates](https://a.example/Rates_2027)."),
    ("https://a.example/Rates_2027", "Rates", "A swim costs 4 euro. Café Sølen is next door."),
    ("https://a.example/long", "Long", LONG),
    *((f"https://a.example/n/{n}", f"Note {n}", "An elephant walked by.") for n in range(11)),
]


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    folder = tmp_path_factory.mktemp("sites") / "a"
    folder.mkdir()
    (folder / "site.yaml").write_text(yaml.safe_dump({"title": "A", "url": "https://a.example", "date": date(2027, 1, 1)}))
    (folder / "pages.jsonl").write_text("".join(json.dumps({"url": u, "title": t, "text": x}) + "\n" for u, t, x in PAGES))
    return WEB.web.Web((folder,))


@pytest.fixture
def browser(site):
    return WEB.Browser(site, {"tool_errors": 0, "searches": [], "opened": []})


def test_a_search_gives_title_url_and_text(browser):
    said = browser.call("search", {"query": "what does a swim cost?"})
    assert said.startswith("Results 1-") and "1. Rates\n   https://a.example/Rates_2027\n   A swim costs 4 euro." in said
    assert browser.st["searches"] == ["what does a swim cost?"]


def test_results_come_in_pages_and_always_in_the_same_order(browser):
    first, second = (browser.call("search", {"query": "elephant", "page": n}) for n in (1, 2))
    assert first.startswith("Results 1-8 of 11:") and second.startswith("Results 9-11 of 11:")
    assert browser.call("search", {"query": "elephant", "page": 3}) == "No more results."
    assert browser.call("search", {"query": "elephant"}) == first
    assert browser.call("search", {"query": "zebra"}) == "No results."


@pytest.mark.parametrize("query", ['"', "a AND", "NEAR(", "swim -euro", "title:rates", "*", "l'eau", "')--"])
def test_no_query_breaks_the_search(browser, query):
    assert browser.call("search", {"query": query}).startswith(("Results", "No results"))


def test_accents_and_word_endings_do_not_matter(browser):
    assert "Rates" in browser.call("search", {"query": "cafe"}) and "Rates" in browser.call("search", {"query": "swimming"})


@pytest.mark.parametrize("url", ["https://a.example/Rates_2027", "http://www.a.example/Rates_2027/", "a.example/Rates_2027",
                                 "/Rates_2027", "Rates_2027", "https://a.example/Rates%202027#top", "https://A.example/Rates_2027?x=1"])
def test_a_page_opens_by_any_form_of_its_address(browser, url):
    assert "A swim costs 4 euro." in browser.call("open_page", {"url": url})
    assert browser.st["opened"] == ["https://a.example/Rates_2027"]


def test_a_long_page_comes_in_parts_that_lose_nothing(browser):
    parts = WEB.split(LONG)
    assert len(parts) > 2 and "".join(parts) == LONG and max(map(len, parts)) <= WEB.web.PART
    said = browser.call("open_page", {"url": "/long", "part": 2})
    assert f"(part 2 of {len(parts)})" in said and said.endswith(parts[1])
    assert browser.call("open_page", {"url": "/long", "part": 99}) == f"error: this page has {len(parts)} parts"


@pytest.mark.parametrize("name, args", [("search", {}), ("search", {"query": 3}), ("search", {"query": " "}), ("search", {"query": "a", "page": 0}),
                                        ("search", {"query": "a", "page": "x"}), ("open_page", {}), ("open_page", {"url": ["a"]}),
                                        ("open_page", {"url": "https://b.example"}), ("open_page", {"url": "/long", "part": -1}),
                                        ("open_page", {"url": "http://[bad"}), ("browse", {})])
def test_an_odd_call_is_an_error_the_model_can_read(browser, name, args):
    assert browser.call(name, args).startswith("error: ")
    assert browser.st["tool_errors"] == 1


@pytest.mark.parametrize("n", [2, 2.0, "2"])
def test_a_number_may_come_as_text(browser, n):
    assert browser.call("search", {"query": "elephant", "page": n}).startswith("Results 9")


# ---------- from the model to the grade ----------

FIND = "web_research.shop_order_with_bulky_delivery"


class Talker(Model):
    def last_text(self):
        return "571,35 euros"


def run(*replies, task_id=FIND):
    spec = harness_task(task_id)
    model = Talker(*replies)
    return WEB.run(model, None, spec["prompt"], harness.settings(ROOT, spec["harness"])), model


def grade(rec, task_id=FIND):
    spec = harness_task(task_id)
    sample = {"content": rec["content"], "ended_by": "model", "extra": json.dumps({"harness_record": rec})}
    return graders.REGISTRY["value"](sample, None, spec["grader"], spec["expected"])[1]


def test_what_the_model_gives_to_finish_is_the_answer(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", lambda *a: pytest.fail("opened a connection"))
    rec, model = run(calls(("search", {"query": "Dovrelund Storm 4"})), calls(("open_page", {"url": "/products/dovrelund-storm-4"})),
                     calls(("finish", {"answer": "571.35"})))
    assert "This is a bulky article" in model.said[-1]
    assert (rec["content"], rec["stop"], rec["turns"], len(rec["searches"]), len(rec["opened"])) == ("571.35", "finish", 3, 1, 1)
    assert grade(rec)


def test_an_answer_that_is_a_number_in_json_counts():
    assert grade(run(calls(("finish", {"answer": 571.35})))[0])


def test_an_answer_in_the_last_message_counts():
    rec, _ = run(text("571,35 euros"))
    assert rec["stop"] == "stopped without finish" and grade(rec)


def test_finish_without_an_answer_is_no_answer_of_its_own():
    assert run(calls(("finish", {})))[0]["content"] == "571,35 euros"


def test_the_record_of_a_lookup_is_an_answer_and_a_lost_server_an_error():
    rec = {**run(calls(("finish", {"answer": "571.35"})))[0], "tokens": 5}
    row = runner.harness_row(rec)
    assert (row["status"], row["content"], row["ended_by"]) == ("ok", "571.35", "model")
    assert runner.harness_row({**rec, "stop": "error: gone"}, runner.ServerUnavailable("gone"))["status"] == "error"
    assert runner.harness_row({**rec, "stop": "http 400: too long"}, runner.ContextFull("too long"))["status"] == "ok"   # after it had worked


# ---------- the tasks ----------

@pytest.mark.parametrize("t", TASKS, ids=lambda t: t["task_id"])
def test_a_task_names_its_site_and_accepts_its_own_answer(t):
    spec = t["spec"]
    sites = harness.settings(ROOT, spec["harness"])["sites"]
    assert sites and all((SITES / s / "pages.jsonl").is_file() for s in sites)
    for right in spec["expected"] if isinstance(spec["expected"], list) else [spec["expected"]]:
        for said in (str(right), f"**{right}**", f" {right}."):
            assert grade({"content": said, "stop": "finish"}, t["task_id"]), said
    for wrong in ("", "—", "I could not find it", *spec["grader"].get("not", [])):
        assert not grade({"content": wrong, "stop": "finish"}, t["task_id"]), wrong


def test_a_changed_page_makes_a_new_version_of_the_tasks_of_its_site_only(tmp_path):
    import shutil
    shutil.copytree(ROOT / "harnesses", tmp_path / "harnesses", ignore=shutil.ignore_patterns("__pycache__"))
    shop, town = ({"name": "web_research", "settings": {"sites": [s]}} for s in ("shop", "town"))
    before = harness.files(tmp_path, shop), harness.files(tmp_path, town)
    assert before[0]["harness:harnesses/web_research/sites/shop"].startswith("sha256:")
    assert max(map(len, before[0].values())) < 20_000, "a version holds the hash of a site, not its pages"
    with open(tmp_path / "harnesses/web_research/sites/shop/pages.jsonl", "a") as f:
        f.write("\n")
    after = harness.files(tmp_path, shop), harness.files(tmp_path, town)
    assert after[0] != before[0] and after[1] == before[1]


def test_a_whole_task_goes_through_evalkits_own_requests(monkeypatch):
    """harness.run with a stand-in for the server: the tools reach it, and the record becomes a graded answer."""
    import types

    from conftest import answer_harness
    steps = [("search", {"query": "Dovrelund Storm 4"}), ("open_page", {"url": "https://www.fjelltorp-outdoor.example/products/dovrelund-storm-4"}),
             ("finish", {"answer": "€ 571.35"})]
    seen = []

    def post(path, body):
        if "messages" not in body or "chat" not in path:
            return {"tokens": [1] * 50, "prompt": "x", "input_tokens": 50}
        seen.append(body)
        name, args = steps[len(seen) - 1]
        call = {"id": "c1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
        return {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [call]}, "finish_reason": "tool_calls"}],
                "usage": {"prompt_tokens": 9, "completion_tokens": 5}, "timings": {"prompt_n": 9, "predicted_n": 5, "prompt_ms": 1, "predicted_ms": 1}}

    answer_harness(monkeypatch, post)
    srv = types.SimpleNamespace(base="http://127.0.0.1:9", url="http://127.0.0.1:9/v1/chat/completions")
    _, rec, failure = harness.run(ROOT, srv, {"name": "stub", "engine": "external", "url": srv.url, "served_model": "stub"},
                                  harness_task(FIND), {"seed": 1}, 1)
    assert failure is None and len(seen) == 3
    assert [t["function"]["name"] for t in seen[0]["tools"]] == ["search", "open_page", "finish"]
    assert "Today is 1 January 2027." in seen[0]["messages"][0]["content"]
    row = runner.harness_row(rec, failure)
    assert (row["status"], row["content"], row["ended_by"]) == ("ok", "€ 571.35", "model") and grade(row)
