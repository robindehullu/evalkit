"""The queue worker with real `evalkit run` processes: postponing, stopping and continuing a run, a run killed outright, one
model server per group of items (the kept server, table model_server), and a pause of the queue between the suites of a collection.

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
from evalkit import runner
from evalkit.cli import main
runner.READY_POLL_S = runner.STOP_POLL_S = 0.05   # the stub server is up in a tenth of a second
sys.exit(main())
"""
DELAY = 0.15   # s per answer: an item of 18 answers runs 2.7 s, time enough to stop it after its first
SUITE, STUB = "queue-check", "stub-openai"
QUEUE_SUITE = Path(__file__).resolve().parent / "suites" / "queue-check.yaml"


@pytest.fixture
def run_root(queue_worker, monkeypatch, tmp_path):
    """queue_root made runnable: real tasks and the queue-check suite under tests/, `evalkit` run from this checkout
    on the throwaway root, and no way to reach the machine's llama-swap."""
    rq, d = queue_worker.rq, tmp_path
    for n in ("tasks", "harnesses", "judging", "models.yaml", "pyproject.toml"):
        if (REPO / n).exists():
            (d / n).symlink_to(REPO / n)
    base = yaml.safe_load(QUEUE_SUITE.read_text())
    write_yaml(d / "suites" / f"{SUITE}.yaml", base)
    write_yaml(d / "suites" / f"{SUITE}-seed43.yaml", {**base, "params": {**base["params"], "seed": 43}})
    write_yaml(d / "suites" / "queue-pair.yaml", {"description": "a collection of two suites",
                                                  "collection": [SUITE, f"{SUITE}-seed43"]})
    wrapper = d / "data" / "cli-under-test"   # `evalkit` from this checkout
    wrapper.write_text(WRAPPER)
    wrapper.chmod(0o755)
    monkeypatch.setattr(rq, "EVALKIT", wrapper)
    monkeypatch.setenv("EVALKIT_ROOT", str(d))                       # the worker's `evalkit run` children inherit these
    yield queue_worker
    runner.stop_kept(d / "data")
    for f in (d / "configs").glob("stub-*.yaml"):      # servers of a test that failed half-way
        port = (yaml.safe_load(f.read_text()).get("port"))
        if port:
            subprocess.run(["pkill", "-f", f"fake_server.py --host 127.0.0.1 --port {port}"])


def managed_config(root, name, port, temperature=0.1):
    """A config whose model server evalkit starts itself: the stub server on `port`."""
    write_yaml(root / "configs" / f"{name}.yaml", {
        "description": "test", "engine": "command", "command": [sys.executable, str(REPO / "tests" / "fake_server.py")],
        "port": port, "load_timeout": 60,
        "sampling": {"temperature": temperature}})


def stub_openai_config(root, server):
    write_yaml(root / "configs" / f"{STUB}.yaml", {
        "description": "test", "info": {"model": "stub", "engine": "stub"},
        "engine": "external", "url": f"http://127.0.0.1:{server.server_port}/v1", "served_model": "fake"})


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


# ---------- postpone and requeue a running item ----------

def test_a_postponed_run_keeps_its_answers_and_a_requeued_one_continues_from_them(run_root, tmp_path):
    w, rq = run_root, run_root.rq
    srv = serve_stub(tmp_path, delay=DELAY)
    try:
        stub_openai_config(tmp_path, srv)
        a = rq.add(SUITE, STUB, reps=6)                 # 18 answers
        b = rq.add(SUITE, STUB, reps=2)
        rq.postpone(b["id"])
        assert w.item(b["id"])["state"] == "postponed"
        w.start()
        w.wait(a["id"], "running")
        w.wait_until("the first answers", lambda: answers(tmp_path), limit=120)
        rq.postpone(a["id"])
        x = w.wait(a["id"], "postponed", "done", "failed", "cancelled", limit=60)
        kept = answers(tmp_path)
        assert x["state"] == "postponed" and 0 < len(kept) < 18
        time.sleep(0.3)                                 # 15 polls of the test worker
        assert w.item(a["id"])["state"] == "postponed" and w.item(b["id"])["state"] == "postponed"    # the worker skips both

        rq.requeue(a["id"])
        x = w.wait(a["id"], "done", "failed", "cancelled", limit=180)
        assert x["state"] == "done" and x["starts"] == 2
        final = answers(tmp_path)
        assert len(final) == 18 and kept <= final       # the answers of the first part were reused, none redone
        log = w.log(a["id"])
        assert log.count("=== ") == 2 and "(resumed)" in log

        assert w.item(b["id"])["state"] == "postponed"     # a postponed item does not come back by itself
        rq.cancel(b["id"])
        assert w.item(b["id"])["state"] == "cancelled"
        with pytest.raises(ValueError):
            rq.requeue(b["id"])                           # and a cancelled one cannot be requeued
    finally:
        srv.shutdown()


