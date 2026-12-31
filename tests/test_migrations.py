"""`evalkit migrate` and opening the database: numbered steps, each idempotent and checked by state; db.connect only
opens, and refuses a database that is not at this code's schema."""
import os
import sqlite3
import time

import pytest

from conftest import new_db
from evalkit import db, migrations
from test_fixture import build

QUIET = dict(log=lambda *a: None)


def shape(path):
    """Everything about a database file that a migration could change: its objects and every row."""
    con = sqlite3.connect(path)
    objs = sorted(con.execute("SELECT type, name, sql FROM sqlite_master"))
    rows = {t: sorted(map(repr, con.execute(f"SELECT * FROM {t}")))
            for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    con.close()
    return objs, rows


def test_a_new_database_reaches_the_newest_schema_and_a_second_migrate_changes_nothing(tmp_path):
    path = tmp_path / "data" / "evalkit.sqlite"
    con = db.open_raw(path)
    done = migrations.migrate(con, **QUIET)
    assert [v for v, _ in done] == sorted(migrations.STEPS)
    assert db.schema_version(con) == migrations.LATEST
    con.close()   # the last connection checkpoints: a later write would change the file's bytes
    before = path.read_bytes()
    con = db.open_raw(path)
    lines = []
    assert migrations.pending(con) == [] and migrations.migrate(con, log=lines.append) == []
    con.close()
    assert path.read_bytes() == before and lines == []


def test_the_fixture_reaches_the_newest_and_keeps_every_row(tmp_path):
    _, path = build(tmp_path)
    old = sqlite3.connect(path)
    counts = {t: old.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in
              ("sample", "grade", "run", "task_version", "config_version", "suite_version")}
    old.close()
    con = migrations.migrated(path)
    assert db.schema_version(con) == migrations.LATEST
    assert {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in counts} == counts
    con.close()
    before = shape(path)
    migrations.migrated(path).close()   # idempotent
    assert shape(path) == before


def test_an_old_schema_is_refused(tmp_path):
    path = tmp_path / "old.sqlite"
    con = migrations.migrated(path)
    con.execute("UPDATE meta SET value = '4' WHERE key = 'schema_version'")
    con.commit()
    con.close()
    with pytest.raises(migrations.OldSchema, match="schema 4"):
        migrations.migrated(path)


def test_schema_11_cleanup_drops_unread_columns_and_keeps_the_answers(tmp_path):
    """A database at schema 11 still has the leftover columns; step 12 drops them and keeps every answer."""
    _, path = build(tmp_path)
    raw = sqlite3.connect(path)
    raw.execute("ALTER TABLE run ADD COLUMN suite_spec TEXT NOT NULL DEFAULT '{}'")
    raw.execute("ALTER TABLE run ADD COLUMN foreign_vram_mib INTEGER")
    raw.execute("ALTER TABLE task ADD COLUMN current_version_id INTEGER")
    raw.execute("ALTER TABLE config_version_info ADD COLUMN imported INTEGER NOT NULL DEFAULT 0")
    raw.execute("CREATE TABLE task_label (task_version_id INTEGER, label TEXT)")
    raw.execute("CREATE TABLE setup_rekey (id INTEGER PRIMARY KEY)")
    raw.execute("CREATE TABLE accepted_build (id INTEGER PRIMARY KEY)")
    raw.execute("CREATE TABLE config_support (name TEXT PRIMARY KEY, vision INTEGER NOT NULL, context INTEGER)")
    raw.execute("INSERT INTO config_support SELECT name, vision, context FROM config")
    raw.execute("INSERT INTO meta VALUES ('hash_rules_v2', 'x')")
    raw.execute("UPDATE meta SET value = '11' WHERE key = 'schema_version'")
    n = raw.execute("SELECT COUNT(*) FROM sample").fetchone()[0]
    raw.commit()
    raw.close()
    con = migrations.migrated(path)
    assert db.schema_version(con) == migrations.LATEST
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert not ({"task_label", "setup_rekey", "accepted_build", "config_support"} & tables)
    assert "suite_spec" not in {r[1] for r in con.execute("PRAGMA table_info(run)")}
    assert "imported" not in {r[1] for r in con.execute("PRAGMA table_info(config_version_info)")}
    assert "current_version_id" not in {r[1] for r in con.execute("PRAGMA table_info(task)")}
    assert con.execute("SELECT COUNT(*) FROM sample").fetchone()[0] == n
    assert con.execute("SELECT 1 FROM meta WHERE key = 'hash_rules_v2'").fetchone() is None
    con.close()
    before = shape(path)
    migrations.migrated(path).close()
    assert shape(path) == before


def test_commands_refuse_a_database_that_is_not_at_this_codes_schema(tmp_path):
    path = tmp_path / "data" / "evalkit.sqlite"
    with pytest.raises(db.SchemaMismatch, match="no database.*evalkit migrate"):
        db.connect(path)
    with pytest.raises(db.SchemaMismatch, match="no database"):
        db.connect(path, readonly=True)
    assert not path.exists()   # opening never creates it
    (tmp_path / "legacy").mkdir()
    _, legacy = build(tmp_path / "legacy")
    raw = sqlite3.connect(legacy)
    raw.execute("UPDATE meta SET value = '11' WHERE key = 'schema_version'")
    raw.commit()
    raw.close()
    for readonly in (False, True):
        with pytest.raises(db.SchemaMismatch, match=f"schema 11, this code needs schema {migrations.LATEST}"):
            db.connect(legacy, readonly=readonly)
    assert sqlite3.connect(legacy).execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0] == "11"


