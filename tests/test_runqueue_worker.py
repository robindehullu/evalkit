"""What the queue worker does with an item as its `evalkit run` process starts, ends, is interrupted or holds.

The worker runs in a thread of the test, on a throwaway queue, root and database (the `queue_root` fixture), and starts
a stand-in for the evalkit command: a script that ends the way the suite's name says (ok, bad, held, slow). No model.
The stand-in does not take the GPU lease over, so the worker's reservation for the item is what holds it."""
import os
import signal
import stat
import subprocess
import sys
import time

import pytest

from conftest import drop_lease, hold_lease, queue_db, set_item

FAKE_EVALKIT = f"""#!{sys.executable}
import os, signal, sys, time
from pathlib import Path
data = Path(__file__).parent
args = sys.argv[1:]
mode = args[args.index("-s") + 1] if "-s" in args else "ok"          # `explore STUDY` has no suite
(data / f"item-{{os.environ.get('EVALKIT_QUEUE_ITEM')}}").write_text(" ".join(args))
if mode == "bad":
    sys.exit(1)
if mode == "held":
    signal.signal(signal.SIGINT, lambda *a: sys.exit(75))              # stopped by Ctrl-C: also "held"
    (data / "held-ready").write_text("")                               # from here on Ctrl-C ends it with 75
    if (data / "held-once").exists():
        sys.exit(0)
    while not (data / "release").exists():                            # the test puts the queue on hold, then releases
        time.sleep(0.02)
    (data / "held-once").write_text("")
    sys.exit(75)                                                       # evalkit's code for "stopped because of the hold"
if mode == "slow":
    time.sleep(60)
time.sleep(0.05)
"""


@pytest.fixture
def worker(queue_worker, monkeypatch, tmp_path):
    script = tmp_path / "data" / "fake-cli"   # not named "evalkit": the machine's own queue worker would wait for it
    script.write_text(FAKE_EVALKIT)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(queue_worker.rq, "EVALKIT", script)
    return queue_worker


# ---------- an item ends ----------

def test_an_item_whose_run_succeeds_is_done(worker):
    rq = worker.rq
    a = rq.add("ok", "a", reps=3, notes="hello")
    worker.start()
    x = worker.wait(a["id"], "done")
    assert x["rc"] == 0 and x["starts"] == 1 and x["ran_s"] > 0 and "finished" in x and "pid" not in x


def test_the_log_shows_the_command_the_item_ran(worker):
    rq = worker.rq
    a = rq.add("ok", "a", reps=3, notes="hello")
    worker.start()
    worker.wait(a["id"], "done")
    log = worker.log(a["id"])
    assert f"ok a\n$ {rq.EVALKIT} run -s ok -c a --keep-server --sync --reps 3 --notes hello\n" in log


def test_the_items_process_is_told_its_item(worker, tmp_path):
    a = worker.rq.add("ok", "a")
    worker.start()
    worker.wait(a["id"], "done")
    assert (tmp_path / "data" / f"item-{a['id']}").exists()     # EVALKIT_QUEUE_ITEM: the run records it, takes the GPU


def test_a_study_runs_as_evalkit_explore(worker):
    rq = worker.rq
    st = rq.add_explore("grid")
    worker.start()
    worker.wait(st["id"], "done")
    assert f"study grid\n$ {rq.EVALKIT} explore grid\n" in worker.log(st["id"])


def test_an_item_whose_run_fails_is_failed_with_its_exit_code(worker):
    a = worker.rq.add("bad", "a")
    worker.start()
    x = worker.wait(a["id"], "failed")
    assert x["rc"] == 1 and "finished" in x


def test_items_run_one_at_a_time_in_the_order_of_the_queue(worker):
    rq = worker.rq
    ids = [rq.add("ok", c)["id"] for c in ("x", "a", "o")]
    worker.start()
    for i in ids:
        worker.wait(i, "done")
    started = [worker.item(i)["started"] for i in ids]
    finished = [worker.item(i)["finished"] for i in ids]
    assert started == sorted(started)
    assert all(finished[k] <= started[k + 1] for k in range(2))


def test_the_worker_reports_idle_when_nothing_waits(worker):
    worker.start()
    worker.wait_until("an idle worker", lambda: worker.rq.read()["worker"].get("status") == "idle")
    assert worker.rq.read()["worker"]["pid"] == os.getpid()


# ---------- the worker waits ----------

def test_nothing_starts_while_the_queue_is_on_hold(worker):
    rq = worker.rq
    rq.set_paused(True)
    a = rq.add("ok", "a")
    worker.start()
    worker.wait_until("a worker on hold", lambda: rq.read()["worker"].get("status") == "paused")
    time.sleep(0.5)
    assert worker.item(a["id"])["state"] == "waiting"
    rq.set_paused(False)
    worker.wait(a["id"], "done")


