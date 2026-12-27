"""What the queue worker does with an item as its `evalkit run` process starts, ends or is interrupted, and when the queue pauses.

The worker runs in a thread of the test, on a throwaway queue, root and database (the `queue_root` fixture), and starts
a stand-in for the evalkit command: a script that ends the way the suite's name says (ok, bad, open, slow). No model.
The stand-in does not take the GPU lease over, so the worker's reservation for the item is what holds it."""
import os
import signal
import stat
import subprocess
import sys
import time

import pytest

from conftest import drop_lease, hold_lease, queue_db, set_item

# A shell script, not Python: a Ctrl-C ends it (or `sleep`) at any moment. Python can drop one that arrives while it
# imports, and the stand-in, unlike evalkit, does not read stop_asked: it would run on.
FAKE_EVALKIT = """#!/bin/sh
data=${0%/*}
mode=ok                                      # `explore STUDY` has no suite
last=
for arg in "$@"; do
    [ "$last" = -s ] && mode=$arg
    last=$arg
done
echo "$*" > "$data/item-$EVALKIT_QUEUE_ITEM"
case $mode in
bad) exit 1 ;;
open)
    trap 'exit 1' INT
    : > "$data/open-ready"
    [ -e "$data/open-once" ] && exit 0
    while [ ! -e "$data/finish" ]; do        # the test pauses the queue, then lets it finish
        sleep 0.02
    done
    : > "$data/open-once"
    exit 0 ;;
slow) exec sleep 60 ;;
esac
exec sleep 0.05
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
    assert f"ok a\n$ {rq.EVALKIT} run -s ok -c a --sync --reps 3 --notes hello\n" in log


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


# ---------- the worker starts and stops itself ----------

def test_the_worker_stops_when_nothing_waits(worker):
    worker.start()
    worker.gone()
    assert worker.results == [None] and worker.rq.holder("worker") is None


def test_the_worker_stops_after_the_last_item(worker):
    rq = worker.rq
    a, b = rq.add("ok", "a"), rq.add("ok", "o")
    worker.start()
    worker.wait(b["id"], "done")
    worker.gone()
    assert worker.item(a["id"])["state"] == "done" and rq.holder("worker") is None


def test_the_worker_stops_while_the_queue_is_paused_and_resume_starts_one(worker):
    rq = worker.rq
    rq.pause()
    a = rq.add("ok", "a")
    worker.start()
    worker.gone()
    assert worker.item(a["id"])["state"] == "waiting" and rq._spawn.calls == 0   # paused: add started none
    rq.resume()
    assert rq._spawn.calls == 1
    worker.wait(a["id"], "done")


def test_adding_an_item_starts_a_worker_when_none_runs(worker):
    rq = worker.rq
    worker.start()
    worker.gone()
    a = rq.add("ok", "a")
    assert rq._spawn.calls == 1
    worker.wait(a["id"], "done")
    worker.gone()
    st = rq.add_explore("grid")
    assert rq._spawn.calls == 2
    worker.wait(st["id"], "done")


def test_requeue_and_retry_start_a_worker(worker):
    rq = worker.rq
    a, b = rq.add("ok", "a"), rq.add("bad", "a")
    rq.postpone(a["id"])
    worker.start()
    worker.wait(b["id"], "failed")
    worker.gone()
    calls = rq._spawn.calls
    rq.requeue(a["id"])
    assert rq._spawn.calls == calls + 1
    worker.wait(a["id"], "done")
    worker.gone()
    c = rq.retry(b["id"])
    assert rq._spawn.calls == calls + 2
    worker.wait(c["id"], "failed")


def test_the_queue_starts_no_second_worker_while_one_runs(queue_root):
    rq = queue_root
    hold_lease(rq, "worker", "worker")   # a worker, its lease renewed
    rq.add("ok", "a")
    rq.resume()
    assert rq._spawn.calls == 0 and rq.start_worker() == "already running"


def test_start_worker_starts_none_when_there_is_nothing_to_run(queue_root):
    rq = queue_root
    assert rq.start_worker() == "nothing to run"
    rq.pause()
    rq.add("ok", "a")
    assert rq.start_worker() == "paused" and rq._spawn.calls == 0


def test_an_item_left_running_by_a_crash_needs_a_worker_even_when_paused(queue_root):
    """The worker that ran it died with it: only a worker reaps it, so one is needed even with nothing to start."""
    rq = queue_root
    rq.pause()
    a = rq.add("ok", "a")
    assert not rq.read()["worker_needed"]
    set_item(rq, a["id"], state="running", pid=2**22 + 1)   # no lease: nobody runs it
    assert rq.read()["worker_needed"]
    assert rq.start_worker() == "started" and rq._spawn.calls == 1


def test_the_queue_needs_a_worker_when_items_wait_and_none_runs(queue_root):
    """After a reboot or a crash: waiting items, not paused, no worker. `evalkit queue start` starts one."""
    rq = queue_root
    assert not rq.read()["worker_needed"]
    rq.add("ok", "a")                       # the worker it starts (here: none) is what makes this false again
    assert rq.read()["worker_needed"]
    hold_lease(rq, "worker", "worker")
    assert not rq.read()["worker_needed"]
    drop_lease(rq, "worker")
    rq.pause()
    assert not rq.read()["worker_needed"]


def test_an_item_added_while_the_worker_decides_to_stop_is_run(worker, monkeypatch):
    """The worker looks whether anything is left and stops in one write transaction: an item added between its first
    look and its stop is seen, though the add found the worker still running and started none."""
    rq = worker.rq
    added = []
    real = rq.needs_work

    def add_then_look():
        if not added:
            added.append(rq.add("ok", "a"))
            return False                    # what the worker saw just before the add
        return real()
    monkeypatch.setattr(rq, "needs_work", add_then_look)
    worker.start()
    worker.wait_until("the add", lambda: added)
    worker.wait(added[0]["id"], "done")
    assert rq._spawn.calls == 0


def test_a_worker_waiting_for_another_gives_up_when_nothing_is_left_to_run(worker):
    rq = worker.rq
    hold_lease(rq, "worker", "worker")   # another worker, its lease renewed
    worker.start()
    worker.gone()
    assert worker.results == [None]


def test_the_worker_starts_again_when_the_code_changed_after_an_item(worker):
    """It stops between items when the checkout's code changed, and `evalkit queue work` runs itself again on it."""
    rq = worker.rq
    a, b = rq.add("ok", "a"), rq.add("ok", "a")
    worker.code = lambda: "old" if worker.item(a["id"])["state"] != "done" else "new"
    worker.start()
    worker.gone()
    assert worker.results == [rq.RESTART]
    assert worker.item(b["id"])["state"] == "waiting" and rq.holder("worker") is None


