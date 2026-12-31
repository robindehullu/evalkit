"""How sure a difference between two scores is (evalkit/margin.py): the margin, who is tied for best, the main entry of a
model variant, and what the combined board says of them."""
import pytest

from evalkit import curve, margin
from test_curve import measured, shared  # noqa: F401  (every answer in core has a duration)
from test_dashboard_http import client, dash  # noqa: F401  (fixtures)
from test_views_board import set_config


def tasks(*rows):
    """rows: (category, {config: score}); every task weighs the same."""
    return [(c, 1 / len(rows), by) for c, by in rows]


def timed(*rows):
    """As `tasks`, each score one answer that took the seconds given with it: (category, {config: (seconds, score)})."""
    return [(c, 1 / len(rows), {k: [a] for k, a in by.items()}) for c, by in rows]


# ---------- the margin ----------

def test_a_known_example():
    """12 tasks in 2 categories, each with differences 1 and 0 in turn: a spread of sqrt(12 * .25 / 10) within the categories, 10
    degrees of freedom (t = 2.228), and a weight of 1/12 each: .5 ± 2.228 * .5477 / sqrt(12) = .352."""
    d, m = margin.compare(tasks(*[(c, {"a": i % 2, "b": 0}) for c in "xy" for i in range(6)]), "a", "b")
    assert d == pytest.approx(.5) and m == pytest.approx(.3523, abs=1e-3)


def test_the_spread_between_categories_is_no_doubt():
    """a wins all of x and nothing of y: the same in every task of a category, so nothing is left to chance."""
    d, m = margin.compare(tasks(*[(c, {"a": c == "x", "b": 0}) for c in "xy" for _ in range(6)]), "a", "b")
    assert d == pytest.approx(.5) and m == pytest.approx(0)


def test_swapping_the_two_changes_only_the_sign():
    t = tasks(*[("xyz"[i % 3], {"a": i % 2, "b": (i % 5) / 4}) for i in range(20)])
    (d, m), (e, n) = margin.compare(t, "a", "b"), margin.compare(t, "b", "a")
    assert d == pytest.approx(-e) and m == pytest.approx(n)


def test_too_few_tasks_give_no_margin():
    rows = [("x", {"a": i % 2, "b": 0}) for i in range(11)]
    assert margin.compare(tasks(*rows), "a", "b")[1] is not None        # 11 tasks - 1 category
    assert margin.compare(tasks(*rows[:10]), "a", "b")[1] is None
    assert margin.compare(tasks(*rows[:10], ("y", {"a": 1, "b": 0})), "a", "b")[1] is None   # 11 tasks - 2 categories


# ---------- tied for best ----------

def even(n, a, b):
    """n tasks: a scores 1 on the first `a` of them, b on the first `b`; answers take 10 s and 100 s."""
    return timed(*[("x", {"a": (10, float(i < a)), "b": (100, float(i < b))}) for i in range(n)])


def test_tied_is_within_the_margin_of_the_highest():
    g = margin.groups(even(20, 19, 18), ["a", "b"], ["a", "b"])
    assert g["highest"] == "a" and g["rows"]["a"] == {"score": pytest.approx(.95), "behind": 0, "margin": 0, "tied": True}
    assert g["rows"]["b"]["tied"] and g["rows"]["b"]["behind"] == pytest.approx(.05)
    assert margin.groups(even(20, 19, 4), ["a", "b"], ["a", "b"])["rows"]["b"]["tied"] is False


def test_within_a_limit_a_later_answer_scores_nothing():
    g = margin.groups(even(20, 10, 20), ["a", "b"], ["a", "b"], 50)
    assert g["highest"] == "a" and g["rows"]["b"]["score"] == 0 and g["rows"]["b"]["tied"] is False
    assert margin.groups(even(20, 10, 20), ["a", "b"], ["a", "b"])["highest"] == "b"


def test_one_with_answers_missing_is_never_the_best_and_nothing_is_said_of_it():
    g = margin.groups(even(20, 20, 18), ["a", "b"], ["b"])
    assert g["highest"] == "b" and g["rows"]["a"]["score"] == 1
    assert g["rows"]["a"]["tied"] is None and g["rows"]["a"]["margin"] is None


# ---------- the main entry of a variant ----------

def test_the_main_entry_is_the_highest_or_a_faster_one_within_a_point():
    score = {"low": .892, "high": .9, "off": .7}
    assert margin.pick(score, score, {"low": 5, "high": 9, "off": 1}) == "low"
    assert margin.pick(score, {**score, "low": .88}, {"low": 5, "high": 9, "off": 1}) == "high"
    assert margin.pick(["low", "high"], score, {"low": None, "high": 9}) == "high"   # no duration: never the faster one
    assert margin.pick(["low"], score, {"low": None}) == "low"
    assert margin.pick(["low", "high"], {"low": None, "high": .1}, {"low": 1, "high": 9}) == "high"   # no score within the limit


# ---------- over the durations ----------

def made(t, variants, within=None, whole=None):
    names = [c for cs in variants.values() for c in cs]
    curves = {k: curve.curve((x, s * w) for _, w, by in t for x, s in by[k]) for k in names}
    seconds = {k: None if curves[k] is None else sum(by[k][0][0] for *_, by in t) / len(t) for k in names}
    return margin.board(t, variants, curves, seconds, whole or names, within)


def test_the_sections_cover_the_axis_and_end_at_the_final_groups():
    b = made(even(20, 15, 20), {"A": ["a"], "B": ["b"]})
    s = b["sections"]
    assert [(x["from"], x["to"], x["highest"], x["tied"]) for x in s] == [(10, 100, "a", ["a"]), (100, None, "b", ["b"])]
    assert sorted(k for k, r in b["rows"].items() if r["tied"]) == s[-1]["tied"] and b["highest"] == s[-1]["highest"]


