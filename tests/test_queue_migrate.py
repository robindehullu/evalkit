"""Schema 9: the queue, the GPU lease and the kept server move into the database. Step 9 copies data/run-queue.json's
items (ids, order, hold and next id kept), leaves the file where it is, and refuses while the old queue is busy."""
import json
import os
import time

import pytest

from evalkit import db, migrations, runqueue

NOW = 1_765_000_000.0


def at_version_8(path, monkeypatch):
    """A database migrated by the code before step 9."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = db.open_raw(path)
    with monkeypatch.context() as m:
        for v in [v for v in migrations.STEPS if v >= 9]:
            m.delitem(migrations.STEPS, v)
        m.setattr(migrations, "LATEST", max(migrations.STEPS))
        migrations.migrate(con, log=lambda *a: None)
    assert db.schema_version(con) == 8
    return con


def sample_queue():
    """A run-queue.json as the old worker left it: every state, both kinds, flags, a hold and a gap in the ids."""
    items = [
        {"id": 3, "suite": "s1", "config": "a", "reps": 2, "notes": "first", "state": "done", "added": NOW,
         "estimate": {"to_run": 5, "reused": 0}, "started": NOW + 1, "pid": None, "starts": 1, "ran_s": 30.5, "rc": 0,
         "finished": NOW + 31, "log": "data/logs/queue-item-3.log"},
        {"id": 4, "suite": "s1", "config": "o", "reps": None, "notes": None, "state": "failed", "added": NOW, "rc": 1,
         "estimate": None, "starts": 1, "ran_s": 2.0, "finished": NOW + 40, "log": "data/logs/queue-item-4.log"},
        {"id": 5, "kind": "explore", "study": "grid", "suite": "explore", "config": "grid", "reps": None,
         "notes": "try", "state": "cancelled", "added": NOW, "estimate": {"eta_s": 960}, "cancel": True, "rc": -2,
         "finished": NOW + 50},
        {"id": 6, "suite": "s2", "config": "a", "reps": None, "notes": None, "state": "interrupted", "added": NOW,
         "estimate": None, "finished": NOW + 60},
        {"id": 7, "suite": "s2", "config": "b", "reps": None, "notes": None, "state": "running", "added": NOW,
         "estimate": None, "started": NOW + 70, "pid": 2**22 + 1, "starts": 1, "pause": True},  # crashed: no process
        {"id": 8, "suite": "s1", "config": "x", "reps": None, "notes": None, "state": "paused", "added": NOW,
         "estimate": None, "paused_at": NOW + 80, "resumed": NOW + 75},
        {"id": 9, "kind": "explore", "study": "grid", "suite": "explore", "config": "grid", "reps": None,
         "notes": None, "state": "waiting", "added": NOW, "estimate": {"eta_s": 960}, "front": True,
         "held_at": NOW + 90, "starts": 1, "ran_s": 10.0},
        {"id": 10, "suite": "s1", "config": "a", "reps": 3, "notes": None, "state": "waiting", "added": NOW,
         "estimate": None},
    ]
    return {"items": items, "next_id": 12, "paused": True,
            "worker": {"pid": 2**22 + 2, "seen": time.time() - 3600, "status": "idle"}}


def write_queue(data_dir, q):
    (data_dir / "run-queue.json").write_text(json.dumps(q, indent=1))


@pytest.fixture
def old(tmp_path, monkeypatch):
    """A database at schema 8 with the sample queue file next to it; runqueue reads the same root."""
    path = tmp_path / "data" / "evalkit.sqlite"
    con = at_version_8(path, monkeypatch)
    write_queue(path.parent, sample_queue())
    monkeypatch.setattr(runqueue, "ROOT", tmp_path)
    return con, path


def test_step_9_copies_every_item_with_its_id_place_and_state(old):
    con, path = old
    before = (path.parent / "run-queue.json").read_text()
    done = migrations.migrate(con, log=lambda *a: None)
    assert done == [(9, {"tables added": 4, "columns added": 2, "queue items copied": 8}),
                    (10, {"tables added": 1, "columns added": 1}), (11, {"tables added": 1, "columns added": 1})]
    assert (path.parent / "run-queue.json").read_text() == before        # left in place, not changed
    q = runqueue.read(path)
    assert [x["id"] for x in q["items"]] == [3, 4, 5, 6, 7, 8, 9, 10]
    assert {x["id"]: x["state"] for x in q["items"]} == {3: "done", 4: "failed", 5: "cancelled", 6: "interrupted",
                                                          7: "paused", 8: "paused", 9: "waiting", 10: "waiting"}
    assert q["paused"] is True and q["next_id"] == 12 and q["worker"] == {}
    by = {x["id"]: x for x in q["items"]}
    assert by[3] == {"id": 3, "state": "done", "suite": "s1", "config": "a", "reps": 2, "notes": "first",
                     "added": NOW, "estimate": {"to_run": 5, "reused": 0}, "started": NOW + 1, "finished": NOW + 31,
                     "starts": 1, "ran_s": 30.5, "rc": 0, "log": "data/logs/queue-item-3.log"}
    assert by[5]["kind"] == "explore" and by[5]["study"] == "grid" and by[5]["cancel"] is True
    assert by[7]["paused_at"] == NOW + 70 and "pause" not in by[7]     # what the old worker made of a crashed item
    assert by[9]["front"] is True and by[9]["held_at"] == NOW + 90
    raw = {r["id"]: r for r in con.execute("SELECT * FROM queue_item")}
    assert (raw[5]["kind"], raw[5]["suite"], raw[5]["config"], raw[5]["study"]) == ("study", None, None, "grid")
    assert raw[10]["kind"] == "suite_run"


def test_new_ids_follow_the_old_next_id(old):
    con, path = old
    write_queue(path.parent, {**sample_queue(), "items": sample_queue()["items"][:2]})   # 5..11 cleared before
    migrations.migrate(con, log=lambda *a: None)
    con.close()
    con = runqueue.connect(path)
    cur = con.execute("INSERT INTO queue_item (kind, suite, config, state, position, added_at)"
                      " VALUES ('suite_run', 's', 'c', 'waiting', 9, 0)")
    assert cur.lastrowid == 12        # so data/logs/queue-item-<id>.log names stay unique
    con.close()


def test_step_9_is_idempotent(old):
    con, path = old
    migrations.migrate(con, log=lambda *a: None)
    tables = {r[0]: r[1] for r in con.execute("SELECT name, sql FROM sqlite_master")}
    rows = con.execute("SELECT * FROM queue_item ORDER BY id").fetchall()
    assert migrations.migrate(con, log=lambda *a: None) == []          # a second migrate does nothing
    assert migrations._queue_lease(con) == {}                          # nor does the step itself, run again
    assert {r[0]: r[1] for r in con.execute("SELECT name, sql FROM sqlite_master")} == tables
    assert [tuple(r) for r in con.execute("SELECT * FROM queue_item ORDER BY id")] == [tuple(r) for r in rows]


def test_step_9_refuses_while_an_item_is_running(old, tmp_path):
    con, path = old
    q = sample_queue()
    q["items"][4]["pid"] = os.getpid()                                # its process is alive
    write_queue(path.parent, q)
    with pytest.raises(migrations.QueueBusy, match="queue item 7 .* is running"):
        migrations.migrate(con, log=lambda *a: None)
    assert db.schema_version(con) == 8
    assert not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'queue_item'").fetchone()


def test_step_9_refuses_while_the_old_worker_is_alive(old):
    con, path = old
    q = sample_queue()
    q["worker"] = {"pid": os.getpid(), "seen": time.time() - 2, "status": "idle"}
    write_queue(path.parent, q)
    with pytest.raises(migrations.QueueBusy, match="worker .* is alive"):
        migrations.migrate(con, log=lambda *a: None)
    assert db.schema_version(con) == 8


def test_step_9_without_a_queue_file_makes_an_empty_queue(tmp_path, monkeypatch):
    path = tmp_path / "data" / "evalkit.sqlite"
    con = at_version_8(path, monkeypatch)
    assert migrations.migrate(con, log=lambda *a: None) == [
        (9, {"tables added": 4, "columns added": 2}), (10, {"tables added": 1, "columns added": 1}),
        (11, {"tables added": 1, "columns added": 1})]
    q = runqueue.read(path)
    assert q == {"items": [], "paused": False, "worker": {}, "worker_needed": False, "next_id": 1}


def test_runs_and_study_runs_get_a_queue_item_column(old):
    con, _ = old
    migrations.migrate(con, log=lambda *a: None)
    for table in ("run", "explore_run"):
        assert "queue_item_id" in {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


def test_old_code_refuses_the_migrated_database(old, monkeypatch):
    """Code at schema 8 (a worker not restarted) refuses to write to it."""
    con, path = old
    migrations.migrate(con, log=lambda *a: None)
    con.close()
    monkeypatch.setattr(migrations, "LATEST", 8)
    with pytest.raises(db.SchemaMismatch):
        db.connect(path)
    with pytest.raises(db.SchemaMismatch):
        runqueue.connect(path)


def test_on_schema_8_a_running_run_still_stops_step_9_unless_it_is_named(old, monkeypatch):
    """Before the lease table exists, the rule is the run's status (migrations.refuse_while_running)."""
    con, _ = old
    con.execute("INSERT INTO environment VALUES (1, 'e', '{}', 0)")
    con.execute("INSERT INTO config(id, name, created_at) VALUES (1, 'c', 0)")
    con.execute("INSERT INTO config_version(id, config_id, version, hash, spec, created_at) VALUES (1, 1, 1, 'h', '{}', 0)")
    con.execute("INSERT INTO run(id, suite, suite_spec, config_version_id, environment_id, params_hash, started_at)"
                " VALUES (7, 's', '{}', 1, 1, 'p', 0)")   # status running
    con.commit()
    monkeypatch.delenv(migrations.IGNORE_RUNS, raising=False)
    with pytest.raises(migrations.UnfinishedRuns, match=f"runs 7 are unfinished.*{migrations.IGNORE_RUNS}=7"):
        migrations.migrate(con, log=lambda *a: None)
    assert db.schema_version(con) == 8
    monkeypatch.setenv(migrations.IGNORE_RUNS, "7")   # a crashed run, named on purpose
    assert [v for v, _ in migrations.migrate(con, log=lambda *a: None)] == [9, 10, 11]


