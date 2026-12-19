"""`evalkit migrate` and opening the database: numbered steps, each idempotent and checked by state; db.connect only
opens, and refuses a database that is not at this code's schema."""
import sqlite3
import time

import pytest

from evalkit import db, migrations
from test_ledger_fixture import build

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