def test_only_main_entries_can_be_best_and_a_limit_can_change_which_that_is():
    t = even(20, 10, 20)
    assert made(t, {"M": ["a", "b"]})["picks"] == {"M": "b"}
    b = made(t, {"M": ["a", "b"]}, within=50)
    assert b["picks"] == {"M": "a"} and b["highest"] == "a" and b["rows"]["b"]["score"] == 0


def test_one_without_durations_keeps_its_score_but_has_none_within_a_limit():
    t = timed(*[("x", {"a": (10, 1.), "b": (None, 1.)}) for _ in range(12)])
    b = made(t, {"A": ["a"], "B": ["b"]})
    assert b["picks"] == {"A": "a", "B": "b"} and b["rows"]["b"]["tied"] is True
    assert all(s["tied"] == ["a"] for s in b["sections"])
    b = made(t, {"A": ["a"], "B": ["b"]}, within=20)
    assert b["highest"] == "a" and b["rows"]["b"] == {"score": None, "behind": None, "margin": None, "tied": None}


# ---------- the combined board ----------

def test_the_board_says_the_same_scores_and_how_far_behind(client, measured):  # noqa: F811
    for q in ("", "&weight=task", "&within=24"):
        d = shared(client, q)
        v, score = d["by_variant"], {m["config"]: m["score"] for m in d["models"]}
        if "within" in q:
            score = d["over_duration"]["scores"]
        assert {c: r["score"] for c, r in v["rows"].items()} == pytest.approx(score)
        for c, r in v["rows"].items():
            assert r["behind"] is None or r["behind"] == pytest.approx(score[v["highest"]] - score[c])
            assert r["tied"] is None     # core has too few tasks


def test_thinking_and_not_thinking_are_two_efforts_of_one_variant(client, dash, measured):  # noqa: F811
    set_config(dash, "alpha", label="X", vision=1, thinking=1)
    set_config(dash, "beta", label="X", vision=1, thinking=0, effort="off")
    v = shared(client)["by_variant"]["variants"]
    x = next(e for e in v if e["name"] == "X")
    assert [(s["config"], s["effort"]) for s in x["settings"]] == [("beta", "off"), ("alpha", "default")]
    assert x["main"] in ("alpha", "beta")
    set_config(dash, "beta", vision=0)     # it cannot be asked the same questions: a variant of its own
    assert [e["name"] for e in shared(client)["by_variant"]["variants"]].count("X") == 2


def test_two_setups_with_the_same_effort_are_told_apart_by_their_config(client, dash, measured):  # noqa: F811
    for c in ("alpha", "beta"):
        set_config(dash, c, label="X", vision=1, thinking=1)
    x = next(e for e in shared(client)["by_variant"]["variants"] if e["name"] == "X")
    assert {s["effort"] for s in x["settings"]} == {"alpha", "beta"}


def test_the_lead_among_chosen_settings(client, measured):  # noqa: F811
    d = shared(client, "&leads_of=beta")
    assert d["by_variant"]["leads_of"] == ["beta"] and {s["config"] for s in d["by_variant"]["leads_selected"]} == {"beta"}
    assert shared(client)["by_variant"]["leads_of"] == []
    status, d = client.get("/api/combined?suites=core&leads_of=nobody")
    assert status == 400 and "nobody" in d["error"]


def test_a_config_with_answers_missing_gets_no_verdict(client, measured, monkeypatch):  # noqa: F811
    """Every config has all its answers in `extra` (one rep); in core each misses some."""
    monkeypatch.setattr(margin, "FEWEST", 1)
    status, d = client.get("/api/combined?suites=extra")
    v = d["by_variant"]
    assert status == 200 and v["highest"] and len(v["rows"]) == 3 and all(r["tied"] is not None for r in v["rows"].values())
    v = shared(client)["by_variant"]
    assert v["highest"] is None and v["sections"] == v["leads"] == []
    assert all(r["score"] is not None and r["tied"] is None for r in v["rows"].values())


# ---------- the mark: the fastest that is good enough ----------

def marked(n, a, b, seconds, whole="ab"):
    return margin.fastest(even(n, a, b), ["a", "b"], seconds, set(whole))


def test_the_mark_is_the_fastest_tied_one_at_most_5_points_below():
    g = marked(20, 19, 18, {"a": 100, "b": 10})   # 5 points below
    assert (g["highest"], g["mark"]) == ("a", "b")
    assert g["rows"]["b"] == {"score": pytest.approx(.9), "behind": pytest.approx(.05), "margin": pytest.approx(.105, abs=.001), "tied": True, "duration": 10}
    assert marked(20, 19, 18, {"a": 10, "b": 100})["mark"] == "a"


def test_tied_but_further_below_is_not_marked():
    g = marked(17, 17, 16, {"a": 100, "b": 10})   # one task of 17: 5.9 points
    assert g["rows"]["b"]["tied"] and g["mark"] == "a"


def test_no_mark_without_a_margin_and_none_for_what_is_not_complete_or_timed():
    assert marked(10, 10, 10, {"a": 100, "b": 10})["mark"] is None          # too few tasks
    assert marked(20, 19, 19, {"a": 100, "b": 10}, whole="a")["mark"] == "a"
    assert marked(20, 19, 19, {"a": 100, "b": None})["mark"] == "a"
    assert marked(20, 19, 19, {"a": 100, "b": 10}, whole="")["mark"] is None
    assert margin.fastest([], ["a"], {"a": None}, set()) == {"highest": None, "mark": None, "rows": {}}
