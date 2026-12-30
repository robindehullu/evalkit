"""Score over duration (evalkit/curve.py): the score a model reaches when an answer only counts if it finished within x
seconds, who leads at which x, and the same numbers on the suite board and the combined board."""
import sqlite3

import pytest

from evalkit import combined, curve
from test_dashboard_http import client, dash  # noqa: F401  (fixtures)
from test_views_board import long_prompt
from test_task_duration import timed  # noqa: F401  (beta's answers in core with durations; one has none)


# ---------- the rule ----------

def test_an_answer_counts_from_the_moment_it_finished():
    c = curve.curve([(10, .5), (2, .25), (30, 0), (10, .125)])
    assert c == [[2, .25], [10, .875]]   # one step per duration, none for an answer that adds nothing
    assert [curve.at(c, x) for x in (1.99, 2, 9.99, 10, 1e9)] == [0, .25, .25, .875, .875]
    assert curve.at(c, None) == .875     # no limit


def test_nothing_solved_is_a_flat_line_and_a_missing_duration_is_no_line():
    assert curve.curve([(5, 0)]) == [] and curve.at([], 5) == curve.at([], None) == 0
    assert curve.curve([]) is None
    assert curve.curve([(5, .5), (None, .5)]) is None and curve.at(None, 5) is None


# ---------- who leads ----------

def test_the_lead_changes_only_when_another_is_more_than_a_point_ahead():
    a, b = [[1, .5], [100, .9]], [[2, .505], [5, .52], [50, .8]]
    assert curve.leads({"a": a, "b": b}) == [
        {"config": "a", "from": 1, "to": 5}, {"config": "b", "from": 5, "to": 100}, {"config": "a", "from": 100, "to": None}]


def test_sections_have_no_gaps_and_a_model_without_a_curve_is_in_none():
    s = curve.leads({"a": [[3, .1], [9, .2]], "b": [[4, .5]], "none": None, "zero": []})
    assert s[0]["from"] == 3 and s[-1]["to"] is None
    assert all(p["to"] == q["from"] for p, q in zip(s, s[1:]))
    assert {p["config"] for p in s} == {"a", "b"}
    assert curve.leads({"none": None, "zero": []}) == []


def test_equal_starts_go_to_the_one_that_ends_higher():
    assert curve.leads({"a": [[1, .5]], "b": [[1, .5], [2, .505]]}) == [{"config": "b", "from": 1, "to": None}]


def test_a_lead_too_short_to_see_is_left_out():
    a, b = [[1, .5], [103, .8]], [[100, .6]]
    assert curve.leads({"a": a, "b": b}) == [{"config": "a", "from": 1, "to": None}]
    assert curve.leads({"a": [[1.02, .5]], "b": [[1, .1]]}) == [{"config": "a", "from": 1, "to": None}]   # the first one


# ---------- the boards ----------

@pytest.fixture
def measured(dash):
    """Every answer in core has a duration: its id in seconds. Without the long document, all three configs are on the boards."""
    long_prompt(dash)
    with sqlite3.connect(dash.DB) as con:
        con.execute("UPDATE sample SET duration_s = id")
    con.close()


def suite(client, q=""):
    status, d = client.get("/api/leaderboard?suite=core&capabilities=" + q)
    assert status == 200, d
    return d


def shared(client, q=""):
    status, d = client.get("/api/combined?suites=core&capabilities=" + q)
    assert status == 200, d
    return d


def test_the_curve_ends_at_the_score_and_never_falls(client, measured):
    for d, rows in ((suite(client), "rows"), (shared(client), "models"), (shared(client, "&weight=task"), "models")):
        assert len(d[rows]) >= 2
        for r in d[rows]:
            c = d["over_duration"]["curves"][r["config"]]
            assert curve.at(c, None) == pytest.approx(r["score"])
            assert [x for x, _ in c] == sorted({x for x, _ in c}) and [y for _, y in c] == sorted(y for _, y in c)


def test_within_gives_the_score_reached_by_then(client, measured):
    # beta in core: math.add 20 s, 21 s; math.mul 22 s (wrong), 23 s; essay .6 at 24 s, .9 at 25 s; capital 26 s; old 31 s
    d = suite(client, "&within=24")
    n = next(r["graded"] for r in d["rows"] if r["config"] == "beta")
    assert d["over_duration"]["within"] == 24
    assert d["over_duration"]["scores"]["beta"] == pytest.approx((1 + 1 + 1 + .6) / n)
    m = shared(client, "&configs=beta&weight=task&within=24")
    assert m["over_duration"]["scores"]["beta"] == pytest.approx((1 + .5 + .3) / m["common"])   # a task is the mean of its reps
    assert suite(client)["over_duration"]["scores"] == {} and suite(client)["over_duration"]["within"] is None


def test_an_answer_without_a_duration_leaves_the_model_without_a_curve(timed):  # noqa: F811
    root, con = timed
    d = combined.board(con, root, suites=["core"], configs=["beta"], capabilities=["vision", "long_context"], within=60)
    assert d["models"][0]["score"] and d["over_duration"]["curves"] == {"beta": None}
    assert d["over_duration"]["scores"] == {"beta": None} and d["over_duration"]["leads"] == []


def test_a_model_with_answers_missing_has_a_curve_but_never_leads(client, measured):
    d = suite(client)
    whole = {r["config"] for r in d["rows"] if r["answers"] >= r["expected"] and not r["unscored"]["judge"] + r["unscored"]["grader"]}
    assert set(d["over_duration"]["curves"]) > whole
    assert {s["config"] for s in d["over_duration"]["leads_archived"]} <= whole


def test_an_archived_variant_leads_only_when_archived_ones_are_shown(client, dash, measured, monkeypatch):
    monkeypatch.setattr(dash.views, "scope_leaderboard_sql", lambda off:
                        "SELECT b.*, b.answers AS expected, 0 AS retired"
                        f" FROM ({dash.views.leaderboard_sql(off=off)}) b")   # every config has all its answers
    monkeypatch.setattr(dash.combined, "unscored", lambda *a: {})
    with sqlite3.connect(dash.DB) as con:
        con.execute("UPDATE config SET status = 'archived' WHERE name = 'alpha'")
    con.close()
    o = suite(client)["over_duration"]
    assert "alpha" in {s["config"] for s in o["leads_archived"]}   # it answered first
    assert "alpha" not in {s["config"] for s in o["leads"]} and o["leads"]


@pytest.mark.parametrize("path", ["/api/leaderboard?suite=core&within=", "/api/combined?within="])
@pytest.mark.parametrize("bad", ["0", "-5", "soon", "nan", "inf"])
def test_a_limit_is_a_number_of_seconds_above_0(client, path, bad):
    assert client.get(path + bad)[0] == 400
