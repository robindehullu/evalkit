"""The queue worker with real `evalkit run` processes: pausing, stopping and resuming a run, a run killed outright, one
model server per group of items (the kept server, table model_server), and the hold between the suites of a collection.

Everything runs in a throwaway evalkit root (its own new database, queue and logs; tasks are linked from the repo)
and against stub servers from tests/fake_server.py on free ports, so no GPU and no live database. Each test takes
several seconds to a minute; leave them out with `-m "not slow"`."""
import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from conftest import free_port, listening, serve, write_yaml
from evalkit import db, runner
import fake_server

pytestmark = pytest.mark.slow

REPO = Path(__file__).resolve().parent.parent
WRAPPER = f"""#!{sys.executable}
import os, signal, sys
sys.path.insert(0, {str(REPO)!r})
if os.environ.get("LOSE_CTRL_C"):   # the queue's Ctrl-C never arrives (CPython can drop it while a finalizer runs)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
from evalkit.cli import main
sys.exit(main())
"""
SUITE, STUB = "pipeline-check", "stub-openai"


@pytest.fixture
def run_root(queue_worker, monkeypatch, tmp_path):
    """queue_root made runnable: real tasks and the pipeline-check suites, `evalkit` run from this checkout on the
    throwaway root, and no way to reach the machine's llama-swap."""
    rq, d = queue_worker.rq, tmp_path
    for n in ("tasks", "harnesses", "judging", "models.yaml", "pyproject.toml"):
        if (REPO / n).exists():
            (d / n).symlink_to(REPO / n)
    base = yaml.safe_load((REPO / "suites" / f"{SUITE}.yaml").read_text())
    base.pop("aka", None)
    write_yaml(d / "suites" / f"{SUITE}.yaml", base)
    write_yaml(d / "suites" / f"{SUITE}-seed43.yaml", {**base, "params": {**base["params"], "seed": 43}})
    write_yaml(d / "suites" / "pipeline-pair.yaml", {"description": "a collection of two suites",
                                                     "collection": [SUITE, f"{SUITE}-seed43"]})
    wrapper = d / "data" / "cli-under-test"   # `evalkit` from this checkout
    wrapper.write_text(WRAPPER)
    wrapper.chmod(0o755)
    monkeypatch.setattr(rq, "EVALKIT", wrapper)
    monkeypatch.setenv("EVALKIT_ROOT", str(d))                       # the worker's `evalkit run` children inherit these
    monkeypatch.setenv("EVALKIT_LLAMA_SWAP", "http://127.0.0.1:9")   # never touch the real llama-swap
    yield queue_worker
    runner.stop_kept(d / "data")
    for f in (d / "configs").glob("stub-*.yaml"):      # servers of a test that failed half-way
        port = (yaml.safe_load(f.read_text())["endpoint"].get("port"))
        if port:
            subprocess.run(["pkill", "-f", f"fake_server.py --host 127.0.0.1 --port {port}"])


def managed_config(root, name, port, temperature=0.1):
    """A config whose model server evalkit starts itself: the stub server on `port`."""
    write_yaml(root / "configs" / f"{name}.yaml", {
        "description": "test", "endpoint": {"type": "command", "command": [sys.executable, str(REPO / "tests" / "fake_server.py")],
                                            "port": port, "load_timeout": 60},
        "sampling": {"temperature": temperature}})


def stub_openai_config(root, server):
    write_yaml(root / "configs" / f"{STUB}.yaml", {
        "description": "test", "info": {"model": "stub", "engine": "stub"},
        "endpoint": {"type": "openai", "url": f"http://127.0.0.1:{server.server_port}/v1", "model": "fake"}})


def answers(root, table_filter="status='ok'"):
    db = Path(root) / "data" / "evalkit.sqlite"
    if not db.exists():
        return set()
    con = sqlite3.connect(db)
    try:
        return {r[0] for r in con.execute(f"SELECT id FROM sample WHERE {table_filter}")}
    except sqlite3.OperationalError:     # the run has not made its tables yet
        return set()
    finally:
        con.close()


def query(root, sql, args=()):
    con = sqlite3.connect(Path(root) / "data" / "evalkit.sqlite")
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def kept_row(root):
    return query(root, "SELECT pid, config FROM model_server WHERE holder_pid IS NULL")


def fact_runs(root):
    con = db.connect(Path(root) / "data" / "evalkit.sqlite", readonly=True)
    try:
        return [dict(r) for r in con.execute("SELECT run_id, status, live, notes FROM fact_run ORDER BY run_id")]
    finally:
        con.close()


def serve_stub(root, delay):
    return serve(fake_server.make_server(0, root, delay=delay))


# ---------- pause and resume a running item ----------

