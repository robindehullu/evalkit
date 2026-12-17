"""The model servers evalkit starts (table model_server, evalkit/runner.py): each has a row while it runs, with the
process that uses it; a server whose user is gone is stopped by whoever takes the GPU next; a kept server waits for
the next run with the same command. Stub servers from tests/fake_server.py on free ports: no GPU."""
import os
import sqlite3
import subprocess
import sys
import time

import pytest

from conftest import STUB_COMMAND, free_port, listening, queue_db
from evalkit import runner


def spec(port, name="t"):
    return {"name": name, "endpoint": {"type": "command", "command": STUB_COMMAND, "port": port, "load_timeout": 30},
            "argv": [*STUB_COMMAND, "--host", "127.0.0.1", "--port", str(port)]}


def rows(rq):
    con = queue_db(rq)
    try:
        return [dict(r) for r in con.execute("SELECT * FROM model_server ORDER BY pid")]
    finally:
        con.close()


def gone(pid, limit=10):
    t = time.time()
    while time.time() - t < limit:
        try:
            os.killpg(pid, 0)
        except OSError:
            return True
        time.sleep(0.1)
    return False


def dead_pid():
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


def test_every_server_evalkit_starts_has_a_row_while_it_runs(queue_root):
    rq, data = queue_root, queue_root.ROOT / "data"
    port = free_port()
    with runner.Server(spec(port), data / "logs") as srv:
        r = rows(rq)
        assert [(x["pid"], x["holder_pid"], x["kept_at"]) for x in r] == [(srv.pid, os.getpid(), None)]
    assert rows(rq) == [] and gone(srv.pid)            # stopped at the end: no row left

    with runner.Server(spec(port), data / "logs", keep=True) as srv:
        pass
    r = rows(rq)
    assert [(x["pid"], x["holder_pid"]) for x in r] == [(srv.pid, None)] and r[0]["kept_at"]   # kept: nobody holds it
    with runner.Server(spec(port), data / "logs") as again:   # the same command takes it over
        assert again.pid == srv.pid and again.adopted
        assert [(x["pid"], x["holder_pid"]) for x in rows(rq)] == [(srv.pid, os.getpid())]
    assert rows(rq) == [] and gone(srv.pid)


def test_whoever_takes_the_gpu_stops_a_server_whose_holder_is_gone(queue_root):
    """A run killed outright (SIGKILL, the OOM killer) leaves its server running: the next holder of the GPU stops it."""
    rq = queue_root
    orphan_port, kept_port = free_port(), free_port()
    orphan = subprocess.Popen(spec(orphan_port)["argv"], start_new_session=True,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    kept = subprocess.Popen(spec(kept_port)["argv"], start_new_session=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        con = queue_db(rq)
        con.execute("INSERT INTO model_server (pid, argv, config, log, started_at, holder_pid, kept_at)"
                    " VALUES (?, '[]', 'killed', '', ?, ?, NULL)", (orphan.pid, time.time(), dead_pid()))
        con.execute("INSERT INTO model_server (pid, argv, config, log, started_at, holder_pid, kept_at)"
                    " VALUES (?, '[]', 'kept', '', ?, NULL, ?)", (kept.pid, time.time(), time.time()))
        con.close()
        with rq.gpu_lease(rq.db_file(), "run"):
            assert orphan.wait(timeout=10) is not None   # stopped
            assert kept.poll() is None                   # the kept one waits for the next run with its command
            assert [x["config"] for x in rows(rq)] == ["kept"]
    finally:
        for p in (orphan, kept):
            if p.poll() is None:
                os.killpg(p.pid, 9)
                p.wait()
