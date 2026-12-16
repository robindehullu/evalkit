"""Corrections of grades (grade_override, migration step 7) instead of +fix / +r version suffixes: `evalkit override`,
`evalkit regrade` and `evalkit judge import --fix` record them, and the views apply them."""
import json
import sqlite3
from pathlib import Path

import pytest

from evalkit import cli, db, graders, migrations, sync
from evalkit.graders import cc_judge as CC
from test_versioning_graders import history  # noqa: F401  (fixture)


def primary(con, sid):
    return tuple(con.execute("SELECT grader, score, passed, override_id IS NOT NULL FROM v_primary_grade"
                             " WHERE sample_id = ?", (sid,)).fetchone())


def grades(con):
    return con.execute("SELECT * FROM grade ORDER BY id").fetchall()


# ---------- migration step 7 ----------

def test_step_7_adds_the_table_to_a_database_at_the_version_before(tmp_path, monkeypatch):
    path = tmp_path / "e.sqlite"
    con = db.open_raw(path)
    with monkeypatch.context() as m:   # the code before step 7
        for v in [v for v in migrations.STEPS if v >= 7]:
            m.delitem(migrations.STEPS, v)
        m.setattr(migrations, "LATEST", max(migrations.STEPS))
        migrations.migrate(con, log=lambda *a: None)
    assert not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'grade_override'").fetchone()
    done = migrations.migrate(con, log=lambda *a: None)
    assert done[0] == (7, {"tables added": 1}) and db.schema_version(con) == migrations.LATEST
    assert migrations.migrate(con, log=lambda *a: None) == []   # nothing left to do
    con.close()


def test_step_7_checks_the_state_not_the_stamp(tmp_path):
    con = migrations.migrated(tmp_path / "e.sqlite")
    assert migrations.STEPS[7].apply(con) == {}   # the table is there: nothing to do


# ---------- evalkit override ----------

def test_a_correction_changes_what_counts_and_keeps_the_grade(history):
    _, con = history
    before = grades(con)
    assert primary(con, 5) == ("exact", 1.0, 1, 0)
    graders.override(con, 5, 0.0, None, "the expected answer was wrong for this rep", "robin")
    assert grades(con) == before                                     # the grade itself is never changed
    assert primary(con, 5) == ("exact", 0.0, 0, 1)
    fg = con.execute("SELECT score, passed, override_reason FROM fact_grade WHERE sample_id = 5").fetchone()
    assert tuple(fg) == (0.0, 0, "the expected answer was wrong for this rep")
    assert con.execute("SELECT score FROM fact_answer WHERE sample_id = 5").fetchone()[0] == 0.0
    graders.override(con, 5, 1.0, None, "no, it was right", "robin")   # the latest correction counts
    assert primary(con, 5) == ("exact", 1.0, 1, 1)


def test_a_verdict_needs_passed_and_every_correction_a_reason(history):
    _, con = history
    with pytest.raises(graders.OverrideError, match="verdict"):
        graders.override(con, 11, 0.4, None, "too generous", "robin")     # the old judge grade passes by verdict
    with pytest.raises(graders.OverrideError, match="reason"):
        graders.override(con, 11, 0.4, False, "  ", "robin")
    with pytest.raises(graders.OverrideError, match="no grade"):
        graders.override(con, 10, 0.4, False, "x", "robin")              # awaits the judge: nothing to correct
    with pytest.raises(graders.OverrideError, match="between 0 and 1"):
        graders.override(con, 11, 4, False, "x", "robin")
    with pytest.raises(sqlite3.IntegrityError):                          # the table refuses it too
        con.execute("INSERT INTO grade_override(grade_id, score, reason, made_by, created_at) VALUES (1, 0, '', 'x', 0)")
    graders.override(con, 11, 0.4, False, "item 1 is not met", "robin")
    assert primary(con, 11) == ("judge", 0.4, 0, 1)


def test_the_override_command(history, capsys):
    _, con = history
    cli.main(["override", "12", "--score", "0.2", "--passed", "no", "--reason", "misread the rubric", "--by", "robin"])
    assert "correction 1 recorded for answer 12" in capsys.readouterr().out
    con2 = db.connect(Path(db.db_path(con)))
    assert primary(con2, 12) == ("judge", 0.2, 0, 1)
    o = con2.execute("SELECT * FROM grade_override").fetchone()
    assert (o["made_by"], o["reason"]) == ("robin", "misread the rubric")
    cli.main(["show", "12"])
    assert "corrected by robin: score=0.2 passed=0  misread the rubric" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="verdict"):
        cli.main(["override", "12", "--score", "0.2", "--reason", "x"])
    cli.main(["override", "12", "--grader", "regex", "--score", "0", "--reason", "pattern too loose"])
    assert con2.execute("SELECT score FROM v_grade_latest WHERE sample_id = 12 AND grader = 'regex'").fetchone()[0] == 0


# ---------- regrade ----------

