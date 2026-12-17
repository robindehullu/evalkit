"""Runs and the queue write to the same database at the same time: an answer must never be lost to "database is
locked" because the queue (or the dashboard) wrote between the run's read and its write."""
import sqlite3
import threading
import time

import pytest

from evalkit import migrations, structured, sync
from test_ledger_fixture import build

BUSY = (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


@pytest.fixture
def history(tmp_path):
    root, path = build(tmp_path)
    con = migrations.migrated(path)
    sync.run(con, root, log=lambda *a: None)
    yield root, path, con
    con.close()


def queue_write(path, timeout):
    """What the worker or the dashboard does on a click: one short write transaction of its own."""
    c = sqlite3.connect(path, timeout=timeout, isolation_level=None)
    try:
        c.execute("UPDATE queue_control SET on_hold = 1 - on_hold")   # a real change: a no-op writes nothing
        return True
    except sqlite3.OperationalError as e:
        if e.sqlite_errorcode not in BUSY:
            raise
        return False
    finally:
        c.close()


def test_a_queue_write_between_the_read_and_the_write_does_not_lose_the_answer(history, monkeypatch):
    """insert_replacing reads (the out-of-date answer it replaces) and then writes. Under WAL a transaction that read
    first cannot upgrade to a write once another connection has committed: SQLite answers BUSY at once, whatever the
    busy timeout. So the answer takes the write lock before it reads, and a queue write in between waits for it."""
    _, path, con = history
    old = con.execute("SELECT * FROM sample WHERE id = 15").fetchone()   # alpha v3, an answer in the old format
    row = {k: old[k] for k in ("run_id", "task_version_id", "config_version_id", "params_hash", "params", "rep",
                               "request", "started_at")}
    real, wrote = structured.stale_sample, []

    def read_then_the_queue_writes(*a):
        out = real(*a)
        wrote.append(queue_write(path, timeout=0.2))
        return out

    monkeypatch.setattr(structured, "stale_sample", read_then_the_queue_writes)
    new = structured.insert_replacing(con, {**row, "status": "ok", "content": "ANSWER: 2"})
    assert wrote == [False]   # the queue's write waited: the answer held the write lock
    assert con.execute("SELECT superseded_by FROM sample WHERE id = 15").fetchone()[0] == new
    assert queue_write(path, timeout=5)   # and gets it once the answer is in


def test_answers_are_stored_while_the_queue_writes_all_the_time(history):
    """The same, the way it happens: a writer in another thread every millisecond while answers go in."""
    _, path, con = history
    old = con.execute("SELECT * FROM sample WHERE id = 15").fetchone()
    row = {k: old[k] for k in ("run_id", "task_version_id", "config_version_id", "params_hash", "params", "rep",
                               "request", "started_at")}
    stop, writes = threading.Event(), []

    def writer():
        while not stop.is_set():
            writes.append(queue_write(path, timeout=5))
            stop.wait(0.001)

    t = threading.Thread(target=writer)
    t.start()
    try:
        i = 0
        while len(writes) < 300 and i < 20000:
            structured.insert_replacing(con, {**row, "status": "ok", "content": "ANSWER: 2", "rep": 100 + i})
            i += 1
            time.sleep(0.002)   # a run stores one answer per model reply, never back to back
    finally:
        stop.set()
        t.join()
    assert all(writes) and len(writes) >= 300


def test_a_run_holds_no_write_lock_while_the_model_answers(history):
    """Each model reply takes seconds to minutes: the queue, the dashboard and the lease's renewal write meanwhile."""
    from evalkit import runner
    from test_ledger_errors import stub
    from test_ledger_rules import point_alpha_at, reply
    root, path, con = history
    free = []

    def answer(n):
        free.append(queue_write(path, timeout=0.2))
        return reply("ANSWER: 4")
    httpd = stub(answer)
    point_alpha_at(root, httpd.server_port)
    sync.run(con, root, log=lambda *a: None)
    try:
        runner.run(con, root, "core", "alpha", auto_grade=True)
    finally:
        httpd.shutdown()
    assert len(free) == 10 and all(free)
