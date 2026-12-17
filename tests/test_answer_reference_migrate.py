"""Schema 8: task_version.expected and task_version.reference, filled from golden by what each version's graders read
it as. golden, the answers and the grades stay as they are; a sync after the step makes no task version."""
import json

from evalkit import db, migrations, sync, tasks

from test_ledger_fixture import build


def at_version_7(path, monkeypatch):
    """A database migrated by the code before step 8."""
    con = db.open_raw(path)
    with monkeypatch.context() as m:
        for v in [v for v in migrations.STEPS if v >= 8]:
            m.delitem(migrations.STEPS, v)
        m.setattr(migrations, "LATEST", max(migrations.STEPS))
        migrations.migrate(con, log=lambda *a: None)
    return con


def add_version(con, vid, grader, golden):
    con.execute("INSERT INTO task_version(id, task_id, version, hash, path, labels, spec, prompt, golden, files,"
                " created_at) VALUES (?, ?, 1, ?, 'p', '[]', ?, 'Q?', ?, '{}', 0)",
                (vid, f"math.t{vid}", f"h{vid}", json.dumps({"grader": grader}), golden))


def test_step_8_fills_expected_and_reference_by_what_the_graders_read(tmp_path, monkeypatch):
    con = at_version_7(tmp_path / "e.sqlite", monkeypatch)
    judge = {"type": "judge", "rubric": "r"}
    add_version(con, 1, {"type": "exact"}, "4")
    add_version(con, 2, {"type": "numeric"}, "4.5")
    add_version(con, 3, judge, '"A good answer."')
    add_version(con, 4, [{"type": "exact"}, judge], '"Paris"')   # golden was read both ways
    add_version(con, 5, {"type": "regex", "pattern": "x"}, '"x"')  # read by nothing
    add_version(con, 6, {"type": "exact"}, "null")                 # what sync wrote for a task without one
    add_version(con, 7, judge, None)
    con.commit()
    before = con.execute("SELECT id, golden FROM task_version ORDER BY id").fetchall()
    done = migrations.migrate(con, log=lambda *a: None)
    assert [v for v, _ in done][0] == 8
    assert dict(done)[8] == {"columns added": 2, "expected filled": 3, "reference filled": 2, "golden no grader read": 1}
    rows = {r[0]: (r[1], r[2]) for r in con.execute("SELECT id, expected, reference FROM task_version")}
    assert rows == {1: ("4", None), 2: ("4.5", None), 3: (None, '"A good answer."'), 4: ('"Paris"', '"Paris"'),
                    5: (None, None), 6: (None, None), 7: (None, None)}
    assert con.execute("SELECT id, golden FROM task_version ORDER BY id").fetchall() == before   # golden kept
    assert migrations.migrate(con, log=lambda *a: None) == []
    assert migrations.STEPS[8].apply(con) == {"golden no grader read": 1}   # by state: nothing left to fill
    con.close()


def test_on_the_fixture_history_step_8_changes_no_answer_grade_or_task_version(tmp_path, monkeypatch):
    root, path = build(tmp_path)
    raw = at_version_7(path, monkeypatch)
    keep = {t: raw.execute(f"SELECT * FROM {t} ORDER BY id").fetchall() for t in ("sample", "grade")}
    versions = raw.execute("SELECT id, hash, golden FROM task_version ORDER BY id").fetchall()
    raw.close()
    con = migrations.migrated(path)
    filled = {r["task_id"]: (r["expected"], r["reference"]) for r in con.execute(
        "SELECT task_id, expected, reference FROM task_version WHERE is_current")}
    assert filled == {"math.add": ("4", None), "math.mul": ("6", None), "vision.count": ("3", None),
                      "long_context.doc": ("7", None), "math.old": ("2", None), "knowledge.capital": (None, '"Paris"'),
                      "writing.essay": (None, None), "speed.probe": (None, None)}
    sync.run(con, root, log=lambda *a: None)
    assert [tuple(r) for r in con.execute("SELECT id, hash, golden FROM task_version ORDER BY id")] == \
        [tuple(r) for r in versions]                                    # no new version, golden as it was
    for t, rows in keep.items():   # results are append-only: the step wrote none
        assert [tuple(r) for r in con.execute(f"SELECT * FROM {t} ORDER BY id")] == [tuple(r) for r in rows]
    dim = con.execute("SELECT golden, expected, reference FROM dim_task_version WHERE task_id = 'knowledge.capital'"
                      " AND is_current").fetchone()
    assert tuple(dim) == ('"Paris"', None, '"Paris"')


def test_a_new_task_version_stores_expected_and_reference_and_no_golden(tmp_path):
    root, path = build(tmp_path)
    con = migrations.migrated(path)
    add = root / "tasks" / "math" / "add" / "task.yaml"
    add.write_text(add.read_text().replace("expected: 4", "expected: [4, four]"))
    tasks.sync(con, root)
    r = con.execute("SELECT version, golden, expected, reference FROM task_version WHERE task_id = 'math.add'"
                    " AND is_current").fetchone()
    assert tuple(r) == (2, None, '[4, "four"]', None)
