"""The schema-5 migration: answer states move out of sample.status and the text in sample.error into their own
columns. Runs on the fixture history (tests/test_ledger_fixture.py), which holds the live shapes of 2026-12-15."""
import sqlite3

import pytest

from evalkit import db
from test_ledger_fixture import build


def legacy(tmp_path):
    root, path = build(tmp_path)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    return root, path, con


def test_migration_moves_states_into_columns(tmp_path):
    _, path, _ = legacy(tmp_path)
    con = db.connect(path)   # migrates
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
    con.close()
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    # what db.connect does before the data migration: new tables and columns
    con.execute("ALTER TABLE sample RENAME COLUMN error TO error_detail")
    con.executescript("CREATE TABLE invalid_reason (code TEXT PRIMARY KEY, meaning TEXT NOT NULL);")
    for name, typ in db.NEW_COLUMNS["sample"]:
        if name in ("error_kind", "superseded_by", "invalid_code", "invalid_note"):
            con.execute(f"ALTER TABLE sample ADD COLUMN {name} {typ}")
    assert db.migrate_answer_state(con) == {"superseded": 2, "invalid": 1, "error": 3}
    assert db.migrate_answer_state(con) == {}   # checked by state: nothing left in the old shape
    index = con.execute("SELECT sql FROM sqlite_master WHERE name = 'ux_sample_ok'").fetchone()[0]
    assert "superseded_by IS NULL" in index and "invalid_code IS NULL" in index


def test_migration_refuses_what_it_does_not_know(tmp_path):
    _, path, con = legacy(tmp_path)
    con.execute("UPDATE sample SET error = 'request lacked something else' WHERE id = 9")
    con.commit()
    con.close()
    with pytest.raises(RuntimeError, match="no invalid_code"):
        db.connect(path)
    # nothing changed: the old states are still there
    con = sqlite3.connect(path)
    assert con.execute("SELECT COUNT(*) FROM sample WHERE status IN ('superseded', 'invalid')").fetchone()[0] == 3


def test_error_kind_is_checked(tmp_path):
    _, path, _ = legacy(tmp_path)
    con = db.connect(path)
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("UPDATE sample SET error_kind = 'gremlins' WHERE id = 8")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("UPDATE sample SET invalid_code = 'no_such_reason' WHERE id = 2")