def test_the_worker_stops_a_kept_server_before_it_stops(worker, monkeypatch):
    rq = worker.rq
    stopped = []
    monkeypatch.setattr(rq, "_stop_kept", lambda: stopped.append(True))
    worker.start()
    worker.gone()
    assert stopped


# ---------- the worker waits ----------


def test_nothing_starts_while_a_run_outside_the_queue_holds_the_gpu(worker):
    rq = worker.rq
    hold_lease(rq, "gpu", "run")
    a = rq.add("ok", "a")
    worker.start()
    worker.wait_until("the worker to see the outside run",
                      lambda: rq.read()["worker"].get("status", "").startswith("waiting for a run started outside the queue"))
    assert "evalkit run" in rq.read()["worker"]["status"]
    time.sleep(0.1)                      # several polls of the worker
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
    """Killed by a signal (the OOM killer, kill -9) is not a failure of the run: it can be requeued."""
    rq = worker.rq
    a, b = rq.add("slow", "a"), rq.add("ok", "a")
    worker.start()
    worker.wait_until("its process", lambda: worker.item(a["id"]).get("pid"))
    os.kill(worker.item(a["id"])["pid"], signal.SIGKILL)
    x = worker.wait(a["id"], "interrupted", "failed")
    assert x["state"] == "interrupted" and x["rc"] == -signal.SIGKILL
    worker.wait(b["id"], "done")
    assert rq.requeue(a["id"])["state"] == "waiting"      # as requeue left it: the worker may start it at once


def test_postponed_items_are_skipped(worker):
    rq = worker.rq
    first, second = rq.add("ok", "a"), rq.add("ok", "o")
    rq.postpone(first["id"])
    worker.start()
    worker.wait(second["id"], "done")
    time.sleep(0.1)                      # several polls of the worker
    assert worker.item(first["id"])["state"] == "postponed"


# ---------- postpone and cancel a running item ----------

def test_a_running_item_that_is_postponed_keeps_its_place_and_continues_when_requeued(worker):
    rq = worker.rq
    a = rq.add("slow", "a")
    worker.start()
    worker.wait(a["id"], "running")
    worker.wait_until("its process", lambda: worker.item(a["id"]).get("pid"))
    rq.postpone(a["id"])
    x = worker.wait(a["id"], "postponed")
    assert "postpone" not in x and "pid" not in x and x["rc"] != 0 and x["ran_s"] > 0 and "postponed_at" in x
    rq.requeue(a["id"])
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