def test_stop_puts_the_running_item_back_in_line_and_resuming_the_queue_continues_it(run_root, tmp_path):
    w, rq = run_root, run_root.rq
    srv = serve_stub(tmp_path, delay=DELAY)
    try:
        stub_openai_config(tmp_path, srv)
        a = rq.add(SUITE, STUB, reps=6, notes="first")["id"]
        b = rq.add(SUITE, STUB)["id"]
        w.start()
        w.wait(a, "running")
        w.wait_until("the first answers", lambda: answers(tmp_path), limit=120)
        assert rq.stop() == a
        x = w.wait(a, "waiting", "postponed", "done", "failed", "cancelled", limit=60)
        kept = answers(tmp_path)
        assert x["state"] == "waiting" and 0 < len(kept) < 18
        assert fact_runs(tmp_path)[-1]["status"] == "interrupted" and fact_runs(tmp_path)[-1]["notes"] == "first"
        time.sleep(0.3)
        assert w.item(a)["state"] == w.item(b)["state"] == "waiting"   # paused: neither starts
        rq.resume()                                       # one action continues it
        x = w.wait(a, "done", "failed", "cancelled", limit=180)
        assert x["state"] == "done" and x["starts"] == 2
        assert len(answers(tmp_path)) == 18 and kept <= answers(tmp_path)   # its answers were reused
        w.wait(b, "done", "failed", "cancelled", limit=180)
    finally:
        srv.shutdown()


# ---------- a run killed outright ----------

def test_a_killed_run_is_interrupted_its_server_stopped_and_the_next_item_starts(run_root, tmp_path, monkeypatch):
    """kill -9 (or the OOM killer) on an item's run: the item can be requeued, the run's row is not live, and the next
    item's run stops the server the killed one left behind instead of failing on its port."""
    w, rq = run_root, run_root.rq
    monkeypatch.setenv("FAKE_SERVER_DELAY", str(DELAY))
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
    rq.requeue(a)
    assert w.wait(a, "done", "failed", limit=180)["state"] == "done"


# ---------- one model server per group ----------

def test_items_that_need_the_same_model_server_load_it_once(run_root, tmp_path):
    w, rq = run_root, run_root.rq
    pa, po = free_port(), free_port()
    managed_config(tmp_path, "stub-a", pa, 0.1)
    managed_config(tmp_path, "stub-b", pa, 0.7)         # same server command as stub-a, other sampling
    managed_config(tmp_path, "stub-other", po, 0.1)
    assert rq.server_key("stub-a") == rq.server_key("stub-b") != rq.server_key("stub-other")

    i1 = rq.add("queue-pair", "stub-a")["id"]           # a collection: two suites, one server
    i3 = rq.add(SUITE, "stub-other")["id"]                  # another server
    i2 = rq.add(SUITE, "stub-b", reps=2)["id"]              # added last: nothing is kept across items
    assert [x["id"] for x in rq.read()["items"]] == [i1, i3, i2]

    w.start()
    for i in (i1, i3, i2):
        w.wait(i, "done", "failed", "cancelled", limit=240)
    assert [w.item(i)["state"] for i in (i1, i2, i3)] == ["done"] * 3

    logs = list((tmp_path / "data" / "logs").glob("server-*.log"))
    started = lambda cfg: [p for p in logs if p.name.startswith(f"server-{cfg}-")]
    assert len(started("stub-a")) == 1 and len(started("stub-b")) == 1 and len(started("stub-other")) == 1, \
        f"one start per item, and one for a collection: {sorted(p.name for p in logs)}"

    con = sqlite3.connect(tmp_path / "data" / "evalkit.sqlite")
    loads = [r[0] for r in con.execute("SELECT load_s FROM run ORDER BY id")]
    con.close()
    assert len(loads) == 4 and loads.count(0.0) == 1     # the collection's second suite reused the server
    assert [r[0] for r in query(tmp_path, "SELECT queue_item_id FROM run ORDER BY id")] == [i1, i1, i3, i2]

    w.wait_until("the worker to free the GPU", lambda: not listening(po) and not listening(pa)
                 and not kept_row(tmp_path), limit=30)