def test_a_database_newer_than_the_code_can_be_read_but_not_written(tmp_path):
    path = tmp_path / "e.sqlite"
    con = migrations.migrated(path)
    migrations.stamp(con, migrations.LATEST + 1)
    con.commit()
    con.close()
    with pytest.raises(db.SchemaMismatch, match="newer than this code"):
        db.connect(path)
    assert db.connect(path, readonly=True).execute("SELECT COUNT(*) FROM fact_answer").fetchone()[0] == 0


def test_a_read_only_connection_writes_nothing_and_reads_with_the_codes_views(tmp_path):
    path = tmp_path / "e.sqlite"
    con = migrations.migrated(path)
    con.execute("PRAGMA journal_mode=DELETE")   # every write then changes the file itself
    con.execute("DROP VIEW main.to_run")        # a view the file lacks (older code made it, or none did)
    con.commit()
    con.close()
    before = path.read_bytes()
    ro = db.connect(path, readonly=True)
    assert ro.execute("SELECT COUNT(*) FROM to_run").fetchone()[0] == 0   # the TEMP copy from views.py
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        ro.execute("INSERT INTO meta VALUES ('x', 'y')")
    ro.close()
    assert path.read_bytes() == before
    assert migrations.status(path)["pending"] == [] and path.read_bytes() == before


def test_a_new_step_runs_once_and_commands_wait_for_it(tmp_path, monkeypatch):
    path = tmp_path / "e.sqlite"
    migrations.migrated(path).close()   # a database made by the code before the new step
    new, have = migrations.LATEST + 1, migrations.LATEST
    calls = []

    def add_column(con):
        calls.append(1)
        if "note" in {r[1] for r in con.execute("PRAGMA table_info(grade)")}:
            return {}
        con.execute("ALTER TABLE grade ADD COLUMN note TEXT")
        return {"columns added": 1}
    monkeypatch.setitem(migrations.STEPS, new, migrations.Step(new, "grade.note", add_column))
    monkeypatch.setattr(migrations, "LATEST", new)
    with pytest.raises(db.SchemaMismatch, match=f"schema {have}, this code needs schema {new}"):
        db.connect(path)
    assert [s.version for s in migrations.pending(db.open_raw(path))] == [new]
    con = migrations.migrated(path)
    assert db.schema_version(con) == new and "note" in {r[1] for r in con.execute("PRAGMA table_info(grade)")}
    migrations.migrated(path)
    assert calls == [1]   # the stamp says it is done: not run again


def test_a_failed_step_leaves_the_version_before(tmp_path, monkeypatch):
    path = tmp_path / "e.sqlite"
    migrations.migrated(path).close()

    def half(con):
        con.execute("ALTER TABLE grade ADD COLUMN note TEXT")
        raise RuntimeError("injected failure")
    new = migrations.LATEST + 1
    monkeypatch.setitem(migrations.STEPS, new, migrations.Step(new, "half a step", half))
    monkeypatch.setattr(migrations, "LATEST", new)
    with pytest.raises(RuntimeError, match="injected failure"):
        migrations.migrated(path)
    raw = sqlite3.connect(path)
    assert raw.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0] == str(new - 1)
    assert "note" not in {r[1] for r in raw.execute("PRAGMA table_info(grade)")}