def test_nothing_starts_while_a_run_outside_the_queue_holds_the_gpu(worker):
    rq = worker.rq
    hold_lease(rq, "gpu", "run")
    a = rq.add("ok", "a")
    worker.start()
    worker.wait_until("the worker to see the outside run",
                      lambda: rq.read()["worker"].get("status", "").startswith("waiting for a run started outside the queue"))
    assert "evalkit run" in rq.read()["worker"]["status"]
    time.sleep(0.5)
    assert worker.item(a["id"])["state"] == "waiting"
    drop_lease(rq)
    worker.wait(a["id"], "done")


def test_an_expired_lease_of_a_run_outside_the_queue_does_not_hold_it_up(worker):
    rq = worker.rq
    hold_lease(rq, "gpu", "run", expires_in=-1)    # a run that crashed: nothing renews its lease
    a = rq.add("ok", "a")
    worker.start()
    worker.wait(a["id"], "done")


def test_the_worker_reserves_the_gpu_for_its_item_and_frees_it_after(worker):
    rq = worker.rq
    a = rq.add("slow", "a")
    worker.start()
    worker.wait(a["id"], "running")
    h = rq.holder("gpu")
    assert (h["purpose"], h["queue_item_id"], h["holder_pid"]) == ("queue_item", a["id"], os.getpid())
    rq.cancel(a["id"])
    worker.wait(a["id"], "cancelled")
    assert rq.holder("gpu") is None


def test_an_item_whose_process_is_killed_is_interrupted_and_the_next_one_starts(worker):
    """Killed by a signal (the OOM killer, kill -9) is not a failure of the run: it can be resumed."""
    rq = worker.rq
    a, b = rq.add("slow", "a"), rq.add("ok", "a")
    worker.start()
    worker.wait_until("its process", lambda: worker.item(a["id"]).get("pid"))
    os.kill(worker.item(a["id"])["pid"], signal.SIGKILL)
    x = worker.wait(a["id"], "interrupted", "failed")
    assert x["state"] == "interrupted" and x["rc"] == -signal.SIGKILL
    worker.wait(b["id"], "done")
    rq.resume(a["id"])
    assert worker.item(a["id"])["state"] == "waiting"


def test_paused_items_are_skipped(worker):
    rq = worker.rq
    first, second = rq.add("ok", "a"), rq.add("ok", "o")
    rq.pause(first["id"])
    worker.start()
    worker.wait(second["id"], "done")
    time.sleep(0.3)
    assert worker.item(first["id"])["state"] == "paused"


# ---------- pause and cancel a running item ----------

def test_a_running_item_that_is_paused_keeps_its_place_and_continues_when_resumed(worker):
    rq = worker.rq
    a = rq.add("slow", "a")
    worker.start()
    worker.wait(a["id"], "running")
    worker.wait_until("its process", lambda: worker.item(a["id"]).get("pid"))
    rq.pause(a["id"])
    x = worker.wait(a["id"], "paused")
    assert "pause" not in x and "pid" not in x and x["rc"] != 0 and x["ran_s"] > 0 and "paused_at" in x
    rq.resume(a["id"])
    x = worker.wait(a["id"], "running")
    assert x["starts"] == 2
    assert worker.log(a["id"]).count("=== ") == 2 and "(resumed)" in worker.log(a["id"])


def test_a_running_item_that_is_cancelled_is_cancelled_not_failed(worker):
    rq = worker.rq
    a = rq.add("slow", "a")
    worker.start()
    worker.wait(a["id"], "running")
    worker.wait_until("its process", lambda: worker.item(a["id"]).get("pid"))
    rq.cancel(a["id"])
    x = worker.wait(a["id"], "cancelled")
    assert x["rc"] != 0 and "finished" in x and "pid" not in x


def test_running_time_adds_up_over_the_parts_of_a_paused_item(worker):
    rq = worker.rq
    a = rq.add("slow", "a")
    worker.start()
    worker.wait_until("its process", lambda: worker.item(a["id"]).get("pid"))
    rq.pause(a["id"])
    first = worker.wait(a["id"], "paused")["ran_s"]
    rq.resume(a["id"])
    worker.wait_until("a second start", lambda: worker.item(a["id"]).get("starts") == 2 and worker.item(a["id"]).get("pid"))
    rq.pause(a["id"])
    assert worker.wait(a["id"], "paused")["ran_s"] > first


# ---------- hold in the middle of an item ----------

def test_an_item_stopped_by_the_hold_goes_back_in_line_and_continues_when_released(worker, tmp_path):
    rq = worker.rq
    a, behind = rq.add("held", "a"), rq.add("ok", "o")
    worker.start()
    worker.wait(a["id"], "running")
    rq.set_paused(True)
    (tmp_path / "data" / "release").write_text("")      # the run now stops with evalkit's "held" exit code
    x = worker.wait(a["id"], "waiting")
    assert "held_at" in x and "rc" not in x and "finished" not in x and x["starts"] == 1
    assert [y["id"] for y in rq.read()["items"]] == [a["id"], behind["id"]]     # same place in line
    time.sleep(0.5)
    assert worker.item(a["id"])["state"] == "waiting" and worker.item(behind["id"])["state"] == "waiting"
    rq.set_paused(False)
    x = worker.wait(a["id"], "done")
    assert x["starts"] == 2 and x["rc"] == 0
    assert "(resumed)" in worker.log(a["id"])
    worker.wait(behind["id"], "done")