def test_a_paused_run_keeps_its_answers_and_a_resumed_one_continues_from_them(run_root, tmp_path):
    w, rq = run_root, run_root.rq
    srv = serve_stub(tmp_path, delay=0.3)
    try:
        stub_openai_config(tmp_path, srv)
        a = rq.add(SUITE, STUB, reps=6)                 # 18 answers
        b = rq.add(SUITE, STUB, reps=2)
        rq.pause(b["id"])
        assert w.item(b["id"])["state"] == "paused"
        w.start()
        w.wait(a["id"], "running")
        w.wait_until("the first answers", lambda: answers(tmp_path), limit=120)
        rq.pause(a["id"])
        x = w.wait(a["id"], "paused", "done", "failed", "cancelled", limit=60)
        kept = answers(tmp_path)
        assert x["state"] == "paused" and 0 < len(kept) < 18
        time.sleep(1)                                   # 20 polls of the test worker
        assert w.item(a["id"])["state"] == "paused" and w.item(b["id"])["state"] == "paused"    # the worker skips both

        rq.resume(a["id"])
        x = w.wait(a["id"], "done", "failed", "cancelled", limit=180)
        assert x["state"] == "done" and x["starts"] == 2
        final = answers(tmp_path)
        assert len(final) == 18 and kept <= final       # the answers of the first part were reused, none redone
        log = w.log(a["id"])
        assert log.count("=== ") == 2 and "(resumed)" in log

        assert w.item(b["id"])["state"] == "paused"     # a paused item is not resumed by itself
        rq.cancel(b["id"])
        assert w.item(b["id"])["state"] == "cancelled"
        with pytest.raises(ValueError):
            rq.resume(b["id"])                           # and a cancelled one cannot be resumed
    finally:
        srv.shutdown()


def test_stop_pauses_the_running_item_and_holds_the_queue_and_resume_continues_it(run_root, tmp_path):
    w, rq = run_root, run_root.rq
    srv = serve_stub(tmp_path, delay=0.3)
    try:
        stub_openai_config(tmp_path, srv)
        a = rq.add(SUITE, STUB, reps=6, notes="first")["id"]
        b = rq.add(SUITE, STUB)["id"]
        w.start()
        w.wait(a, "running")
        w.wait_until("the first answers", lambda: answers(tmp_path), limit=120)
        assert rq.stop() == a
        x = w.wait(a, "paused", "done", "failed", "cancelled", limit=60)
        kept = answers(tmp_path)
        assert x["state"] == "paused" and 0 < len(kept) < 18
        assert fact_runs(tmp_path)[-1]["status"] == "interrupted" and fact_runs(tmp_path)[-1]["notes"] == "first"
        time.sleep(3)
        assert w.item(b)["state"] == "waiting"            # on hold: the next item does not start either
        rq.release()
        rq.resume(a)
        x = w.wait(a, "done", "failed", "cancelled", limit=180)
        assert x["state"] == "done" and x["starts"] == 2
        assert len(answers(tmp_path)) == 18 and kept <= answers(tmp_path)   # its answers were reused
        w.wait(b, "done", "failed", "cancelled", limit=180)
    finally:
        srv.shutdown()


# ---------- a run killed outright ----------

def test_a_killed_run_is_interrupted_its_server_stopped_and_the_next_item_starts(run_root, tmp_path, monkeypatch):
    """kill -9 (or the OOM killer) on an item's run: the item can be resumed, the run's row is not live, and the next
    item's run stops the server the killed one left behind instead of failing on its port."""
    w, rq = run_root, run_root.rq
    monkeypatch.setenv("FAKE_SERVER_DELAY", "0.3")
    port = free_port()
    managed_config(tmp_path, "stub-a", port)
    a = rq.add(SUITE, "stub-a", reps=6)["id"]
    b = rq.add(SUITE, "stub-a", reps=2)["id"]          # the same server command, on the same port
    w.start()
    w.wait_until("the first answers", lambda: answers(tmp_path), limit=120)
    pid = w.item(a)["pid"]
    h = rq.holder("gpu")
    assert (h["holder_pid"], h["purpose"], h["queue_item_id"]) == (pid, "run", a)   # the run took the lease over
    run = fact_runs(tmp_path)[-1]
    assert h["run_id"] == run["run_id"] and run["live"] == 1
    [(server, holder)] = query(tmp_path, "SELECT pid, holder_pid FROM model_server")
    assert holder == pid                               # the run's server, held by the run
    os.kill(pid, signal.SIGKILL)
    x = w.wait(a, "interrupted", "failed", "done", limit=60)
    assert x["state"] == "interrupted" and x["rc"] == -signal.SIGKILL
    killed = next(r for r in fact_runs(tmp_path) if r["run_id"] == run["run_id"])
    assert killed["status"] == "running" and killed["live"] == 0   # its row stays as it was left; not live
    x = w.wait(b, "done", "failed", limit=180)
    assert x["state"] == "done"
    with pytest.raises(OSError):
        os.killpg(server, 0)                           # the killed run's server was stopped
    rq.resume(a)
    assert w.wait(a, "done", "failed", limit=180)["state"] == "done"


# ---------- one model server per group ----------