def test_no_step_runs_while_the_gpu_lease_is_held_and_a_crashed_run_does_not_stop_one(tmp_path, monkeypatch):
    path = tmp_path / "e.sqlite"
    con = migrations.migrated(path)
    con.execute("INSERT INTO environment VALUES (1, 'e', '{}', 0)")
    con.execute("INSERT INTO config(id, name, created_at) VALUES (1, 'c', 0)")
    con.execute("INSERT INTO config_version(id, config_id, version, hash, spec, created_at) VALUES (1, 1, 1, 'h', '{}', 0)")
    con.execute("INSERT INTO run(id, suite, config_version_id, environment_id, params_hash, started_at)"
                " VALUES (7, 's', 1, 1, 'p', 0)")   # status running
    now = time.time()
    con.execute("INSERT INTO lease (resource, holder_pid, purpose, run_id, acquired_at, renewed_at, expires_at)"
                " VALUES ('gpu', 1, 'run', 7, ?, ?, ?)", (now, now, now + 60))   # run 7 is going
    con.commit()
    con.close()
    new = migrations.LATEST + 1
    monkeypatch.setitem(migrations.STEPS, new, migrations.Step(new, "nothing", lambda con: {}))
    monkeypatch.setattr(migrations, "LATEST", new)
    monkeypatch.delenv(migrations.IGNORE_RUNS, raising=False)
    with pytest.raises(migrations.UnfinishedRuns, match="run 7 .* holds the GPU"):
        migrations.migrated(path)
    con = sqlite3.connect(path)
    con.execute("UPDATE lease SET expires_at = ?", (now - 1,))   # it crashed: nothing renews its lease
    con.commit()
    con.close()
    assert db.schema_version(migrations.migrated(path)) == new   # its row still says running; it stops nothing


def test_views_an_older_code_rewrote_are_stored_again(tmp_path):
    path = tmp_path / "evalkit.sqlite"
    migrations.migrated(path).close()
    con = sqlite3.connect(path)   # code from before views_hash: rewrites a view on connect, leaves meta alone
    con.execute("DROP VIEW fact_answer")
    con.execute("CREATE VIEW fact_answer AS SELECT 1 AS older")
    con.commit()
    con.close()
    con = db.open_raw(path)
    migrations.migrate(con, **QUIET)
    con.close()
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    assert "older" not in con.execute("SELECT sql FROM sqlite_master WHERE name = 'fact_answer'").fetchone()[0]
    con.execute("SELECT COUNT(*) FROM fact_answer")
    con.close()


def test_migrate_refuses_a_database_newer_than_the_code(tmp_path):
    path = tmp_path / "evalkit.sqlite"
    migrations.migrated(path).close()
    con = db.open_raw(path)
    migrations.stamp(con, migrations.LATEST + 1)
    con.execute("DROP VIEW fact_answer")
    con.execute("CREATE VIEW fact_answer AS SELECT 1 AS newer")
    con.commit()
    with pytest.raises(db.SchemaMismatch, match="newer than this code"):
        migrations.migrate(con, **QUIET)
    assert "newer" in con.execute("SELECT sql FROM sqlite_master WHERE name = 'fact_answer'").fetchone()[0]
    con.close()


def test_missing_codes_say_to_migrate(tmp_path):
    path = tmp_path / "evalkit.sqlite"
    migrations.migrated(path).close()
    con = sqlite3.connect(path)   # code that knows a kind this database lacks
    con.execute("DELETE FROM error_kind WHERE kind = 'timeout'")
    con.commit()
    con.close()
    with pytest.raises(db.SchemaMismatch, match="evalkit migrate") as e:
        db.connect(path)
    assert "newer" not in str(e.value) and "timeout" in str(e.value)
    assert migrations.status(path)["pending"] == [(None, "add the codes timeout")]
    migrations.migrated(path).close()
    assert migrations.status(path)["pending"] == []


