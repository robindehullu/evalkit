"""evalkit/results.py on the fixture history (test_fixture.py): the numbers are the views' numbers, each rep shows the
answer that counts, and nothing is left blank without a reason."""
import json

import pytest

from evalkit import db, graders, results
from test_fixture import synced


@pytest.fixture
def led(tmp_path):
    root, path = synced(tmp_path)
    con = db.connect(path)
    yield con, root
    con.close()


def scope(t, name):
    return next(s for s in t["scopes"] if s["name"] == name)


def rep(t, n):
    return next(r for r in t["reps"] if r["rep"] == n)


@pytest.mark.parametrize("config", ["alpha", "beta", "gamma"])
def test_the_tree_has_the_numbers_of_the_views(led, config):
    con, root = led
    t = results.tree(con, root, config)
    want = {r["scope"]: r for r in con.execute("SELECT * FROM leaderboard WHERE config = ?", (config,))}
    tasks = {(r["scope"], r["key"]): r for r in con.execute("SELECT * FROM leaderboard_task WHERE config = ?", (config,))}
    assert {s["name"] for s in t["scopes"]} == {"core", "extra", "speed", "both", "everything"}
    for s in t["scopes"]:
        assert (s["numbers"] is None) == (s["name"] not in want)
        if s["numbers"]:
            assert all(s["numbers"][k] == want[s["name"]][k] for k in results.NUMBERS)
            assert s["expected"] == want[s["name"]]["expected"]
        for q in s["tasks"]:
            row = tasks.get((s["name"], q["task_id"]))
            assert (q["numbers"] or {}).get("score") == (row["score"] if row else None)


def test_the_tree_without_a_config_has_names_only(led):
    t = results.tree(*led)
    assert scope(t, "both")["collection"] == ["core", "extra"] and len(scope(t, "core")["tasks"]) == 7
    assert "numbers" not in scope(t, "core")
    assert scope(t, "core")["graded_suite"] and not scope(t, "speed")["graded_suite"]
    assert {c["config"] for c in t["configs"]} == {"alpha", "beta", "gamma"}
    assert [c["label"] for c in t["configs"]] == sorted(c["label"] for c in t["configs"])


def test_a_question_it_cannot_take_says_why(led):
    con, root = led
    q = next(q for q in scope(results.tree(con, root, "alpha"), "core")["tasks"] if q["task_id"] == "vision.count")
    assert q["na"] and q["numbers"] is None
    t = results.task(con, root, "core", "vision.count", "alpha")
    assert [r["shows"] for r in t["reps"]] == ["na", "na"] and t["reps"][0]["na"] == q["na"]
    assert [a["sample_id"] for a in t["earlier"]] == [1]   # the imported answer does not count, and is not hidden
    assert t["question"]["image"].startswith("data:image/png;base64,")


def test_a_rep_shows_the_answer_that_counts(led):
    con, root = led
    t = results.task(con, root, "core", "math.add", "alpha")
    assert [(r["shows"], r["answer"]["sample_id"]) for r in t["reps"]] == [("answer", 5), ("answer", 7)]
    assert rep(t, 1)["answer"]["content"] == "ANSWER: 4" and rep(t, 1)["answer"]["passed"] == 1
    assert {a["sample_id"]: a["state"] for a in t["earlier"]} == {2: "ok", 4: "superseded", 6: "superseded"}
    assert "content" not in t["earlier"][0]
    assert t["question"]["expected"] == 4


def test_a_failed_rep_shows_its_error_and_a_missing_one_says_so(led):
    con, root = led
    t = results.task(con, root, "core", "math.mul", "alpha")
    assert rep(t, 1)["answer"]["outdated_config"]   # still counts until a run replaces it
    assert rep(t, 2)["shows"] == "failed" and rep(t, 2)["answer"]["error_kind"] == "server_down"
    assert [a["state"] for a in t["earlier"]] == ["invalid"]
    t = results.task(con, root, "core", "math.mul", "gamma")
    assert rep(t, 2) == {"rep": 2, "shows": "not_run", "na": None}


def test_an_answer_to_an_older_question_comes_with_that_question(led):
    con, root = led
    t = results.task(con, root, "core", "math.old", "alpha")
    assert rep(t, 1)["shows"] == "failed" and 14 in [a["sample_id"] for a in t["earlier"]]
    a = results.answer(con, root, 14)
    assert a["question"]["prompt"].startswith("What is 1+1?") and not a["question"]["is_current"]
    assert "exactly" in t["question"]["prompt"]


def test_the_judge_comes_first_where_the_score_is_its(led):
    con, root = led
    a = rep(results.task(con, root, "core", "knowledge.capital", "alpha"), 1)["answer"]
    assert [(g["grader"], g["primary"]) for g in a["grades"]] == [("judge", True), ("regex", False)]
    assert a["score"] == 0.5 and a["judge"] == "out_of_date"   # judged before judge_cc
    waits = rep(results.task(con, root, "core", "writing.essay", "alpha"), 1)["answer"]
    assert waits["judge"] == "new" and waits["grades"] == [] and waits["grading"] == "awaiting_judge"


def test_a_correction_shows_its_reason(led):
    con, root = led
    graders.override(con, 7, 1.0, None, "5 is right here", made_by="me")
    g = rep(results.task(con, root, "core", "math.add", "alpha"), 2)["answer"]["grades"][0]
    assert (g["score"], g["passed"], g["override_reason"]) == (1.0, 1, "5 is right here")


def test_every_model_is_listed_with_its_own_state(led):
    con, root = led
    m = {c["config"]: c for c in results.task(con, root, "core", "vision.count")["models"]}
    assert m["beta"]["numbers"]["score"] == 0.5 and m["alpha"]["na"] and m["alpha"]["numbers"] is None


def test_a_conversation_is_shown_before_the_prompt(led):
    con, _ = led
    tv = dict(con.execute("SELECT * FROM task_version WHERE task_id = 'math.add'").fetchone())
    tv["spec"] = json.dumps({**json.loads(tv["spec"]), "conversation": [{"role": "user", "text": "Hi"},
                                                                       {"role": "assistant", "text": "Hello"}]})
    assert results.question(tv)["turns"] == [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}]


@pytest.mark.parametrize("args", [("nope", "math.add", "alpha"), ("both", "math.add", "alpha"),
                                  ("core", "nope", "alpha"), ("core", "math.add", "nope")])
def test_unknown_names(led, args):
    con, root = led
    with pytest.raises(results.Unknown):
        results.task(con, root, *args)


def test_unknown_config_and_answer(led):
    con, root = led
    with pytest.raises(results.Unknown):
        results.tree(con, root, "nope")
    with pytest.raises(results.Unknown):
        results.answer(con, root, 999)
