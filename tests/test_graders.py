"""A replaced (superseded_by) or set-aside (invalid_code) answer is never graded: views.valid_answers is the one rule,
and the graders and the command line read it. Runs on the fixture history (tests/test_fixture.py)."""
import contextlib
import io
import json

import pytest

from evalkit import cli, graders, migrations, views
from test_fixture import synced


@pytest.fixture
def history(tmp_path, monkeypatch):
    root, path = synced(tmp_path)
    con = migrations.migrated(path)
    # two answers that wait for the judge become a replaced one and a set-aside one
    con.execute("UPDATE sample SET superseded_by = 11 WHERE id = 10")           # writing.essay, judge
    con.execute("UPDATE sample SET invalid_code = 'seed_reused', invalid_note = 'test' WHERE id = 13")
    con.commit()
    monkeypatch.setenv("EVALKIT_ROOT", str(root))
    yield root, con
    con.close()


def test_valid_answers(history):
    _, con = history
    every = [r[0] for r in con.execute("SELECT id FROM sample ORDER BY id")]
    ok = views.valid_answers(con, every)
    assert not {4, 6, 9, 10, 13} & set(ok)       # superseded (4, 6, 10), invalid (9, 13)
    assert not {8, 16, 30} & set(ok)             # errors
    assert ok == views.valid_answers(con) == cli.all_samples(con)
    assert views.valid_answers(con, [26, 10, 2]) == [26, 2]   # in the order given


def test_pending_leaves_out_replaced_and_set_aside_answers(history):
    root, con = history
    (root / "judging" / "RULES.md").write_text("the rules")
    every = [r[0] for r in con.execute("SELECT id FROM sample")]
    # the fixture's judge grades are from before the judge split: every valid answer of a judge task is pending
    judge_tasks = {11, 12, 24, 25, 26, 42}
    assert {sid for sid, _, _, _ in graders.pending(con, every, "judge_cc", {"model": "m", "root": root})} == judge_tasks


def test_grade_sample_skips_them(history):
    _, con = history
    before = con.execute("SELECT COUNT(*) FROM grade").fetchone()[0]
    for sid in (4, 6, 9, 13, 8):
        assert graders.grade_sample(con, sid) is None
    assert con.execute("SELECT COUNT(*) FROM grade").fetchone()[0] == before
    assert graders.grade_sample(con, 5)   # a valid answer is graded (its fixture grade has an old version)


def test_grade_does_not_pick_them(history):
    _, con = history
    before = {(r[0], r[1]) for r in con.execute("SELECT sample_id, id FROM grade")}
    with contextlib.redirect_stdout(io.StringIO()):
        cli.main(["grade"])
    added = {(r[0], r[1]) for r in con.execute("SELECT sample_id, id FROM grade")} - before
    assert added and not {4, 6, 9, 10, 13} & {sid for sid, _ in added}


def test_answers_of_a_graded_suite_use_the_task_graders():
    tv = {"spec": json.dumps({"grader": [{"type": "exact"}, {"type": "judge", "rubric": "r"}]})}
    assert [g["type"] for g in graders.specs_of(tv, {"params": json.dumps({"max_tokens": 10})})] == ["exact", "judge"]


def test_answers_of_an_ungraded_suite_have_no_graders():
    tv = {"spec": json.dumps({"grader": [{"type": "exact"}, {"type": "judge", "rubric": "r"}]})}
    assert graders.specs_of(tv, {"params": json.dumps({"max_tokens": 10, "grade": False})}) == []


def test_show_prints_the_answer_state(history, capsys):
    cli.main(["show", "13"])
    out = capsys.readouterr().out
    assert "invalid_code: seed_reused" in out and "invalid_note: test" in out
    cli.main(["show", "8"])
    out = capsys.readouterr().out
    assert "error_kind: server_down" in out and "--- error ---\nURLError" in out
    cli.main(["show", "4"])
    assert "superseded_by: 5" in capsys.readouterr().out