def test_unfinished_runs_are_checked_inside_the_write_lock(tmp_path, monkeypatch):
    _, path = build(tmp_path)
    raw = sqlite3.connect(path)
    raw.execute("UPDATE meta SET value = '11' WHERE key = 'schema_version'")
    raw.commit()
    raw.close()
    checked = []
    real = migrations.refuse_while_running

    def refuse(con, version=None):
        checked.append((version, con.in_transaction))
        real(con, version)
    monkeypatch.setattr(migrations, "refuse_while_running", refuse)
    migrations.migrated(path).close()
    assert (12, True) in checked


def migrate_to(path, version, monkeypatch) -> dict:
    """Migrate as the code did whose newest step was `version`; what each step changed."""
    with monkeypatch.context() as mp:
        mp.setattr(migrations, "STEPS", {v: s for v, s in migrations.STEPS.items() if v <= version})
        mp.setattr(migrations, "LATEST", version)
        con = db.open_raw(path)
        try:
            return dict(migrations.migrate(con, **QUIET))
        finally:
            con.close()


# ---------- step 15: queue_item and lease are rebuilt ----------

@pytest.fixture
def schema_14(tmp_path, monkeypatch):
    """A database made by the code before step 15, with queue items that a run, a study run and a lease point at."""
    path = tmp_path / "e.sqlite"
    with monkeypatch.context() as mp:
        mp.setattr(migrations, "STEPS", {v: s for v, s in migrations.STEPS.items() if v <= 14})
        mp.setattr(migrations, "LATEST", 14)
        con = db.open_raw(path)
        migrations.migrate(con, **QUIET)
    for i in range(1, 6):
        con.execute("INSERT INTO queue_item (id, kind, suite, config, study, state, position, added_at, outcome, estimate)"
                    " VALUES (?, ?, 's', 'c', NULL, 'done', ?, ?, 'done', '{}')",
                    (i, "study" if i == 2 else "suite_run", i, 100.0 + i))
    con.execute("DELETE FROM queue_item WHERE id = 5")   # the next id is still 6
    con.execute("INSERT INTO environment VALUES (1, 'e', '{}', 0)")
    con.execute("INSERT INTO config (id, name, created_at) VALUES (1, 'c', 0)")
    con.execute("INSERT INTO config_version (id, config_id, version, hash, spec, created_at) VALUES (1, 1, 1, 'h', '{}', 0)")
    con.execute("INSERT INTO run (id, suite, config_version_id, environment_id, params_hash, started_at, queue_item_id)"
                " VALUES (7, 's', 1, 1, 'p', 0, 3)")
    con.execute("INSERT INTO explore_run (id, study, study_hash, spec, started_at, status, queue_item_id)"
                " VALUES (4, 'x', 'h', '{}', 0, 'done', 2)")
    con.execute("INSERT INTO lease (resource, holder_pid, purpose, queue_item_id, run_id, acquired_at, renewed_at,"
                " expires_at) VALUES ('gpu', 1, 'run', 3, 7, 1, 2, 3)")   # expired long ago
    con.commit()
    assert db.schema_version(con) == 14
    con.close()
    return path


def table_rows(path, *tables):
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    out = {t: [dict(r) for r in con.execute(f"SELECT * FROM {t} ORDER BY 1")] for t in tables}
    con.close()
    return out


def test_step_15_keeps_the_queue_its_ids_its_index_and_everything_that_points_at_it(schema_14, monkeypatch):
    tables = ("queue_item", "lease", "run", "explore_run")
    before = table_rows(schema_14, *tables)
    migrate_to(schema_14, 17, monkeypatch)
    con = db.open_raw(schema_14)
    assert db.schema_version(con) == 17
    after = table_rows(schema_14, *tables)
    new = {"queue_item": {"parallel": None, "poweroff": None}, "lease": {"parallel_run_id": None}}
    assert after == {t: [{**r, **new.get(t, {})} for r in rows] for t, rows in before.items()}
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    assert con.execute("SELECT tbl_name FROM sqlite_master WHERE name = 'ix_queue_item_line'").fetchone()[0] == "queue_item"
    # the tables that point at the queue still do, by its name, and SQLite enforces it
    assert {r["table"] for t in ("run", "explore_run", "lease", "parallel_run")
            for r in con.execute(f"PRAGMA foreign_key_list({t})")} >= {"queue_item"}
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        con.execute("DELETE FROM queue_item WHERE id = 3")
    con.rollback()
    iid = con.execute("INSERT INTO queue_item (kind, parallel, state, position, added_at)"
                      " VALUES ('parallel', 'p', 'waiting', 9, 0)").lastrowid
    assert iid == 6   # an id is never reused, also one whose row is gone
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        con.execute("INSERT INTO queue_item (kind, state, position, added_at) VALUES ('other', 'waiting', 9, 0)")
    con.close()