def test_items_that_need_the_same_model_server_load_it_once(run_root, tmp_path):
    w, rq = run_root, run_root.rq
    pa, po = free_port(), free_port()
    managed_config(tmp_path, "stub-a", pa, 0.1)
    managed_config(tmp_path, "stub-b", pa, 0.7)         # same server command as stub-a, other sampling
    managed_config(tmp_path, "stub-other", po, 0.1)
    assert rq.server_key("stub-a") == rq.server_key("stub-b") != rq.server_key("stub-other")

    i1 = rq.add("pipeline-pair", "stub-a")["id"]           # a collection: two suites, one server
    i3 = rq.add(SUITE, "stub-other")["id"]                  # another server
    i2 = rq.add(SUITE, "stub-b", reps=2)["id"]              # same server as the first: joins its group
    assert [x["id"] for x in rq.read()["items"]] == [i1, i2, i3]

    w.start()
    for i in (i1, i2, i3):
        w.wait(i, "done", "failed", "cancelled", limit=240)
    assert [w.item(i)["state"] for i in (i1, i2, i3)] == ["done"] * 3

    logs = list((tmp_path / "data" / "logs").glob("server-*.log"))
    started = lambda cfg: [p for p in logs if p.name.startswith(f"server-{cfg}-")]
    assert len(started("stub-a")) == 1 and not started("stub-b") and len(started("stub-other")) == 1, \
        f"one start per group, not per suite or item: {sorted(p.name for p in logs)}"

    con = sqlite3.connect(tmp_path / "data" / "evalkit.sqlite")
    loads = [r[0] for r in con.execute("SELECT load_s FROM run ORDER BY id")]
    con.close()
    assert len(loads) == 4 and loads.count(0.0) == 2     # the collection's second suite and stub-b reused the server
    assert [r[0] for r in query(tmp_path, "SELECT queue_item_id FROM run ORDER BY id")] == [i1, i1, i2, i3]

    w.wait_until("the worker to free the GPU", lambda: not listening(po) and not listening(pa)
                 and not kept_row(tmp_path), limit=30)


def test_a_paused_run_stops_its_server_instead_of_keeping_it(run_root, tmp_path, monkeypatch):
    w, rq = run_root, run_root.rq
    monkeypatch.setenv("FAKE_SERVER_DELAY", "0.3")      # the stub server inherits it: 30 answers take ~10 s
    port = free_port()
    managed_config(tmp_path, "stub-a", port)
    a = rq.add(SUITE, "stub-a", reps=10)["id"]
    w.start()
    w.wait(a, "running")
    w.wait_until("the first answers", lambda: answers(tmp_path), limit=120)
    assert listening(port)
    rq.pause(a)
    w.wait(a, "paused", "done", "failed", "cancelled", limit=60)
    w.wait_until("the server to stop", lambda: not listening(port), limit=30)
    assert w.item(a)["state"] == "paused" and not kept_row(tmp_path)


def test_a_paused_run_whose_ctrl_c_is_lost_still_stops_at_its_next_answer(run_root, tmp_path, monkeypatch):
    """The pause's one SIGINT can be lost: CPython drops the KeyboardInterrupt when its handler runs inside a
    finalizer (seen as "Exception ignored in: <function Popen.__del__>" right after a python_tests grade). The run
    then reads the pause from its queue item at its next answer."""
    w, rq = run_root, run_root.rq
    monkeypatch.setenv("FAKE_SERVER_DELAY", "0.3")
    monkeypatch.setenv("LOSE_CTRL_C", "1")
    port = free_port()
    managed_config(tmp_path, "stub-a", port)
    a = rq.add(SUITE, "stub-a", reps=10)["id"]
    w.start()
    w.wait(a, "running")
    w.wait_until("the first answers", lambda: answers(tmp_path), limit=120)
    rq.pause(a)
    x = w.wait(a, "paused", "done", "failed", "cancelled", limit=60)
    assert x["state"] == "paused" and len(answers(tmp_path)) < 30
    w.wait_until("the server to stop", lambda: not listening(port), limit=30)
    assert fact_runs(tmp_path)[-1]["status"] == "interrupted" and not kept_row(tmp_path)


# ---------- hold between the suites of a collection ----------

def test_the_hold_stops_a_collection_between_its_suites_and_it_continues_when_released(run_root, tmp_path, monkeypatch):
    w, rq = run_root, run_root.rq
    monkeypatch.setenv("FAKE_SERVER_DELAY", "0.3")
    port = free_port()
    managed_config(tmp_path, "stub-a", port)
    i = rq.add("pipeline-pair", "stub-a", reps=4)["id"]      # 12 answers per suite, ~4 s
    w.start()
    w.wait(i, "running")
    w.wait_until("the first answers", lambda: answers(tmp_path), limit=120)
    rq.set_paused(True)
    x = w.wait(i, "waiting", "done", "failed", "cancelled", limit=120)
    assert x["state"] == "waiting" and "held_at" in x          # back in line at its place, not failed
    assert len(answers(tmp_path)) == 12                        # the suite in progress finished, the next did not start
    time.sleep(1)                                              # 20 polls of the test worker
    assert w.item(i)["state"] == "waiting" and not listening(port) and not kept_row(tmp_path)

    first = answers(tmp_path)
    rq.set_paused(False)
    x = w.wait(i, "done", "failed", "cancelled", limit=180)
    assert x["state"] == "done" and x["starts"] == 2
    final = answers(tmp_path)
    assert len(final) == 24 and first <= final                  # the first suite was reused, the second made
