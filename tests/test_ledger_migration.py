"""The schema-5 migration: answer states move out of sample.status and the text in sample.error into their own
columns. Runs on the fixture history (tests/test_ledger_fixture.py), which holds the live shapes of 2026-12-15, through
`evalkit migrate` (migrations.migrate)."""
import sqlite3

import pytest

from evalkit import db, migrations
from test_ledger_fixture import build


def migrate(path):
    """`evalkit migrate` on the database at path; a connection for writing to it."""
    return migrations.migrated(path)


def legacy(tmp_path):
    root, path = build(tmp_path)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    return root, path, con


def test_migration_moves_states_into_columns(tmp_path):
    _, path, _ = legacy(tmp_path)
    con = migrate(path)
    rows = {r["id"]: dict(r) for r in con.execute(
        "SELECT id, status, error_kind, error_detail, superseded_by, invalid_code, invalid_note FROM sample")}
    assert {r["status"] for r in rows.values()} == {"ok", "error"}
    assert rows[4] == {"id": 4, "status": "ok", "error_kind": None, "error_detail": None, "superseded_by": 5,
                       "invalid_code": None, "invalid_note": None}
    assert rows[6]["superseded_by"] == 7
    assert rows[9]["invalid_code"] == "seed_reused"
    assert rows[9]["invalid_note"] == "rep>1 ran with the rep-1 seed (fixed in evalkit 2026-12-13)"
    assert rows[9]["error_detail"] is None
    # the errors keep their text and get a kind: all three are a server that was down
    assert {i: (rows[i]["error_kind"], rows[i]["error_detail"][:20]) for i in (8, 16, 30)} == {
        8: ("server_down", "URLError: <urlopen e"), 16: ("server_down", "HTTPError: HTTP Erro"),
        30: ("server_down", "error: <urlopen erro")}
    assert sum(1 for r in rows.values() if r["superseded_by"] is None and r["invalid_code"] is None
               and r["status"] == "ok") == 27
    assert con.execute("SELECT meaning FROM invalid_reason WHERE code = 'sampling_missing'").fetchone()


def test_migration_counts_and_runs_once(tmp_path):
    _, path, con = legacy(tmp_path)
    con.execute("PRAGMA foreign_keys=ON")
    assert migrations.migrate_answer_state(con) == {"superseded": 2, "invalid": 1, "error": 3}
    assert migrations.migrate_answer_state(con) == {}   # checked by state: nothing left in the old shape
    index = con.execute("SELECT sql FROM sqlite_master WHERE name = 'ux_sample_ok'").fetchone()[0]
    assert "superseded_by IS NULL" in index and "invalid_code IS NULL" in index
    assert con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0] == "5"


def test_the_superseded_notes_are_kept(tmp_path):
    _, path, _ = legacy(tmp_path)
    con = migrate(path)
    notes = dict(con.execute("SELECT id, superseded_note FROM sample WHERE superseded_by IS NOT NULL"))
    assert notes == {4: "superseded by sample 5: config v2 -> v3",
                     6: "superseded by sample 7: answer format now enforced (structured output)"}


def old_shape(path):
    """What code from before schema 5 sees: sample.error, the old statuses, schema_version 4."""
    con = sqlite3.connect(path)
    cols = {r[1] for r in con.execute("PRAGMA table_info(sample)")}
    return ("error" in cols, "error_kind" in cols,
            dict(con.execute("SELECT status, COUNT(*) FROM sample GROUP BY status")),
            con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0])


OLD = (True, False, {"ok": 27, "error": 3, "invalid": 1, "superseded": 2}, "4")


def test_a_failed_migration_leaves_the_old_shape(tmp_path, monkeypatch):
    _, path, con = legacy(tmp_path)
    con.close()

    def broken(text, default="request"):   # fails after the schema changes and the superseded rows moved
        raise RuntimeError("injected failure")
    monkeypatch.setattr(db, "legacy_error_kind", broken)
    with pytest.raises(RuntimeError, match="injected failure"):
        migrate(path)
    assert old_shape(path) == OLD
    sqlite3.connect(path).execute("SELECT error FROM sample WHERE status = 'superseded'").fetchall()
    with pytest.raises(db.SchemaMismatch, match="schema 4.*evalkit migrate"):
        db.connect(path)   # commands refuse the database until it is migrated
    monkeypatch.undo()
    migrate(path)   # and it runs once the cause is gone
    assert old_shape(path)[:2] == (False, True)


def test_the_migration_waits_for_unfinished_runs(tmp_path, monkeypatch):
    _, path, con = legacy(tmp_path)
    con.execute("UPDATE run SET status = 'running', finished_at = NULL WHERE id IN (2, 3)")
    con.commit()
    con.close()
    monkeypatch.delenv(migrations.IGNORE_RUNS, raising=False)
    with pytest.raises(migrations.UnfinishedRuns, match=f"runs 2,3 are unfinished.*{migrations.IGNORE_RUNS}=2,3") as e:
        migrate(path)
    assert e.value.run_ids == [2, 3]
    assert old_shape(path) == OLD
    monkeypatch.setenv(migrations.IGNORE_RUNS, "2")   # naming only some of them is not enough
    with pytest.raises(migrations.UnfinishedRuns):
        migrate(path)
    monkeypatch.setenv(migrations.IGNORE_RUNS, "2,3")   # crashed runs, named on purpose
    migrate(path)
    assert old_shape(path)[:2] == (False, True)


def test_old_states_cannot_be_written_any_more(tmp_path):
    _, path, _ = legacy(tmp_path)
    con = migrate(path)
    with pytest.raises(sqlite3.IntegrityError, match="sample.status is ok or error"):
        con.execute("UPDATE sample SET status = 'superseded' WHERE id = 5")   # what code from before wrote
    row = dict(con.execute("SELECT * FROM sample WHERE id = 5").fetchone())
    row.update(id=None, status="invalid", superseded_by=None)
    with pytest.raises(sqlite3.IntegrityError, match="sample.status is ok or error"):
        con.execute(f"INSERT INTO sample({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))


def test_migration_refuses_what_it_does_not_know(tmp_path):
    _, path, con = legacy(tmp_path)
    con.execute("UPDATE sample SET error = 'request lacked something else' WHERE id = 9")
    con.commit()
    con.close()
    with pytest.raises(RuntimeError, match="no invalid_code"):
        migrate(path)
    # nothing changed: the old states are still there
    con = sqlite3.connect(path)
    assert con.execute("SELECT COUNT(*) FROM sample WHERE status IN ('superseded', 'invalid')").fetchone()[0] == 3


def test_error_kinds_come_from_a_table_that_can_grow(tmp_path, monkeypatch):
    _, path, _ = legacy(tmp_path)
    con = migrate(path)
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("UPDATE sample SET error_kind = 'gpu_lost' WHERE id = 8")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("UPDATE sample SET invalid_code = 'no_such_reason' WHERE id = 2")
    con.close()
    monkeypatch.setitem(db.ERROR_KINDS, "gpu_lost", "the GPU fell off the bus")   # a kind added later
    with pytest.raises(db.SchemaMismatch):   # a command that writes refuses a database without it
        db.connect(path)
    con = migrate(path)   # `evalkit migrate` stores it
    con.execute("UPDATE sample SET error_kind = 'gpu_lost' WHERE id = 8")
    assert con.execute("SELECT meaning FROM error_kind WHERE kind = 'gpu_lost'").fetchone()[0]