def test_step_15_changes_nothing_the_second_time(schema_14):
    migrations.migrated(schema_14).close()
    before = shape(schema_14)
    con = db.open_raw(schema_14)
    migrations.stamp(con, 14)   # as if its stamp were lost: the state says it is done
    con.commit()
    assert not any(dict(migrations.migrate(con, **QUIET)).values())
    con.close()
    assert shape(schema_14) == before


def test_step_15_refuses_while_the_gpu_is_held(schema_14):
    now = time.time()
    con = sqlite3.connect(schema_14)
    con.execute("UPDATE lease SET expires_at = ?", (now + 60,))
    con.commit()
    con.close()
    before = shape(schema_14)
    with pytest.raises(migrations.UnfinishedRuns, match="run 7 .* holds the GPU"):
        migrations.migrated(schema_14)
    assert shape(schema_14) == before


def test_a_failure_in_step_15_leaves_schema_14_as_it_was(schema_14, monkeypatch):
    before = shape(schema_14)
    monkeypatch.setattr(migrations, "LEASE_15", "CREATE TABLE lease_15 (resource TEXT)")   # the copy fails
    con = db.open_raw(schema_14)
    with pytest.raises(sqlite3.OperationalError):
        migrations.migrate(con, **QUIET)
    assert con.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    con.close()
    assert shape(schema_14) == before


# ---------- step 16: how long something took is `duration_s` ----------

DURATIONS = ("sample", "explore_measure", "parallel_request")


