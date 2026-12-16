"""`evalkit migrate` and opening the database: numbered steps, each idempotent and checked by state; db.connect only
opens, and refuses a database that is not at this code's schema."""
import json
import sqlite3
import time

import pytest

from evalkit import db, migrations
from evalkit.tasks import content_hash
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


def test_the_live_shape_of_schema_4_reaches_the_newest_and_keeps_every_row(tmp_path):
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


# The layout before schema 4: one `config` row per exact setup (several sharing a name), answers and runs pointing at
# it through config_id, answer states as text in sample.status and sample.error.
SCHEMA_3 = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE config (id INTEGER PRIMARY KEY, name TEXT NOT NULL, hash TEXT NOT NULL UNIQUE, spec TEXT NOT NULL,
  created_at REAL NOT NULL);
CREATE TABLE config_info (config_id INTEGER PRIMARY KEY REFERENCES config(id), model_id INTEGER, quant TEXT,
  variant TEXT, engine TEXT, engine_build TEXT, context INTEGER, sampling TEXT, imported INTEGER NOT NULL DEFAULT 0);
CREATE TABLE environment (id INTEGER PRIMARY KEY, hash TEXT NOT NULL UNIQUE, spec TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE task_version (id INTEGER PRIMARY KEY, task_id TEXT NOT NULL, version INTEGER NOT NULL,
  hash TEXT NOT NULL UNIQUE, path TEXT NOT NULL, title TEXT, labels TEXT NOT NULL, difficulty TEXT, spec TEXT NOT NULL,
  prompt TEXT NOT NULL, system TEXT, golden TEXT, files TEXT NOT NULL, created_at REAL NOT NULL,
  is_current INTEGER NOT NULL DEFAULT 1, UNIQUE (task_id, version));
CREATE TABLE run (id INTEGER PRIMARY KEY, suite TEXT NOT NULL, suite_spec TEXT NOT NULL,
  config_id INTEGER NOT NULL REFERENCES config(id), environment_id INTEGER NOT NULL REFERENCES environment(id),
  params_hash TEXT NOT NULL, argv TEXT, evalkit_commit TEXT, started_at REAL NOT NULL, finished_at REAL,
  status TEXT NOT NULL DEFAULT 'running', notes TEXT, load_s REAL, server_log TEXT);
CREATE TABLE sample (id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES run(id),
  task_version_id INTEGER NOT NULL REFERENCES task_version(id), config_id INTEGER NOT NULL REFERENCES config(id),
  params_hash TEXT NOT NULL, params TEXT NOT NULL, rep INTEGER NOT NULL, status TEXT NOT NULL, error TEXT,
  request TEXT NOT NULL, response TEXT, content TEXT, reasoning TEXT, finish_reason TEXT, started_at REAL NOT NULL,
  wall_s REAL, prompt_tokens INTEGER, gen_tokens INTEGER, prompt_tps REAL, gen_tps REAL, draft_n INTEGER,
  draft_accepted INTEGER, vram_peak_mib INTEGER, rss_peak_mib INTEGER, extra TEXT);
INSERT INTO meta VALUES ('schema_version', '3');
INSERT INTO config VALUES (1, 'alpha', 'h1', '{"name": "alpha", "endpoint": {"type": "openai", "url": "u1"}}', 10),
                          (2, 'alpha', 'h2', '{"name": "alpha", "endpoint": {"type": "openai", "url": "u2"}}', 20),
                          (3, 'beta', 'h3', '{"name": "beta", "endpoint": {"type": "openai", "url": "u3"}}', 15);
INSERT INTO environment VALUES (1, 'e', '{}', 0);
INSERT INTO task_version VALUES (1, 'math.q', 1, 'old', 'tasks/math/q', NULL, '[]', NULL, '{}', 'Q?', NULL, NULL,
  '{"task.yaml": "id: math.q\\ngrader: {type: exact}\\nprompt: Q?\\n"}', 0, 1);
INSERT INTO run(id, suite, suite_spec, config_id, environment_id, params_hash, started_at, status)
  VALUES (1, 's', '{}', 1, 1, 'p', 0, 'done'), (2, 's', '{}', 2, 1, 'p', 1, 'done');
INSERT INTO sample(id, run_id, task_version_id, config_id, params_hash, params, rep, status, error, request, started_at)
  VALUES (1, 1, 1, 1, 'p', '{}', 1, 'superseded', 'superseded by sample 2: config v1 -> v2', '{}', 0),
         (2, 2, 1, 2, 'p', '{}', 1, 'ok', NULL, '{}', 1),
         (3, 2, 1, 2, 'p', '{}', 2, 'error', 'URLError: Connection refused', '{}', 2);
"""


def test_a_database_from_before_schema_4_reaches_the_newest(tmp_path):
    path = tmp_path / "old.sqlite"
    sqlite3.connect(path).executescript(SCHEMA_3)
    con = migrations.migrated(path)
    assert db.schema_version(con) == migrations.LATEST
    rows = lambda sql: [tuple(r) for r in con.execute(sql)]
    assert rows("SELECT id, name FROM config ORDER BY id") == [(1, "alpha"), (2, "beta")]
    assert rows("SELECT id, config_id, version FROM config_version ORDER BY id") == [(1, 1, 1), (2, 1, 2), (3, 2, 1)]
    assert rows("SELECT id, config_version_id, status, superseded_by, error_kind FROM sample") == [
        (1, 1, "ok", 2, None), (2, 2, "ok", None, None), (3, 2, "error", None, "server_down")]
    files = con.execute("SELECT files FROM task_version").fetchone()[0]
    assert con.execute("SELECT hash FROM task_version").fetchone()[0] == content_hash(json.loads(files))   # rehashed
    assert con.execute("SELECT COUNT(*) FROM fact_answer").fetchone()[0] == 3   # the views are there
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []


def test_commands_refuse_a_database_that_is_not_at_this_codes_schema(tmp_path):
    path = tmp_path / "data" / "evalkit.sqlite"
    with pytest.raises(db.SchemaMismatch, match="no database.*evalkit migrate"):
        db.connect(path)
    with pytest.raises(db.SchemaMismatch, match="no database"):
        db.connect(path, readonly=True)
    assert not path.exists()   # opening never creates it
    (tmp_path / "legacy").mkdir()
    _, legacy = build(tmp_path / "legacy")
    for readonly in (False, True):
        with pytest.raises(db.SchemaMismatch, match=f"schema 4, this code needs schema {migrations.LATEST}"):
            db.connect(legacy, readonly=readonly)
    assert sqlite3.connect(legacy).execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0] == "4"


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
    con.execute("INSERT INTO run(id, suite, suite_spec, config_version_id, environment_id, params_hash, started_at)"
                " VALUES (7, 's', '{}', 1, 1, 'p', 0)")   # status running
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
    _, path = build(tmp_path)   # schema 4: step 5 moves answer states
    checked = []
    real = migrations.refuse_while_running

    def refuse(con, version=None):
        checked.append((version, con.in_transaction))
        real(con, version)
    monkeypatch.setattr(migrations, "refuse_while_running", refuse)
    migrations.migrated(path).close()
    assert (5, True) in checked
