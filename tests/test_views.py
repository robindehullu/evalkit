"""The rules the views own (evalkit/views.py), and the runner writing answer states into their own columns. Runs on
the fixture history (tests/test_fixture.py) against a stub server: no GPU, no live database."""
import json
import sqlite3

import pytest
import yaml

from evalkit import migrations, runner, sync
from test_runner_errors import stub
from test_fixture import synced


@pytest.fixture
def history(tmp_path):
    root, path = synced(tmp_path)
    con = migrations.migrated(path)
    yield root, con
    con.close()


def point_alpha_at(root, port):
    cfg = root / "configs" / "alpha.yaml"
    c = yaml.safe_load(cfg.read_text())
    c["url"] = f"http://127.0.0.1:{port}/v1"
    cfg.write_text(yaml.safe_dump(c))


def reply(text):
    return (200, {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
                  "timings": {"prompt_n": 10, "predicted_n": 5, "predicted_per_second": 50.0}})


def test_grading_states(history):
    _, con = history
    g = dict(con.execute("SELECT sample_id, grading FROM fact_answer"))
    assert {s for s, x in g.items() if x == "awaiting_judge"} == {10, 13, 26, 42}
    assert {s for s, x in g.items() if x == "not_graded"} == {17, 32}   # speed suite (grade: false), grader none
    assert {s for s, x in g.items() if x is None} == {4, 6, 8, 9, 16, 30}   # errors, replaced, set aside
    assert set(g.values()) == {"graded", "awaiting_judge", "not_graded", None}


def test_pass_follows_each_graders_rule(history):
    _, con = history
    rows = con.execute("SELECT grader, score, passed FROM fact_grade").fetchall()
    for r in rows:
        if r["grader"] in ("exact", "regex"):
            assert r["passed"] == (r["score"] >= 1)
    stored = dict(con.execute("SELECT g.id, g.passed FROM grade g WHERE g.grader IN ('judge', 'original_grade')"))
    assert {r["grade_id"]: r["passed"] for r in con.execute(
        "SELECT grade_id, passed FROM fact_grade WHERE grader IN ('judge', 'original_grade')")} == stored


def test_na_comes_from_the_configs_input_and_the_question(history):
    _, con = history
    na = {(r["config"], r["task_id"]): (r["na"], r["na_kind"]) for r in con.execute("SELECT * FROM config_task_na")}
    assert na == {("alpha", "long_context.doc"): ("prompt does not fit in its 4k context", "long_context"),
                  ("alpha", "vision.count"): ("no vision", "vision"),
                  ("gamma", "vision.count"): ("no vision", "vision")}
    # the same rule marks the stored answers: alpha's imported answer to vision.count is n/a and does not count
    a = con.execute("SELECT na, counts FROM fact_answer WHERE sample_id = 1").fetchone()
    assert (a["na"], a["counts"]) == ("no vision", 0)


def test_a_run_classifies_errors_and_stops_when_the_server_is_down(history):
    root, con = history
    replies = {1: (400, {"error": {"type": "exceed_context_size_error", "message": "too long"}})}
    httpd = stub(lambda n: replies.get(n, (500, {"error": {"message": "cannot load the model"}})))
    point_alpha_at(root, httpd.server_port)
    sync.run(con, root, log=lambda *a: None)   # the yaml changed: what `evalkit run --sync` does first
    try:
        with pytest.raises(runner.ServerDown):
            runner.run(con, root, "extra", "alpha", reps=4, auto_grade=False)
    finally:
        httpd.shutdown()
    run = con.execute("SELECT id, status FROM run ORDER BY id DESC LIMIT 1").fetchone()
    assert run["status"] == "failed"
    rows = con.execute("SELECT status, error_kind, error_detail FROM sample WHERE run_id = ? ORDER BY id",
                       (run["id"],)).fetchall()
    assert [(r["status"], r["error_kind"]) for r in rows] == [
        ("error", "token_limit"), ("error", "server_down"), ("error", "server_down"), ("error", "server_down")]
    assert "cannot load the model" in rows[-1]["error_detail"]