@pytest.fixture
def schema_15(tmp_path):
    """The fixture's history as the code before step 16 stored it, with a row in each table that has a duration."""
    _, path = build(tmp_path)
    con = sqlite3.connect(path)
    for (view,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'view'").fetchall():
        con.execute(f"DROP VIEW {view}")
    for table in DURATIONS:
        con.execute(f"ALTER TABLE {table} RENAME COLUMN duration_s TO wall_s")
    con.execute("CREATE VIEW fact_answer AS SELECT wall_s FROM sample")   # a stored view that reads the old name
    con.execute("INSERT INTO explore_run (id, study, study_hash, spec, started_at, status) VALUES (1, 'x', 'h', '{}', 0, 'done')")
    con.execute("INSERT INTO explore_candidate (id, explore_run_id, grp, name) VALUES (1, 1, 'g', 'c')")
    con.execute("INSERT INTO explore_measure (candidate_id, round, probe, status, wall_s) VALUES (1, 1, 'long', 'ok', 2.5)")
    con.execute("INSERT INTO parallel_run (id, test, test_hash, spec, started_at, status) VALUES (1, 'p', 'h', '{}', 0, 'done')")
    con.execute("INSERT INTO parallel_setup (id, parallel_run_id, position, config) VALUES (1, 1, 0, 'alpha')")
    con.execute("INSERT INTO parallel_request (parallel_setup_id, workload, level, n, client, started_at, wall_s)"
                " VALUES (1, 'chat', 1, 0, 0, 0, 3.5)")
    con.execute("UPDATE meta SET value = '15' WHERE key = 'schema_version'")
    con.commit()
    con.close()
    return path


def test_step_16_renames_the_durations_and_keeps_every_value(schema_15):
    before = table_rows(schema_15, *DURATIONS)
    assert all(rows and "wall_s" in rows[0] for rows in before.values())
    con = migrations.migrated(schema_15)
    assert db.schema_version(con) == migrations.LATEST
    con.close()
    assert table_rows(schema_15, *DURATIONS) == {
        t: [{("duration_s" if k == "wall_s" else k): v for k, v in r.items()} for r in rows] for t, rows in before.items()}
    after = shape(schema_15)
    con = db.open_raw(schema_15)
    migrations.stamp(con, 15)   # as if its stamp were lost: the state says it is done
    con.commit()
    assert dict(migrations.migrate(con, **QUIET))[16] == {}
    con.close()
    assert shape(schema_15) == after


# ---------- step 17: the queue takes holds ----------

@pytest.fixture
def schema_16(schema_14, monkeypatch):
    """The queue of `schema_14` as the code before step 17 stored it."""
    migrate_to(schema_14, 16, monkeypatch)
    return schema_14


def test_step_17_lets_the_queue_take_holds_and_keeps_every_item(schema_16, monkeypatch):
    tables = ("queue_item", "lease", "run", "explore_run")
    before = table_rows(schema_16, *tables)
    migrate_to(schema_16, 17, monkeypatch)
    con = db.open_raw(schema_16)
    assert db.schema_version(con) == 17
    after = table_rows(schema_16, *tables)
    assert after == {t: [{**r, **({"poweroff": None} if t == "queue_item" else {})} for r in rows]
                     for t, rows in before.items()}
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    assert con.execute("SELECT tbl_name FROM sqlite_master WHERE name = 'ix_queue_item_line'").fetchone()[0] == "queue_item"
    iid = con.execute("INSERT INTO queue_item (kind, state, position, added_at) VALUES ('hold', 'waiting', 9, 0)").lastrowid
    assert iid == 6   # an id is never reused
    con.close()


def test_step_17_changes_nothing_the_second_time(schema_16, monkeypatch):
    migrate_to(schema_16, 17, monkeypatch)
    before = shape(schema_16)
    con = db.open_raw(schema_16)
    migrations.stamp(con, 16)
    con.commit()
    con.close()
    assert migrate_to(schema_16, 17, monkeypatch) == {17: {}}
    assert shape(schema_16) == before


# ---------- step 18: the queue is paused, an item is postponed ----------

@pytest.fixture
def schema_17(schema_16, monkeypatch):
    """A queue on hold as the code before step 18 stored it: a paused item, one that was asked to pause, a hold, and one
    that hold put back in line."""
    migrate_to(schema_16, 17, monkeypatch)
    con = db.open_raw(schema_16)
    con.executemany(
        "INSERT INTO queue_item (id, kind, suite, config, state, position, added_at, stop_asked, paused_at, resumed_at,"
        " held_at, outcome, poweroff) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?)",
        [(21, "suite_run", "s", "c", "paused", 21, None, 5.0, 4.0, None, "interrupted", None),
         (22, "suite_run", "s", "c", "interrupted", 22, "pause", None, None, None, None, None),
         (23, "hold", None, None, "waiting", 23, None, None, None, None, None, "token"),
         (24, "suite_run", "s", "c", "waiting", 24, None, None, None, 7.0, "held", None)])
    con.execute("UPDATE queue_control SET on_hold = 1, changed_at = 3.0")
    con.commit()
    con.close()
    return schema_16


def test_step_18_renames_the_queues_words_and_keeps_every_row(schema_17):
    tables = ("queue_item", "queue_control", "lease", "run", "explore_run")
    before = table_rows(schema_17, *tables)
    con = migrations.migrated(schema_17)
    assert db.schema_version(con) == migrations.LATEST
    after = table_rows(schema_17, *tables)
    assert after["queue_control"] == [{"id": 1, "paused": 1, "changed_at": 3.0}]
    assert {t: after[t] for t in tables[2:]} == {t: before[t] for t in tables[2:]}
    old, new = ({r["id"]: r for r in rows["queue_item"]} for rows in (before, after))
    assert list(new) == list(old)
    assert (new[21]["state"], new[21]["postponed_at"], new[21]["requeued_at"]) == ("postponed", 5.0, 4.0)
    assert new[22]["stop_asked"] == "postpone"
    assert (new[23]["kind"], new[23]["poweroff"]) == ("pause", "token")
    assert (new[24]["state"], new[24]["requeued_at"], new[24]["outcome"]) == ("waiting", 7.0, "interrupted")
    same = set(old[21]) - {"kind", "state", "stop_asked", "outcome", "paused_at", "resumed_at", "held_at"}
    assert set(new[21]) == same | {"kind", "state", "stop_asked", "outcome", "postponed_at", "requeued_at"}
    assert all(new[i][c] == old[i][c] for i in old for c in same)
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    assert con.execute("SELECT tbl_name FROM sqlite_master WHERE name = 'ix_queue_item_line'").fetchone()[0] == "queue_item"
    iid = con.execute("INSERT INTO queue_item (kind, state, position, added_at, stop_asked)"
                      " VALUES ('pause', 'waiting', 9, 0, 'requeue')").lastrowid
    assert iid == 25   # an id is never reused
    con.close()


def test_step_18_changes_nothing_the_second_time(schema_17):
    migrations.migrated(schema_17).close()
    before = shape(schema_17)
    con = db.open_raw(schema_17)
    migrations.stamp(con, 17)
    con.commit()
    assert dict(migrations.migrate(con, **QUIET))[18] == {}
    con.close()
    assert shape(schema_17) == before


def test_step_18_waits_for_a_run_that_goes_on(schema_17):
    con = db.open_raw(schema_17)
    con.execute("DELETE FROM lease")
    con.execute("INSERT INTO lease (resource, holder_pid, purpose, acquired_at, renewed_at, expires_at)"
                " VALUES ('gpu', ?, 'run', ?, ?, ?)", (os.getppid(), time.time(), time.time(), time.time() + 60))
    con.commit()
    con.close()
    before = shape(schema_17)
    with pytest.raises(migrations.UnfinishedRuns):
        migrations.migrated(schema_17)
    assert shape(schema_17) == before


def test_a_database_older_than_the_baseline_is_refused_and_told_which_commit_migrates_it(tmp_path):
    con = new_db(tmp_path / "old.sqlite")
    migrations.stamp(con, migrations.BASELINE - 1)
    con.commit()
    with pytest.raises(migrations.OldSchema, match=r"schema 10, older than .*git checkout b8ad32e"):
        migrations.migrate(con, **QUIET)


# ---------- step 19: whether a config thinks ----------

def test_step_19_adds_thinking_and_changes_nothing_the_second_time(tmp_path):
    _, path = build(tmp_path)
    con = db.open_raw(path)
    migrations._drop_views(con)
    con.execute("ALTER TABLE config DROP COLUMN thinking")
    migrations.stamp(con, 18)
    con.commit()
    before = table_rows(path, "config")["config"]
    assert dict(migrations.migrate(con, **QUIET))[19] == {"columns added": 1}
    assert table_rows(path, "config")["config"] == [{**r, "thinking": 1} for r in before]
    after = shape(path)
    migrations.stamp(con, 18)
    con.commit()
    assert dict(migrations.migrate(con, **QUIET))[19] == {}
    con.close()
    assert shape(path) == after


# ---------- step 20: the languages of a config's model ----------

def test_step_20_adds_the_languages_of_a_config_as_unknown(schema_17, monkeypatch):
    migrate_to(schema_17, 19, monkeypatch)
    con = db.open_raw(schema_17)
    con.execute("INSERT INTO config (name, created_at, vision, context) VALUES ('step-20', 1, 1, 4096)")
    con.commit()
    con.close()
    before = table_rows(schema_17, "config")["config"]
    con = migrations.migrated(schema_17)
    assert db.schema_version(con) == migrations.LATEST
    con.close()
    assert table_rows(schema_17, "config")["config"] == [{**r, "languages": None} for r in before]
    con = db.open_raw(schema_17)
    migrations.stamp(con, 19)   # as if its stamp were lost: the state says it is done
    con.commit()
    assert dict(migrations.migrate(con, **QUIET))[20] == {}
    con.close()


# ---------- step 23: the effort of a config ----------

def test_step_23_adds_the_effort_off_where_nothing_thinks_and_changes_nothing_the_second_time(schema_17, monkeypatch):
    migrate_to(schema_17, 22, monkeypatch)
    con = db.open_raw(schema_17)
    migrations._drop_views(con)
    for c in {"effort", "effort_of"} & migrations._columns(con, "config"):   # the fixture is made at today's schema
        con.execute(f"ALTER TABLE config DROP COLUMN {c}")
    con.execute("INSERT INTO config (name, created_at, thinking) VALUES ('step-23', 1, 0)")
    con.commit()
    con.close()
    before = table_rows(schema_17, "config")["config"]
    con = migrations.migrated(schema_17)
    con.close()
    assert table_rows(schema_17, "config")["config"] == [
        {**r, "effort": None if r["thinking"] else "off", "effort_of": None} for r in before]
    after = shape(schema_17)
    con = db.open_raw(schema_17)
    migrations.stamp(con, 22)
    con.commit()
    assert dict(migrations.migrate(con, **QUIET))[23] == {}
    con.close()
    assert shape(schema_17) == after
