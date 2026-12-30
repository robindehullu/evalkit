"""The GPU lease (runqueue.Lease): one holder at a time, taken by one conditional write, freed when it expires; a direct
`evalkit run` takes it or refuses; a run or study run is live while the lease is held for it (fact_run.live,
study_run.live); the estimate and the migrations read it."""
import os
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

from conftest import drop_lease, hold_lease, queue_db
from evalkit import cli, db, estimate, migrations, sync

REPO = Path(__file__).resolve().parent.parent

RACER = """
import sys, time
sys.path.insert(0, sys.argv[1])
from evalkit import runqueue
print("ready", flush=True)
start = float(sys.stdin.readline())   # all are up: the moment to try at
while time.time() < start:
    pass
print(runqueue.Lease(sys.argv[2], "gpu", "run").take(), flush=True)
sys.stdin.read()   # stay alive until every racer has tried: a holder that is gone frees its lease at once
"""


def test_two_processes_taking_the_gpu_lease_at_once_one_wins(queue_root):
    path = str(queue_root.db_file())
    ps = [subprocess.Popen([sys.executable, "-c", RACER, str(REPO), path], stdin=subprocess.PIPE,
                           stdout=subprocess.PIPE, text=True) for _ in range(6)]
    assert [p.stdout.readline().strip() for p in ps] == ["ready"] * 6
    start = time.time() + 0.05
    for p in ps:
        p.stdin.write(f"{start}\n")
        p.stdin.flush()
    won = [p.stdout.readline().strip() for p in ps]
    for p in ps:
        p.communicate(timeout=60)
    assert sorted(won) == ["False"] * 5 + ["True"]
    con = queue_db(queue_root)                      # the row as the winner left it (its process has ended since,
    h = con.execute("SELECT * FROM lease").fetchone()   # so holder() now calls the GPU free)
    con.close()
    assert h["holder_pid"] in {p.pid for p in ps} and h["purpose"] == "run"


def test_a_held_lease_is_not_taken_and_an_expired_one_is(queue_root):
    rq = queue_root
    hold_lease(rq, "gpu", "run")
    assert not rq.Lease(rq.db_file(), "gpu", "study").take()
    hold_lease(rq, "gpu", "run", expires_in=-0.1)       # nothing renewed it
    assert rq.holder("gpu") is None
    mine = rq.Lease(rq.db_file(), "gpu", "study")
    assert mine.take()
    assert rq.holder("gpu")["holder_pid"] == os.getpid() and rq.holder("gpu")["purpose"] == "study"
    mine.release()
    assert rq.holder("gpu") is None


def test_renewing_keeps_it_and_a_lease_taken_over_is_lost(queue_root, monkeypatch):
    rq = queue_root
    now = [time.time()]                                # the queue's clock, moved by hand
    monkeypatch.setattr(rq, "time", types.SimpleNamespace(time=lambda: now[0]))
    mine = rq.Lease(rq.db_file(), "gpu", "run")
    assert mine.take()
    for _ in range(4):
        now[0] += 0.4 * rq.LEASE_S
        assert mine.renew()
    assert rq.holder("gpu") is not None              # held past its first expiry because it was renewed
    now[0] += 1.1 * rq.LEASE_S
    assert rq.holder("gpu") is None                   # not renewed: free
    other = rq.Lease(rq.db_file(), "gpu", "study")
    assert other.take()
    assert not mine.renew()                           # ours no more
    mine.release()                                    # and releasing it leaves the other holder alone
    assert rq.holder("gpu")["purpose"] == "study"


def test_the_lease_is_renewed_from_a_thread_while_the_block_runs(queue_root, monkeypatch):
    rq = queue_root
    monkeypatch.setattr(rq, "LEASE_S", 0.3)
    monkeypatch.setattr(rq, "RENEW_S", 0.05)
    with rq.gpu_lease(rq.db_file(), "run") as lease:
        while time.time() < lease.acquired + 1.5 * rq.LEASE_S:
            time.sleep(0.01)
        assert rq.holder("gpu")["acquired_at"] == lease.acquired and not lease.lost
    assert rq.holder("gpu") is None                   # released at the end