def test_replies_the_server_cannot_read_do_not_stop_a_run(history):
    """The server is up and only these answers are lost: more of them in a row than MAX_SERVER_ERRORS is no reason
    to leave the rest of the run unasked. They stay to be run."""
    root, con = history
    lost = runner.MAX_SERVER_ERRORS + 1
    httpd = stub(lambda n: (500, {"error": {"code": 500, "type": "server_error", "message": "unreadable"}})
                 if n <= lost else reply("ANSWER: 4"))
    point_alpha_at(root, httpd.server_port)
    sync.run(con, root, log=lambda *a: None)
    try:
        runner.run(con, root, "extra", "alpha", reps=lost + 1, auto_grade=False)
    finally:
        httpd.shutdown()
    run = con.execute("SELECT id, status FROM run ORDER BY id DESC LIMIT 1").fetchone()
    assert run["status"] == "done"
    kinds = [r["error_kind"] for r in con.execute("SELECT error_kind FROM sample WHERE run_id = ? ORDER BY id",
                                                  (run["id"],))]
    assert kinds[:lost] == ["server_error"] * lost
    assert len(kinds) > lost and set(kinds[lost:]) == {None}


def test_a_rerun_supersedes_the_answers_it_replaces(history):
    root, con = history
    httpd = stub(lambda n: reply("ANSWER: 4"))
    point_alpha_at(root, httpd.server_port)   # a new version of the config: its answers are run again
    sync.run(con, root, log=lambda *a: None)
    try:
        runner.run(con, root, "core", "alpha", auto_grade=False)
    finally:
        httpd.shutdown()
    new_run = con.execute("SELECT MAX(id) FROM run").fetchone()[0]
    s = {r["id"]: dict(r) for r in con.execute("SELECT id, run_id, task_version_id, rep, superseded_by FROM sample")}
    new = {(r["task_version_id"], r["rep"]): i for i, r in s.items() if r["run_id"] == new_run}
    assert len(new) == 10
    # alpha v3's answers (and the one in the old answer format) now point at the answers that replaced them
    for old in (5, 7, 10, 11, 12, 13, 15):
        assert s[old]["superseded_by"] == new[(s[old]["task_version_id"], s[old]["rep"])], old
    assert s[2]["superseded_by"] is None    # imported answers stay as they are
    assert con.execute("SELECT COUNT(*) FROM to_run WHERE config = 'alpha' AND suite = 'core'").fetchone()[0] == 0
    lb = con.execute("SELECT answers, out_of_date FROM leaderboard WHERE scope = 'core' AND config = 'alpha'").fetchone()
    assert (lb["answers"], lb["out_of_date"]) == (10, 0)
    skipped = [r[0] for r in con.execute(
        "SELECT task_id FROM config_task_na WHERE config = 'alpha' ORDER BY task_id")]
    assert skipped == ["long_context.doc", "vision.count"]
    answered = {r[0] for r in con.execute(
        "SELECT tv.task_id FROM sample s JOIN task_version tv ON tv.id = s.task_version_id WHERE s.run_id = ?",
        (new_run,))}
    assert "long_context.doc" not in answered and "vision.count" not in answered


def test_a_failed_insert_replaces_nothing(history):
    """insert_replacing moves the out-of-date answer out of the counting slot before the new one goes in; when the
    insert fails, that move is undone (it used to leave the answer replaced by itself)."""
    _, con = history
    from evalkit import structured
    old = con.execute("SELECT * FROM sample WHERE id = 3").fetchone()   # alpha v2, math.mul: older config version
    row = {k: old[k] for k in ("run_id", "task_version_id", "config_version_id", "params_hash", "params", "rep",
                               "request", "started_at")}
    # the current version's slot: insert as the current config version so the older answer is replaced
    current = con.execute("SELECT id FROM config_version WHERE hash = (SELECT hash FROM config_version cv"
                          " JOIN config c ON c.id = cv.config_id WHERE c.name = 'alpha' AND cv.is_current = 1)").fetchone()
    row = {**row, "config_version_id": current[0]}
    with pytest.raises(sqlite3.IntegrityError):
        structured.insert_replacing(con, {**row, "status": "ok", "run_id": None})   # NOT NULL fails the insert
    assert con.execute("SELECT superseded_by FROM sample WHERE id = 3").fetchone()[0] is None
    new = structured.insert_replacing(con, {**row, "status": "ok", "content": "ANSWER: 6"})
    assert con.execute("SELECT superseded_by FROM sample WHERE id = 3").fetchone()[0] == new