def test_running_time_adds_up_over_the_parts_of_a_postponed_item(worker):
    rq = worker.rq
    a = rq.add("slow", "a")
    worker.start()
    worker.wait_until("its process", lambda: worker.item(a["id"]).get("pid"))
    rq.postpone(a["id"])
    first = worker.wait(a["id"], "postponed")["ran_s"]
    rq.requeue(a["id"])
    worker.wait_until("a second start", lambda: worker.item(a["id"]).get("starts") == 2 and worker.item(a["id"]).get("pid"))
    rq.postpone(a["id"])
    assert worker.wait(a["id"], "postponed")["ran_s"] > first


def test_stopping_the_queue_puts_the_running_item_back_in_line_and_resume_continues_it(worker):
    rq = worker.rq
    a, b = rq.add("slow", "a")["id"], rq.add("ok", "o")["id"]
    worker.start()
    worker.wait(a, "running")
    assert rq.stop() == a
    x = worker.wait(a, "waiting", "postponed", "interrupted", "failed")
    assert x["state"] == "waiting" and "requeue" not in x and "rc" not in x and "requeued" in x and x["ran_s"] > 0
    worker.gone()
    assert [y["id"] for y in rq.read()["items"]] == [a, b] and worker.item(b)["state"] == "waiting"
    rq.resume()                                                # resuming the queue is enough
    assert worker.wait(a, "running")["starts"] == 2


# ---------- the queue pauses in the middle of an item ----------

def test_pausing_the_queue_lets_the_running_item_finish_and_starts_nothing_new(worker, tmp_path):
    rq = worker.rq
    a, behind = rq.add("open", "a"), rq.add("ok", "o")
    worker.start()
    worker.wait(a["id"], "running")
    rq.pause()
    time.sleep(0.1)                      # several polls of the worker
    assert worker.item(a["id"])["state"] == "running"          # a pause does not stop the running item
    assert worker.item(behind["id"])["state"] == "waiting"
    (tmp_path / "data" / "finish").write_text("")            # the running item finishes
    x = worker.wait(a["id"], "done")
    assert x["starts"] == 1 and x["rc"] == 0
    time.sleep(0.1)                      # several polls of the worker
    assert worker.item(behind["id"])["state"] == "waiting"    # nothing new starts
    rq.resume()
    worker.wait(behind["id"], "done")


def test_a_cancelled_item_does_not_go_back_in_line(worker, tmp_path):
    rq = worker.rq
    a = rq.add("open", "a")
    worker.start()
    worker.wait(a["id"], "running")
    worker.wait_until("its Ctrl-C handler", lambda: (tmp_path / "data" / "open-ready").exists())   # a pid alone is too early
    rq.cancel(a["id"])                       # Ctrl-C ends the stand-in; the cancel flag decides
    x = worker.wait(a["id"], "cancelled")
    assert "requeued" not in x


# ---------- start-up ----------

def test_an_item_left_running_by_a_crash_becomes_interrupted(worker):
    rq = worker.rq
    a, b = rq.add("ok", "a"), rq.add("ok", "a")
    set_item(rq, a["id"], state="running", pid=2**22 + 1)                      # no lease: nobody runs it
    set_item(rq, b["id"], state="running", pid=2**22 + 2, stop_asked="postpone")
    rq.pause()                                                                  # so the worker starts nothing else
    worker.start()
    # The worker records its pid before it reaps (in _start_next), so wait for the items, not for the pid.
    x = worker.wait(a["id"], "interrupted", "postponed", "done", "failed", "cancelled")
    y = worker.wait(b["id"], "interrupted", "postponed", "done", "failed", "cancelled")
    assert x["state"] == "interrupted" and "finished" in x and "pid" not in x
    assert y["state"] == "postponed" and "postpone" not in y and "postponed_at" in y


def test_an_interrupted_item_can_be_requeued_and_runs_again(worker):
    rq = worker.rq
    a = rq.add("ok", "a")
    set_item(rq, a["id"], state="running", pid=2**22 + 1)
    worker.start()
    worker.wait(a["id"], "interrupted")
    rq.requeue(a["id"])
    assert worker.wait(a["id"], "done")["rc"] == 0