def test_an_items_process_takes_over_what_the_worker_reserved_for_it_only(queue_root):
    rq = queue_root
    a, b = rq.add("s1", "a"), rq.add("s1", "o")
    hold_lease(rq, "gpu", "queue_item", queue_item_id=a["id"])
    with pytest.raises(rq.GpuBusy, match=f"reserved by the queue worker for queue item {a['id']}"):
        with rq.gpu_lease(rq.db_file(), "run", queue_item_id=b["id"]):
            pass
    with rq.gpu_lease(rq.db_file(), "run", queue_item_id=a["id"]):
        h = rq.holder("gpu")
        assert (h["holder_pid"], h["purpose"], h["queue_item_id"]) == (os.getpid(), "run", a["id"])


# ---------- a direct evalkit run ----------

@pytest.fixture
def synced(queue_root, monkeypatch):
    """queue_root with the repo's tasks, synced, and the command line pointed at it."""
    root = queue_root.ROOT
    for n in ("tasks", "harnesses", "models.yaml"):
        (root / n).symlink_to(REPO / n)
    monkeypatch.setenv("EVALKIT_ROOT", str(root))
    con = db.connect(root / "data" / "evalkit.sqlite")
    sync.run(con, root, log=lambda *a: None)
    con.close()
    return queue_root


def runs(rq):
    con = queue_db(rq)
    n = con.execute("SELECT COUNT(*) FROM run").fetchone()[0]
    con.close()
    return n


def test_a_direct_run_refuses_while_a_queue_item_holds_the_gpu(synced, capsys):
    rq = synced
    item = rq.add("s1", "a")
    hold_lease(rq, "gpu", "run", queue_item_id=item["id"], run_id=None)
    with pytest.raises(SystemExit) as e:
        cli.main(["run", "-s", "s1", "-c", "a"])
    assert f"the GPU is in use: evalkit run of queue item {item['id']} (pid {os.getppid()}" in str(e.value)
    assert runs(rq) == 0 and rq.holder("gpu")["holder_pid"] == os.getppid()   # nothing written, nothing taken


def test_a_dry_run_needs_no_lease(synced, capsys):
    hold_lease(synced, "gpu", "run")
    cli.main(["run", "-s", "s1", "-c", "a", "--dry-run"])
    assert "to run" in capsys.readouterr().out


def test_a_direct_study_refuses_too(synced):
    hold_lease(synced, "gpu", "queue_item", queue_item_id=None)
    with pytest.raises(SystemExit, match="the GPU is in use"):
        cli.main(["explore", "grid"])


# ---------- live ----------

def a_run(rq, status="running"):
    con = queue_db(rq)
    con.execute("INSERT OR IGNORE INTO environment VALUES (1, 'e', '{}', 0)")
    con.execute("INSERT OR IGNORE INTO config(id, name, created_at) VALUES (1, 'a', 0)")
    con.execute("INSERT OR IGNORE INTO config_version(id, config_id, version, hash, spec, created_at)"
                " VALUES (1, 1, 1, 'h', '{}', 0)")
    rid = con.execute("INSERT INTO run(suite, config_version_id, environment_id, params_hash, started_at,"
                      " status) VALUES ('s1', 1, 1, 'p', ?, ?)", (time.time() - 100, status)).lastrowid
    sid = con.execute("INSERT INTO explore_run(study, study_hash, spec, started_at, status) VALUES"
                      " ('grid', 'h', '{}', 0, ?)", (status,)).lastrowid
    con.close()
    return rid, sid


def live(rq, rid, sid):
    con = db.connect(rq.db_file(), readonly=True)
    try:
        return (con.execute("SELECT live FROM fact_run WHERE run_id = ?", (rid,)).fetchone()[0],
                con.execute("SELECT live FROM study_run WHERE id = ?", (sid,)).fetchone()[0])
    finally:
        con.close()