def test_step_9_refuses_while_a_kept_server_runs(old):
    """data/kept-server.json is not copied: a server it names that still runs would be left without a row, so
    nothing would stop it. Stop it first (`evalkit queue stop`, or let the old worker go idle)."""
    import subprocess
    con, path = old
    srv = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        (path.parent / "kept-server.json").write_text(json.dumps({"pid": srv.pid, "argv": ["x"], "config": "a"}))
        with pytest.raises(migrations.QueueBusy, match=f"kept .*pid {srv.pid}"):
            migrations.migrate(con, log=lambda *a: None)
        assert db.schema_version(con) == 8
    finally:
        srv.kill()
        srv.wait()
    assert migrations.migrate(con, log=lambda *a: None)[0][0] == 9   # its process is gone: the file is stale


@pytest.mark.parametrize("text", ["{not json", "[]", json.dumps({"items": [{"id": "x"}]}),
                                  json.dumps({"items": [{"suite": "s1"}]})])
def test_a_queue_file_step_9_cannot_read_is_named_not_a_traceback(old, monkeypatch, capsys, text):
    from evalkit import cli
    con, path = old
    (path.parent / "run-queue.json").write_text(text)
    with pytest.raises(migrations.QueueFileUnreadable, match="run-queue.json"):
        migrations.migrate(con, log=lambda *a: None)
    assert db.schema_version(con) == 8
    monkeypatch.setenv("EVALKIT_ROOT", str(path.parent.parent))
    with pytest.raises(SystemExit) as e:
        cli.main(["migrate"])
    assert "run-queue.json" in str(e.value)