def test_a_postponed_run_stops_its_server_instead_of_keeping_it(run_root, tmp_path, monkeypatch):
    w, rq = run_root, run_root.rq
    monkeypatch.setenv("FAKE_SERVER_DELAY", str(DELAY))      # the stub server inherits it: 30 answers take ~5 s
    port = free_port()
    managed_config(tmp_path, "stub-a", port)
    a = rq.add(SUITE, "stub-a", reps=10)["id"]
    w.start()
    w.wait(a, "running")
    w.wait_until("the first answers", lambda: answers(tmp_path), limit=120)
    assert listening(port)
    rq.postpone(a)
    w.wait(a, "postponed", "done", "failed", "cancelled", limit=60)
    w.wait_until("the server to stop", lambda: not listening(port), limit=30)
    assert w.item(a)["state"] == "postponed" and not kept_row(tmp_path)


def test_a_postponed_run_whose_ctrl_c_is_lost_still_stops_at_its_next_answer(run_root, tmp_path, monkeypatch):
    """The postpone's one SIGINT can be lost: CPython drops the KeyboardInterrupt when its handler runs inside a
    finalizer (seen as "Exception ignored in: <function Popen.__del__>" right after a python_tests grade). The run
    then reads the postpone from its queue item at its next answer."""
    w, rq = run_root, run_root.rq
    monkeypatch.setenv("FAKE_SERVER_DELAY", str(DELAY))
    monkeypatch.setenv("LOSE_CTRL_C", "1")
    port = free_port()
    managed_config(tmp_path, "stub-a", port)
    a = rq.add(SUITE, "stub-a", reps=10)["id"]
    w.start()
    w.wait(a, "running")
    w.wait_until("the first answers", lambda: answers(tmp_path), limit=120)
    rq.postpone(a)
    x = w.wait(a, "postponed", "done", "failed", "cancelled", limit=60)
    assert x["state"] == "postponed" and len(answers(tmp_path)) < 30
    w.wait_until("the server to stop", lambda: not listening(port), limit=30)
    assert fact_runs(tmp_path)[-1]["status"] == "interrupted" and not kept_row(tmp_path)


# ---------- the queue pauses between the suites of a collection ----------

def test_pausing_the_queue_lets_the_running_collection_finish_and_starts_nothing_new(run_root, tmp_path, monkeypatch):
    w, rq = run_root, run_root.rq
    monkeypatch.setenv("FAKE_SERVER_DELAY", str(DELAY))
    port = free_port()
    managed_config(tmp_path, "stub-a", port)
    i = rq.add("queue-pair", "stub-a", reps=4)["id"]      # 12 answers per suite, ~2 s
    nxt = rq.add("s1", "stub-a")["id"]
    w.start()
    w.wait(i, "running")
    w.wait_until("the first answers", lambda: answers(tmp_path), limit=120)
    rq.pause()
    x = w.wait(i, "done", "failed", "cancelled", limit=180)
    assert x["state"] == "done"
    assert len(answers(tmp_path)) == 24                        # both suites of the collection finished
    time.sleep(0.3)
    assert w.item(nxt)["state"] == "waiting"                   # nothing new starts
    rq.resume()
    y = w.wait(nxt, "done", "failed", "cancelled", limit=180)
    assert y["state"] == "done"