def test_a_run_is_live_while_the_lease_is_held_for_it(queue_root):
    rq = queue_root
    rid, sid = a_run(rq)
    assert live(rq, rid, sid) == (0, 0)                              # status running, but nobody holds the GPU
    hold_lease(rq, "gpu", "run", run_id=rid)
    assert live(rq, rid, sid) == (1, 0)
    hold_lease(rq, "gpu", "study", explore_run_id=sid)
    assert live(rq, rid, sid) == (0, 1)
    hold_lease(rq, "gpu", "study", explore_run_id=sid, expires_in=-1)   # crashed: its lease is not renewed
    assert live(rq, rid, sid) == (0, 0)


def test_a_finished_run_is_not_live_whatever_the_lease_says(queue_root):
    rq = queue_root
    rid, sid = a_run(rq, status="done")
    hold_lease(rq, "gpu", "run", run_id=rid)
    assert live(rq, rid, sid) == (0, 0)


def test_the_estimate_counts_down_only_for_a_live_run(queue_root):
    rq = queue_root
    rid, _ = a_run(rq)
    con = db.connect(rq.db_file(), readonly=True)
    assert estimate.busy_since(con, "a") is None                    # running in its row, but not live
    hold_lease(rq, "gpu", "run", run_id=rid)
    assert estimate.busy_since(con, "a") == pytest.approx(time.time() - 100, abs=5)
    con.close()


# ---------- migrations ----------

def next_step(monkeypatch):
    new = migrations.LATEST + 1
    monkeypatch.setitem(migrations.STEPS, new, migrations.Step(new, "nothing", lambda con: {}))
    monkeypatch.setattr(migrations, "LATEST", new)
    return new


def test_a_crashed_run_does_not_stop_a_migration(queue_root, monkeypatch):
    rq = queue_root
    a_run(rq)                                         # status running, no lease: it crashed
    new = next_step(monkeypatch)
    monkeypatch.delenv(migrations.IGNORE_RUNS, raising=False)
    assert db.schema_version(migrations.migrated(rq.db_file())) == new


def test_a_live_lease_stops_a_migration(queue_root, monkeypatch):
    rq = queue_root
    rid, _ = a_run(rq)
    hold_lease(rq, "gpu", "run", run_id=rid)
    next_step(monkeypatch)
    with pytest.raises(migrations.UnfinishedRuns, match=f"evalkit run, run {rid} .* holds the GPU"):
        migrations.migrated(rq.db_file())
    drop_lease(rq)
    migrations.migrated(rq.db_file()).close()


# ---------- a holder that is gone; renewing under load; a lease lost ----------

def dead_pid():
    """The pid of a process that has ended."""
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


@pytest.mark.parametrize("resource,purpose", [("gpu", "run"), ("gpu", "queue_item"), ("worker", "worker")])
def test_a_lease_whose_holder_process_is_gone_is_free_at_once(queue_root, resource, purpose):
    rq = queue_root
    hold_lease(rq, resource, purpose, pid=dead_pid(), expires_in=60)   # it crashed a second ago: not expired yet
    assert rq.holder(resource) is None
    mine = rq.Lease(rq.db_file(), resource, "study" if resource == "gpu" else "worker")
    assert mine.take()
    assert rq.holder(resource)["holder_pid"] == os.getpid()


def test_a_crashed_holder_does_not_stop_a_migration(queue_root, monkeypatch):
    rq = queue_root
    hold_lease(rq, "gpu", "run", pid=dead_pid(), expires_in=60)
    con = queue_db(rq)
    migrations.refuse_while_running(con, migrations.LATEST)   # no UnfinishedRuns
    con.close()


