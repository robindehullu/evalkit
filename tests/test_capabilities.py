"""What a leaderboard compares when the person switches a capability (support.CAPABILITIES) on or off: on = its questions
count and models without it are left out; off = its questions are dropped. Every model shown has the same questions."""
import contextlib
import dataclasses
import sqlite3
import sys
from pathlib import Path

import pytest

from evalkit import support

sys.path.insert(0, str(Path(__file__).parent))
from test_dashboard_http import client, dash  # noqa: E402,F401  (fixtures)
from test_views_board import lb as suite_board, long_doc, vision_suite  # noqa: E402,F401


def lb(client, suite="core", query=""):
    return suite_board(client, suite, query)


def on(d):
    return {c["name"]: c["on"] for c in d["capabilities"]}


def board(client, **q):
    """The combined board as the server gives it by default (test_views_board's asks for short context)."""
    from urllib.parse import urlencode
    status, d = client.get("/api/combined?" + urlencode(q))
    assert status == 200, d
    return d


def ids(d):
    return sorted(t["task_id"] for t in d["tasks"])


PLAIN = ["knowledge.capital", "math.add", "math.mul", "math.old", "writing.essay"]


def test_the_default_is_long_context_without_vision(client):
    d = lb(client)
    assert on(d) == {"vision": False, "long_context": True}
    assert ids(d) == sorted([*PLAIN, "long_context.doc"])
    assert [r["config"] for r in d["rows"]] == ["beta"]
    assert {c["config"]: c["why"] for c in d["cannot_take"]} == {
        "alpha": "prompt does not fit in its 4k context", "gamma": "prompt does not fit in its 8k context"}
    c = board(client)
    assert on(c) == on(d) and c["pool"] == 6
    assert [x["config"] for x in c["configs"]] == ["beta"]
    assert {x["config"] for x in c["left_out"]} == {"alpha", "gamma"}


def test_short_context_drops_the_long_questions_and_keeps_every_model(client):
    d = lb(client, "core", "capabilities=")
    assert ids(d) == PLAIN and d["n_tasks"] == 5
    assert sorted(r["config"] for r in d["rows"]) == ["alpha", "beta", "gamma"] and d["cannot_take"] == []
    assert {r["expected"] for r in d["rows"]} == {10}   # the same for every model
    assert not {"vision", "long_context"} & set(d["categories"])
    c = board(client, capabilities="")
    assert c["pool"] == 5 and [x["config"] for x in c["configs"]] == ["alpha", "beta", "gamma"] and c["left_out"] == []


def test_vision_counts_the_images_and_drops_models_without_it(client):
    d = lb(client, "core", "capabilities=vision")
    assert ids(d) == sorted([*PLAIN, "vision.count"]) and [r["config"] for r in d["rows"]] == ["beta"]
    assert {c["why"] for c in d["cannot_take"]} == {"no vision"}
    c = board(client, capabilities="vision")
    assert c["pool"] == 6 and [m["config"] for m in c["models"]] == ["beta"]


def test_images_do_not_move_a_score_while_vision_is_off(client, dash):
    def scores():
        return ({m["config"]: m["score"] for m in board(client, capabilities="")["models"]},
                {r["config"]: (r["score"], r["task_duration_s"], r["tokens"]) for r in lb(client, "core", "capabilities=")["rows"]})
    before = scores()
    with contextlib.closing(sqlite3.connect(dash.DB)) as con, con:
        con.execute("UPDATE grade SET score = 0 WHERE sample_id IN (27, 28)")   # beta's image answers
        con.execute("UPDATE sample SET duration_s = 9999, gen_tokens = 9999 WHERE id IN (27, 28)")
    assert scores() == before


@pytest.fixture
def dutch(dash):
    """knowledge.capital as a question in Dutch, which the maker of alpha's and gamma's model does not list."""
    with contextlib.closing(sqlite3.connect(dash.DB)) as con, con:
        con.execute("UPDATE task_version SET spec = json_set(spec, '$.language', 'nl') WHERE task_id = 'knowledge.capital'")
        con.execute("""UPDATE config SET languages = '["en"]' WHERE name IN ('alpha', 'gamma')""")


def test_other_languages_count_by_default_and_leave_out_the_models_without_them(client, dutch):
    d = lb(client, "core", "capabilities=language")
    assert on(d) == {"vision": False, "long_context": False, "language": True}
    assert ids(d) == PLAIN and [r["config"] for r in d["rows"]] == ["beta"]
    assert {c["config"]: c["why"] for c in d["cannot_take"]} == {"alpha": "no Dutch", "gamma": "no Dutch"}
    assert on(lb(client))["language"] and on(board(client))["language"]
    c = board(client, capabilities="language")
    assert [x["config"] for x in c["configs"]] == ["beta"] and {x["config"] for x in c["left_out"]} == {"alpha", "gamma"}


def test_other_languages_switched_off_are_dropped_for_every_model(client, dutch):
    d = lb(client, "core", "capabilities=")
    assert ids(d) == [t for t in PLAIN if t != "knowledge.capital"]
    assert sorted(r["config"] for r in d["rows"]) == ["alpha", "beta", "gamma"] and d["cannot_take"] == []


def test_a_dropped_question_is_no_gap(client):
    c = {x["config"]: x for x in board(client, capabilities="", suites="core")["configs"]}
    core = next(g for g in c["beta"]["gaps"] if g["suite"] == "core")
    assert core["askable"] == 10


def test_a_suite_of_only_images_keeps_vision_on(client, vision_suite):
    d = lb(client, vision_suite, "capabilities=")
    assert [(c["name"], c["on"], c["fixed"]) for c in d["capabilities"]] == [("vision", True, True)]
    assert [r["config"] for r in d["rows"]] == ["beta"]


def test_a_suite_without_such_questions_offers_no_switch_and_drops_no_model(client):
    d = lb(client, "extra")
    assert d["capabilities"] == [] and sorted(r["config"] for r in d["rows"]) == ["alpha", "beta", "gamma"]


def test_every_question_with_na_is_what_the_results_tab_asks_for(client):
    d = lb(client, "core", "questions=all")
    assert d["n_tasks"] == 7 and d["capabilities"] == [] and sorted(r["config"] for r in d["rows"]) == ["alpha", "beta", "gamma"]


@pytest.mark.parametrize("path", ["/api/leaderboard?suite=core&capabilities=smell", "/api/combined?capabilities=smell",
                                  "/api/leaderboard?suite=core&questions=some"])
def test_an_unknown_capability_is_400(client, path):
    assert client.get(path)[0] == 400


def test_a_new_capability_needs_only_its_entry(monkeypatch):
    """The rule, the n/a SQL and what a question needs all come from support.CAPABILITIES."""
    sound = dataclasses.replace(support.CAPABILITIES["vision"], label="Sound", needs=lambda tv: f"({tv}.sound)",
                                lacks=lambda cs, tv: f"({tv}.sound AND NOT {cs}.hears)", why=lambda cs, tv: "'no hearing'")
    monkeypatch.setitem(support.CAPABILITIES, "sound", sound)
    why, kind = support.na_sql("cs", "tv")
    assert "no hearing" in why and "'sound'" in kind and "tv.sound" in support.needs_json_sql("tv")
    pick = support.pick({"sound"}, [["sound"], []])
    assert pick.counts(["sound"]) and support.pick(set(), [["sound"], []]).off == ["sound"]


def test_a_question_that_needs_two_capabilities_counts_only_with_both():
    asked = [["vision", "long_context"], []]
    assert support.pick({"vision", "long_context"}, asked).counts(asked[0])
    assert not support.pick({"vision"}, asked).counts(asked[0])