def test_regrade_records_a_differing_result_as_a_correction(history):
    _, con = history
    graders.grade_sample(con, 5)
    ver = graders.version_of("exact", {"type": "exact"})
    assert primary(con, 5)[:3] == ("exact", 1.0, 1)
    assert graders.regrade(con, [5], "exact", "python upgrade", "robin") == (0, 0, 1, 0)   # same result: nothing added
    # as if the grade had come out otherwise the first time (a timeout, a flaky test)
    con.execute("UPDATE grade SET score = 0, passed = 0 WHERE sample_id = 5 AND grader_version = ?", (ver,))
    assert graders.regrade(con, [5, 7], "exact", "first run timed out", "robin") == (1, 1, 0, 0)   # 7: no grade yet
    assert primary(con, 5) == ("exact", 1.0, 1, 1)
    assert graders.regrade(con, [5, 7], "exact", "again", "robin") == (0, 0, 2, 0)   # 5: its correction says so
    assert con.execute("SELECT COUNT(*) FROM grade WHERE grader_version LIKE '%+%'").fetchone()[0] == 0


def test_regrade_never_overrides_a_persons_correction(history):
    """The review's repro: a person corrects a grade, then a regrade with the same raw result put the score back."""
    _, con = history
    graders.grade_sample(con, 5)
    graders.override(con, 5, 0.0, None, "the expected answer was wrong", "robin")
    assert graders.regrade(con, [5], "exact", "python upgrade", "robin") == (0, 0, 1, 0)   # same as the raw grade
    assert primary(con, 5) == ("exact", 0.0, 0, 1)
    ver = graders.version_of("exact", {"type": "exact"})
    con.execute("UPDATE grade SET details = '{}' WHERE sample_id = 5 AND grader_version = ?", (ver,))
    assert graders.regrade(con, [5], "exact", "python upgrade", "robin") == (0, 0, 0, 1)   # differs: a conflict
    assert primary(con, 5) == ("exact", 0.0, 0, 1)
    assert con.execute("SELECT COUNT(*) FROM grade_override").fetchone()[0] == 1


def test_regrade_refuses_what_it_cannot_run_again(history):
    _, con = history
    for g in ("judge_cc", "human", "original_grade"):
        with pytest.raises(graders.OverrideError, match="not " + g):
            graders.regrade(con, [11], g, "x", "robin")
    with pytest.raises(graders.OverrideError, match="reason"):
        graders.regrade(con, [5], "exact", "", "robin")


# ---------- judge import (Claude Code) ----------

def batch(con, root, ids, regrade=True):
    todo = graders.pending(con, ids, "judge_cc", {"model": "m", "root": root})
    if not regrade:
        todo = [t for t in todo if t[3] == "new"]
    d = CC.export(con, todo, graders._load, root / "data" / "judge", "m", root)
    key = json.loads((d / "key.json").read_text())["items"]
    return d, {e["sample_id"]: int(n) for n, e in key.items()}


def line(item, met=True, summary="ok"):
    return json.dumps({"item": item, "criteria": [{"item": 1, "met": met, "note": "n"}], "minor": [],
                       "summary": summary})


def test_import_and_fix(history):
    root, con = history
    d, item = batch(con, root, [11, 24, 26])
    (d / "grades.jsonl").write_text("\n".join(line(item[s]) for s in (11, 24, 26)) + "\n")
    assert CC.import_(con, d, "m", root) == (3, 0, [])
    assert {r[0] for r in con.execute("SELECT DISTINCT grader FROM grade WHERE sample_id IN (11, 24, 26)"
                                      " AND judge_model = 'claude-code:m'")} == {"judge_cc"}
    assert primary(con, 24) == ("judge_cc", 1.0, 1, 0)   # replaces the old `judge` grade
    assert CC.import_(con, d, "m", root) == (0, 3, [])   # again: already in
    # one line corrected
    (d / "grades.jsonl").write_text("\n".join(line(item[s], met=s != 24, summary="ok" if s != 24 else "misses it")
                                              for s in (11, 24, 26)) + "\n")
    n, same, errs = CC.import_(con, d, "m", root)
    assert (n, same) == (0, 2) and "--fix" in errs[0]
    with pytest.raises(SystemExit, match="--reason"):
        CC.import_(con, d, "m", root, fix=True)
    assert CC.import_(con, d, "m", root, fix=True, reason="item 1 misread") == (1, 2, [])
    assert primary(con, 24) == ("judge_cc", 0.0, 0, 1)
    o = con.execute("SELECT made_by, reason, details FROM grade_override").fetchone()
    assert (o[0], o[1], json.loads(o[2])["summary"]) == ("claude-code:m", "item 1 misread", "misses it")
    assert CC.import_(con, d, "m", root, fix=True, reason="item 1 misread") == (0, 3, [])   # nothing left to fix
    assert CC.import_(con, d, "m", root) == (0, 3, [])
    assert con.execute("SELECT COUNT(*) FROM grade WHERE grader_version LIKE '%+%'").fetchone()[0] == 0


def test_fix_needs_a_grade_to_fix(history):
    root, con = history
    d, item = batch(con, root, [26])
    (d / "grades.jsonl").write_text(line(item[26]) + "\n")
    n, _, errs = CC.import_(con, d, "m", root, fix=True, reason="x")
    assert n == 0 and "no grade to fix" in errs[0]


