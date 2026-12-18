"""The model servers evalkit starts (table model_server, evalkit/runner.py): each has a row while it runs, with the
process that uses it; a server whose user is gone is stopped by whoever takes the GPU next; a kept server waits for
the next run with the same command. Stub servers from tests/fake_server.py on free ports: no GPU."""
import os
import sqlite3
import subprocess
import sys
import threading
import time

import pytest

from conftest import STUB_COMMAND, free_port, listening, queue_db
from evalkit import runner


def spec(port, name="t", env=None):
    return {"name": name, "engine": "command", "command": STUB_COMMAND,
            "launch": {"argv": [*STUB_COMMAND, "--host", "127.0.0.1", "--port", str(port)], "env": env or {},
                       "host": "127.0.0.1", "port": port, "load_timeout": 30}}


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
    orphan = subprocess.Popen(spec(orphan_port)["launch"]["argv"], start_new_session=True,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    threading.Thread(target=orphan.wait, daemon=True).start()   # the test is its parent: reap it once stopped
    kept = subprocess.Popen(spec(kept_port)["launch"]["argv"], start_new_session=True,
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


def test_ctrl_c_between_a_write_and_its_commit_does_not_hang_the_run_on_its_own_lock(tmp_path, monkeypatch):
    """A pause (Ctrl-C) can land while the run's connection has a write open: a grade inserted, not yet committed.
    The run then leaves its server block, and Server's exit writes model_server through a connection of its own. That
    write must not wait for the run's own open transaction until the busy timeout: the open write is rolled back."""
    import yaml
    from evalkit import graders, migrations, sync
    from test_ledger_fixture import build
    monkeypatch.setenv("EVALKIT_LLAMA_SWAP", "http://127.0.0.1:9")
    root, path = build(tmp_path)
    port = free_port()
    cfg = root / "configs" / "alpha.yaml"
    c = yaml.safe_load(cfg.read_text())
    del c["url"], c["served_model"]
    c.update(engine="command", command=STUB_COMMAND, port=port, load_timeout=30)
    cfg.write_text(yaml.safe_dump(c))
    con = migrations.migrated(path)
    sync.run(con, root, log=lambda *a: None)

    def interrupted_while_grading(con, sid):
        con.execute("INSERT INTO grade (sample_id, grader, grader_version, score, passed, created_at)"
                    " VALUES (?, 'exact', 'half-stored', 1, 1, 0)", (sid,))   # a write, not committed yet
        raise KeyboardInterrupt

    monkeypatch.setattr(graders, "grade_sample", interrupted_while_grading)
    servers_db = runner._servers_db

    def impatient(datadir):   # fail in 2 s instead of waiting out the 60 s busy timeout
        c = servers_db(datadir)
        if c is not None:
            c.execute("PRAGMA busy_timeout = 2000")
        return c

    monkeypatch.setattr(runner, "_servers_db", impatient)
    t = time.time()
    try:
        with pytest.raises(KeyboardInterrupt):
            runner.run(con, root, "extra", "alpha")
        assert time.time() - t < 30
        r = con.execute("SELECT status FROM run ORDER BY id DESC LIMIT 1").fetchone()
        assert r["status"] == "interrupted"
        assert con.execute("SELECT COUNT(*) FROM model_server").fetchone()[0] == 0 and not listening(port)
        assert con.execute("SELECT COUNT(*) FROM grade WHERE grader_version = 'half-stored'").fetchone()[0] == 0
    finally:
        con.close()