def test_a_second_worker_waits_while_another_is_alive_and_takes_over_when_it_is_gone(worker, capsys):
    rq = worker.rq
    hold_lease(rq, "worker", "worker")   # another worker, its lease renewed
    a = rq.add("ok", "a")
    worker.start()
    worker.wait_until("the message", lambda: "another worker is running" in capsys.readouterr().out)
    time.sleep(0.1)                      # several polls of the worker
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
    hold_lease(rq, "gpu", "run")         # a run outside the queue: the worker waits with its item
    rq.add("ok", "a")
    worker.start()
    worker.wait_until("the worker", lambda: rq.holder("worker") and rq.holder("worker")["holder_pid"] == os.getpid())
    con = queue_db(rq)
    con.execute("UPDATE lease SET expires_at = 0 WHERE resource = 'worker'")
    con.close()
    assert rq.Lease(rq.db_file(), "worker", "worker", pid=os.getppid()).take()
    calls = rq._spawn.calls
    a = rq.add("ok", "a")
    worker.thread.join(timeout=5)
    assert not worker.thread.is_alive()
    assert worker.item(a["id"])["state"] == "waiting" and rq._spawn.calls == calls   # the other worker runs it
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
    ids = [rq.add("ok", "a")["id"] for _ in range(3)]
    for iid, outcome in zip(ids, ("done", "failed", "interrupted")):
        set_item(rq, iid, state="running", pid=2**22 + iid, started_at=time.time() - 5, outcome=outcome)
    rq.pause()
    worker.start()
    # The worker records its pid before it reaps (in _start_next), so wait for the items, not for the pid.
    worker.wait_until("the worker to reap", lambda: all(worker.item(i)["state"] != "running" for i in ids))
    assert [worker.item(i)["state"] for i in ids] == ["done", "failed", "interrupted"]


# ---------- the real start, and `evalkit queue work` ----------

SPAWNED_CLI = f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
Path(os.environ["EVALKIT_ROOT"], "data", "spawned.json").write_text(json.dumps(
    {{"argv": sys.argv[1:], "cwd": os.getcwd(), "sid": os.getsid(0), "item": os.environ.get("EVALKIT_QUEUE_ITEM")}}))
print("worker output", flush=True)
"""


def test_the_queue_starts_its_worker_as_evalkit_queue_work_in_a_session_of_its_own(queue_root, tmp_path, monkeypatch):
    """It outlives whoever started it, logs to queue-worker.log, and once it ends it is no zombie of its starter (the
    dashboard lives on), which would count as alive and keep the worker lease held."""
    import json
    from evalkit import paths
    rq = queue_root
    script = tmp_path / "data" / "fake-cli"
    script.write_text(SPAWNED_CLI)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(rq, "EVALKIT", script)
    monkeypatch.setenv(rq.ITEM_ENV, "7")              # a starter that is itself an item's process
    pid = rq._spawn.real()
    out = tmp_path / "data" / "spawned.json"
    t = time.time()
    while not out.exists() or rq.alive(pid):
        assert time.time() - t < 10, "the worker did not end, or stayed a zombie"
        time.sleep(0.02)
    d = json.loads(out.read_text())
    assert d == {"argv": ["queue", "work"], "cwd": str(paths.CHECKOUT), "sid": pid, "item": None}
    assert d["sid"] != os.getsid(0)
    assert "worker output" in (rq.LOGDIR / "queue-worker.log").read_text()


def test_queue_work_runs_itself_again_when_the_code_changed(queue_root, monkeypatch):
    from evalkit import cli
    rq = queue_root
    execs = []
    monkeypatch.setattr(cli.os, "execv", lambda path, argv: execs.append((path, argv)))
    monkeypatch.setattr(rq, "work", lambda: None)
    cli.main(["queue", "work"])
    assert execs == []
    monkeypatch.setattr(rq, "work", lambda: rq.RESTART)
    cli.main(["queue", "work"])
    assert execs == [(str(rq.EVALKIT), [str(rq.EVALKIT), "queue", "work"])]


def test_queue_list_says_whether_a_worker_is_needed(queue_root, capsys):
    from evalkit import cli
    rq = queue_root
    cli.main(["queue", "list"])
    assert "worker: none; one starts by itself" in capsys.readouterr().out
    cli.main(["queue", "add", "-s", "ok", "-c", "a"])   # the worker it starts is a no-op here
    cli.main(["queue", "list"])
    assert "start it with `evalkit queue start`" in capsys.readouterr().out
    rq.pause()
    cli.main(["queue", "add", "-s", "ok", "-c", "o"])
    assert "paused: nothing starts until `evalkit queue resume`" in capsys.readouterr().out