def test_an_old_format_batch_is_refused(history):
    root, con = history
    d, item = batch(con, root, [26])
    k = json.loads((d / "key.json").read_text())   # a key.json as export wrote it before judge_cc versions
    del k["format"], k["grader"]
    k["items"][str(item[26])]["grader_version"] = "cc-0179c0062db9"
    (d / "key.json").write_text(json.dumps(k))
    with pytest.raises(SystemExit, match="old-format batch"):
        CC.import_(con, d, "m", root)


def test_status_and_export_count_old_judgements_as_out_of_date(history, capsys):
    root, con = history
    cli.main(["judge", "status", "--model", "m"])
    out = capsys.readouterr().out
    assert "4 answers never judged" in out             # 10, 13, 26 and the imported 42
    assert "4 answers judged only by an older version" in out   # 11, 12, 24, 25: the `judge` grades
    cli.main(["judge", "export", "--model", "m"])
    assert out_items(capsys) == 4
    cli.main(["judge", "export", "--model", "m", "--regrade"])
    assert out_items(capsys) == 8


def out_items(capsys):
    return int(capsys.readouterr().out.split(" items")[0].split()[-1])


def test_judge_pending_leaves_out_replaced_and_set_aside_answers(history):
    """cc_judge.pending checked only sample.status; now one pending (graders.pending) reads views.valid_answers."""
    root, con = history
    con.execute("UPDATE sample SET superseded_by = 11 WHERE id = 10")
    con.execute("UPDATE sample SET invalid_code = 'seed_reused', invalid_note = 'test' WHERE id = 13")
    con.commit()
    every = [r[0] for r in con.execute("SELECT id FROM sample")]
    got = {sid for sid, _, _, _ in graders.pending(con, every, "judge_cc", {"model": "m", "root": root})}
    assert not {10, 13} & got and got == {11, 12, 24, 25, 26, 42}


# ---------- one rule for what waits for the judge ----------

def test_one_rule_for_what_waits_for_the_judge(history, capsys):
    """`judge status` and the dashboard's count read graders.judge_waiting: never judged, and judged only by an
    older version. fact_answer.grading keeps its meaning: awaiting_judge = no judgement at all."""
    root, con = history
    waiting = graders.judge_waiting(con, root)
    states = {sid: st for sid, _, _, st in waiting}
    assert states == {10: "new", 13: "new", 26: "new", 42: "new",
                      11: "out_of_date", 12: "out_of_date", 24: "out_of_date", 25: "out_of_date"}
    awaiting = {r[0] for r in con.execute("SELECT sample_id FROM fact_answer WHERE grading = 'awaiting_judge'")}
    assert awaiting == {s for s, st in states.items() if st == "new"}   # the part of the rule SQL can tell
    cli.main(["judge", "status"])
    out = capsys.readouterr().out
    assert "4 answers never judged" in out and "4 answers judged only by an older version" in out


# ---------- corrections whose grade was replaced ----------

def test_a_correction_moves_to_a_new_version_only_when_the_result_is_the_same(history):
    _, con = history
    graders.grade_sample(con, 5)
    graders.override(con, 5, 0.0, None, "the expected answer was wrong", "robin")
    raw = graders.raw(con, con.execute("SELECT id FROM v_grade_latest WHERE sample_id = 5 AND grader = 'exact'")
                      .fetchone()[0])
    graders._insert(con, 5, "exact", "exact@11111111", *raw)            # the grader re-versioned, same result
    assert primary(con, 5) == ("exact", 0.0, 0, 1)                       # the correction came along
    o = con.execute("SELECT reason, made_by, carried_from FROM grade_override ORDER BY id DESC").fetchone()
    assert (o[0], o[1], o[2]) == ("the expected answer was wrong", "robin", 1)
    assert graders.stranded_corrections(con) == []
    graders._insert(con, 5, "exact", "exact@22222222", 1.0, True, {"other": "details"})   # a different result
    assert primary(con, 5) == ("exact", 1.0, 1, 0)
    assert [(r["sample_id"], r["grader"], r["reason"]) for r in graders.stranded_corrections(con)] == \
        [(5, "exact", "the expected answer was wrong")]


def test_a_correction_of_an_old_judge_grade_is_listed_once_judged_again(history, capsys):
    root, con = history
    graders.override(con, 11, 0.4, False, "item 1 is not met", "robin")
    assert graders.stranded_corrections(con) == []
    d, item = batch(con, root, [11])
    (d / "grades.jsonl").write_text(line(item[11]) + "\n")
    CC.import_(con, d, "m", root)
    assert [(r["sample_id"], r["grader"]) for r in graders.stranded_corrections(con)] == [(11, "judge")]
    cli.main(["corrections", "--stranded"])
    out = capsys.readouterr().out
    assert "answer 11" in out and "item 1 is not met" in out and "judge_cc" in out
    cli.main(["judge", "status"])
    assert "1 correction no longer counts" in capsys.readouterr().out