def test_a_cancelled_item_is_not_held_back_in_line(worker, tmp_path):
    rq = worker.rq
    a = rq.add("held", "a")
    worker.start()
    worker.wait(a["id"], "running")
    worker.wait_until("its Ctrl-C handler", lambda: (tmp_path / "data" / "held-ready").exists())   # a pid alone is too early
    rq.cancel(a["id"])                       # Ctrl-C ends the stand-in with the "held" code; the cancel flag decides
    x = worker.wait(a["id"], "cancelled")
    assert x["rc"] == 75 and "held_at" not in x


# ---------- start-up ----------

def test_an_item_left_running_by_a_crash_becomes_interrupted(worker):
    rq = worker.rq
    a, b = rq.add("ok", "a"), rq.add("ok", "a")
    set_item(rq, a["id"], state="running", pid=2**22 + 1)                      # no lease: nobody runs it
    set_item(rq, b["id"], state="running", pid=2**22 + 2, stop_asked="pause")
    rq.hold()                                                                   # so the worker starts nothing else
    worker.start()
    # The worker records its pid before it reaps (in _start_next), so wait for the items, not for the pid.
    x = worker.wait(a["id"], "interrupted", "paused", "done", "failed", "cancelled")
    y = worker.wait(b["id"], "interrupted", "paused", "done", "failed", "cancelled")
    assert x["state"] == "interrupted" and "finished" in x and "pid" not in x
    assert y["state"] == "paused" and "pause" not in y and "paused_at" in y


def test_an_interrupted_item_can_be_resumed_and_runs_again(worker):
    rq = worker.rq
    a = rq.add("ok", "a")
    set_item(rq, a["id"], state="running", pid=2**22 + 1)
    worker.start()
    worker.wait(a["id"], "interrupted")
    rq.resume(a["id"])
    assert worker.wait(a["id"], "done")["rc"] == 0


def test_a_second_worker_waits_while_another_is_alive_and_takes_over_when_it_is_gone(worker, capsys):
    rq = worker.rq
    hold_lease(rq, "worker", "worker")   # another worker, its lease renewed
    a = rq.add("ok", "a")
    worker.start()
    worker.wait_until("the message", lambda: "another worker is running" in capsys.readouterr().out)
    time.sleep(0.3)
    assert worker.thread.is_alive() and worker.item(a["id"])["state"] == "waiting"
    drop_lease(rq, "worker")             # the other worker stopped
    worker.wait(a["id"], "done")


def test_the_lease_of_a_worker_that_crashed_is_taken_at_once(worker):
    rq = worker.rq
    p = subprocess.Popen(["true"])
    p.wait()
    hold_lease(rq, "worker", "worker", pid=p.pid, expires_in=60)   # not expired, but its process is gone
    a = rq.add("ok", "a")
    worker.start()
    worker.wait(a["id"], "done", limit=5)


def test_a_worker_that_lost_its_lease_starts_nothing_more_and_stops(worker):
    """It was stopped (SIGSTOP, a hung disk) past its lease and another worker took over: two workers never run."""
    rq = worker.rq
    worker.start()
    worker.wait_until("the worker", lambda: rq.holder("worker") and rq.holder("worker")["holder_pid"] == os.getpid())
    con = queue_db(rq)
    con.execute("UPDATE lease SET expires_at = 0 WHERE resource = 'worker'")
    con.close()
    assert rq.Lease(rq.db_file(), "worker", "worker", pid=os.getppid()).take()
    a = rq.add("ok", "a")
    worker.thread.join(timeout=5)
    assert not worker.thread.is_alive()
    assert worker.item(a["id"])["state"] == "waiting"
    assert rq.holder("worker")["holder_pid"] == os.getppid()


def test_a_worker_whose_lease_expired_is_replaced(worker):
    rq = worker.rq
    hold_lease(rq, "worker", "worker", expires_in=-1)
    a = rq.add("ok", "a")
    worker.start()
    worker.wait(a["id"], "done")


def test_an_item_whose_process_ended_after_its_worker_died_gets_the_outcome_it_recorded(worker):
    """The worker died; the item's process went on, finished and wrote how it ended (queue_item.outcome) as it let the
    GPU go. The next worker records that, not "interrupted"."""
    rq = worker.rq
    ids = [rq.add("ok", "a")["id"] for _ in range(4)]
    for iid, outcome in zip(ids, ("done", "held", "failed", "interrupted")):
        set_item(rq, iid, state="running", pid=2**22 + iid, started_at=time.time() - 5, outcome=outcome)
    rq.hold()
    worker.start()
    # The worker records its pid before it reaps (in _start_next), so wait for the items, not for the pid.
    worker.wait_until("the worker to reap", lambda: all(worker.item(i)["state"] != "running" for i in ids))
    assert [worker.item(i)["state"] for i in ids] == ["done", "waiting", "failed", "interrupted"]
    assert "held_at" in worker.item(ids[1])