def test_a_renewal_waits_at_most_a_moment_and_tries_again_while_the_database_is_busy(queue_root, monkeypatch):
    """Another process holding the write lock longer than the lease lasts must not make the holder lose it: each try
    waits a moment (BUSY_S), then tries again, and the lease is renewed as soon as the lock is free."""
    import sqlite3
    import threading
    rq = queue_root
    monkeypatch.setattr(rq, "LEASE_S", 0.4)
    monkeypatch.setattr(rq, "RENEW_S", 0.05)
    monkeypatch.setattr(rq, "BUSY_S", 0.1, raising=False)
    tries, real = [], rq.Lease.renew

    def timed(self, *a, **k):
        t = time.time()
        try:
            return real(self, *a, **k)
        finally:
            tries.append((t, time.time()))
    monkeypatch.setattr(rq.Lease, "renew", timed)
    with rq.gpu_lease(rq.db_file(), "run") as lease:
        busy = sqlite3.connect(rq.db_file(), isolation_level=None)
        busy.execute("BEGIN IMMEDIATE")
        t0 = time.time()
        time.sleep(0.8)                                # twice the lease's length
        busy.execute("ROLLBACK")
        busy.close()
        t1 = time.time()
        while (rq.holder("gpu") or {"renewed_at": 0})["renewed_at"] <= t1 and time.time() < t1 + 5:   # expired: None
            time.sleep(0.01)
        assert not lease.lost
        assert rq.holder("gpu")["renewed_at"] > t1     # renewed once the lock was free
    during = [(a, b) for a, b in tries if t0 < a < t1]
    assert len(during) >= 3                            # it kept trying meanwhile
    assert max(b - a for a, b in tries) < 0.5          # and no try waited longer than a moment


def steal(rq, resource="gpu", purpose="run"):
    """Another live process takes the lease after ours expired (ours was not renewed: the process was stopped)."""
    con = queue_db(rq)
    con.execute("UPDATE lease SET expires_at = 0 WHERE resource = ?", (resource,))
    con.close()
    assert rq.Lease(rq.db_file(), resource, purpose, pid=os.getppid()).take()


def test_a_lease_taken_by_another_process_is_noticed_at_the_next_check(queue_root):
    rq = queue_root
    with rq.gpu_lease(rq.db_file(), "run") as lease:
        lease.check()
        steal(rq)
        with pytest.raises(rq.LeaseLost, match="evalkit run"):
            lease.check()
    assert rq.holder("gpu")["holder_pid"] == os.getppid()   # releasing ours left the new holder alone


def test_a_run_that_lost_the_gpu_stops_at_its_next_answer_and_is_interrupted(synced, monkeypatch):
    from evalkit import runner
    rq = synced
    asked = []

    def answer(self, body, limit_s):
        asked.append(1)
        if len(asked) == 2:
            steal(rq)
        return runner.stream.Read({"choices": [{"message": {"role": "assistant", "content": "ANSWER: yes"}, "finish_reason": "stop"}],
                "timings": {"prompt_n": 1, "predicted_n": 1, "predicted_per_second": 1.0}})
    monkeypatch.setattr(runner.Server, "answer", answer)
    monkeypatch.setattr(runner.Server, "__enter__", lambda self: self)
    monkeypatch.setattr(runner.Server, "__exit__", lambda self, *a: None)
    con = db.connect(rq.db_file())
    with pytest.raises(rq.LeaseLost):
        runner.run(con, rq.ROOT, "ok", "a", reps=5, auto_grade=False)
    assert len(asked) == 2
    assert con.execute("SELECT status FROM run ORDER BY id DESC LIMIT 1").fetchone()[0] == "interrupted"


@pytest.mark.parametrize("asked", ["postpone", "cancel", "requeue"])
def test_an_items_run_whose_ctrl_c_was_lost_stops_at_its_next_answer_when_asked(synced, monkeypatch, asked):
    """The queue asks a running item to stop by writing stop_asked and sending Ctrl-C. CPython drops a
    KeyboardInterrupt raised while a finalizer runs ("Exception ignored in: <function Popen.__del__>"), so that one
    signal can be lost; the run reads its item's stop_asked at each answer and stops there instead."""
    import signal
    from conftest import set_item
    from evalkit import runner
    rq = synced
    iid = rq.add("ok", "a")["id"]
    set_item(rq, iid, state="running", pid=os.getpid())
    monkeypatch.setenv(rq.ITEM_ENV, str(iid))
    asked_n = []

    def answer(self, body, limit_s):
        asked_n.append(1)
        if len(asked_n) == 2:
            set_item(rq, iid, stop_asked=asked)   # rq.postpone/cancel without the signal: it never arrives
        return runner.stream.Read({"choices": [{"message": {"role": "assistant", "content": "ANSWER: yes"}, "finish_reason": "stop"}],
                "timings": {"prompt_n": 1, "predicted_n": 1, "predicted_per_second": 1.0}})
    monkeypatch.setattr(runner.Server, "answer", answer)
    monkeypatch.setattr(runner.Server, "__enter__", lambda self: self)
    monkeypatch.setattr(runner.Server, "__exit__", lambda self, *a: None)
    con = db.connect(rq.db_file())
    before = signal.getsignal(signal.SIGINT)
    try:
        with pytest.raises(rq.StopAsked, match="asked this item to stop") as e:
            runner.run(con, rq.ROOT, "ok", "a", reps=5, auto_grade=False)
        assert e.value.asked == asked
        assert signal.getsignal(signal.SIGINT) == signal.SIG_IGN   # the Ctrl-C still on its way can't cut the stop short
    finally:
        signal.signal(signal.SIGINT, before)
    assert len(asked_n) == 2
    assert con.execute("SELECT status FROM run ORDER BY id DESC LIMIT 1").fetchone()[0] == "interrupted"
    q = queue_db(rq)
    assert q.execute("SELECT outcome FROM queue_item WHERE id = ?", (iid,)).fetchone()[0] == "interrupted"
    q.close()


@pytest.mark.parametrize("asked", ["postpone", "cancel", "requeue"])
def test_an_item_whose_ctrl_c_was_lost_as_it_started_stops_before_it_does_anything(queue_root, asked):
    """CPython also drops the KeyboardInterrupt of a Ctrl-C that lands in a weakref callback of an import ("Exception
    ignored in: <function _get_module_lock.<locals>.cb>"): the process goes on as if nobody asked. It reads what was
    asked as it takes the GPU, before it loads a model, and not only at its first answer."""
    import signal
    from conftest import set_item
    rq = queue_root
    iid = rq.add("s1", "a")["id"]
    set_item(rq, iid, state="running", pid=os.getpid(), stop_asked=asked)   # asked while it was still importing
    before = signal.getsignal(signal.SIGINT)
    went_on = False
    try:
        with pytest.raises(rq.StopAsked) as e:
            with rq.gpu_lease(rq.db_file(), "run", iid):
                went_on = True
    finally:
        signal.signal(signal.SIGINT, before)
    assert not went_on and e.value.asked == asked
    con = queue_db(rq)
    assert con.execute("SELECT outcome FROM queue_item WHERE id = ?", (iid,)).fetchone()[0] == "interrupted"
    con.close()
    assert rq.holder("gpu") is None


def test_a_run_by_hand_or_the_workers_reservation_has_no_item_stop_to_read(queue_root):
    from conftest import set_item
    rq = queue_root
    iid = rq.add("s1", "a")["id"]
    set_item(rq, iid, state="running", stop_asked="postpone")
    with rq.gpu_lease(rq.db_file(), "run") as lease:   # a run started by hand: no queue item
        lease.check()
    res = rq.Lease(rq.db_file(), "gpu", "queue_item", queue_item_id=iid)
    assert res.take()
    res.check()                                         # the worker's reservation for the item
    res.release()


@pytest.mark.parametrize("ending,outcome", [(None, "done"), (SystemExit(0), "done"), (SystemExit(75), "failed"),
                                            (SystemExit(3), "failed"), (KeyboardInterrupt(), "interrupted"),
                                            (RuntimeError("a bug"), "failed")])
def test_an_items_process_records_how_it_ended_as_it_lets_the_gpu_go(queue_root, ending, outcome):
    import contextlib
    from conftest import set_item
    rq = queue_root
    iid = rq.add("s1", "a")["id"]
    set_item(rq, iid, state="running")
    with contextlib.suppress(BaseException):
        with rq.gpu_lease(rq.db_file(), "run", iid):
            if ending is not None:
                raise ending
    con = queue_db(rq)
    assert con.execute("SELECT outcome FROM queue_item WHERE id = ?", (iid,)).fetchone()[0] == outcome
    con.close()
    assert rq.holder("gpu") is None


def test_a_process_this_user_may_not_signal_still_counts_as_alive(queue_root):
    """os.kill(pid, 0) answers EPERM for another user's process: it exists. Only "no such process" means gone."""
    rq = queue_root
    assert rq.alive(1) and rq.group_alive(1)
    assert not rq.alive(dead_pid()) and not rq.alive(None)
