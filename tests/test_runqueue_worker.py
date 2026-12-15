"""What the queue worker does with an item as its `evalkit run` process starts, ends, is interrupted or holds.

The worker runs in a thread of the test, on a throwaway queue and root (the `queue_root` fixture), and starts a stand-in
for the evalkit command: a script that ends the way the suite's name says (ok, bad, held, slow). No model, no database."""
import os
import signal
import stat
import sys
import threading
import time

import pytest

FAKE_EVALKIT = f"""#!{sys.executable}
import signal, sys, time
from pathlib import Path
data = Path(__file__).parent
args = sys.argv[1:]
mode = args[args.index("-s") + 1] if "-s" in args else "ok"          # `explore STUDY` has no suite
if mode == "bad":
    sys.exit(1)
if mode == "held":
    signal.signal(signal.SIGINT, lambda *a: sys.exit(75))              # stopped by Ctrl-C: also "held"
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


class Stop(BaseException):
    """Raised inside the worker thread, between two of its polls, to end its loop."""


class Worker:
    def __init__(self, rq, root):
        self.rq, self.root = rq, root
        self.busy, self.stopping, self.thread = [], False, None
        script = root / "data" / "fake-evalkit"
        script.write_text(FAKE_EVALKIT)
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        rq.EVALKIT = script
        rq.other_runs = self.other_runs

    def other_runs(self):
        if self.stopping:
            raise Stop
        return self.busy

    def start(self):
        def target():
            try:
                self.rq.work(poll=0.05)
            except Stop:
                pass
        self.thread = threading.Thread(target=target, daemon=True)
        self.thread.start()
        return self

    def stop(self):
        self.stopping = True
        for x in self.rq.read()["items"]:           # a child that is still running would outlive the test
            if x["state"] == "running" and self.rq.alive(x.get("pid")):
                os.killpg(x["pid"], signal.SIGKILL)
        if self.thread:
            self.thread.join(timeout=15)

    def item(self, iid):
        return next(x for x in self.rq.read()["items"] if x["id"] == iid)

    def wait(self, iid, *states, limit=30):
        t = time.time()
        while self.item(iid)["state"] not in states:
            assert time.time() - t < limit, f"item {iid} is {self.item(iid)['state']}, not {states}"
            time.sleep(0.05)
        return self.item(iid)

    def wait_until(self, what, ok, limit=30):
        t = time.time()
        while not ok():
            assert time.time() - t < limit, f"timed out waiting for {what}"
            time.sleep(0.05)

    def log(self, iid):
        return (self.rq.LOGDIR / f"queue-item-{iid}.log").read_text()


@pytest.fixture
def worker(queue_root, tmp_path):
    saved = queue_root.EVALKIT, queue_root.other_runs
    w = Worker(queue_root, tmp_path)
    yield w
    w.stop()
    queue_root.EVALKIT, queue_root.other_runs = saved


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
    assert f"ok a\n$ {rq.EVALKIT} run -s ok -c a --keep-server --reps 3 --notes queue item {a['id']}: hello" in log


def test_a_study_runs_as_evalkit_explore(worker):
    rq = worker.rq
    st = rq.add_explore("grid")
    worker.start()
    worker.wait(st["id"], "done")
    assert f"$ {rq.EVALKIT} explore grid --notes queue item {st['id']}\n" in worker.log(st["id"])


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


def test_nothing_starts_while_a_run_outside_the_queue_uses_the_gpu(worker):
    rq = worker.rq
    worker.busy = ["123 /x/evalkit run -s core-skills -c a"]
    a = rq.add("ok", "a")
    worker.start()
    worker.wait_until("the worker to see the outside run",
                      lambda: rq.read()["worker"].get("status", "").startswith("waiting for a run started outside the queue"))
    assert "core-skills" in rq.read()["worker"]["status"]
    time.sleep(0.5)
    assert worker.item(a["id"])["state"] == "waiting"
    worker.busy = []
    worker.wait(a["id"], "done")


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
    worker.wait_until("its process", lambda: worker.item(a["id"]).get("pid"))
    rq.cancel(a["id"])                       # Ctrl-C ends the stand-in with the "held" code; the cancel flag decides
    x = worker.wait(a["id"], "cancelled")
    assert x["rc"] == 75 and "held_at" not in x


# ---------- start-up ----------

def test_an_item_left_running_by_a_crash_becomes_interrupted(worker):
    rq = worker.rq
    a, b = rq.add("ok", "a"), rq.add("ok", "a")
    with rq.locked() as q:
        q["items"][0].update(state="running", pid=2**22 + 1)
        q["items"][1].update(state="running", pid=2**22 + 2, pause=True)
    worker.start()
    worker.wait_until("the worker to start", lambda: worker.rq.read()["worker"].get("pid") == os.getpid())
    x, y = worker.item(a["id"]), worker.item(b["id"])
    assert x["state"] == "interrupted" and "finished" in x and "pid" not in x
    assert y["state"] == "paused" and "pause" not in y and "paused_at" in y


def test_an_interrupted_item_can_be_resumed_and_runs_again(worker):
    rq = worker.rq
    a = rq.add("ok", "a")
    with rq.locked() as q:
        q["items"][0].update(state="running", pid=2**22 + 1)
    worker.start()
    worker.wait(a["id"], "interrupted")
    rq.resume(a["id"])
    assert worker.wait(a["id"], "done")["rc"] == 0


def test_a_second_worker_does_not_start_while_another_is_alive(worker):
    rq = worker.rq
    with rq.locked() as q:
        q["worker"] = {"pid": os.getppid(), "seen": time.time(), "status": "idle"}   # another live process
    with pytest.raises(SystemExit, match="another worker is running"):
        rq.work(poll=0.05)


def test_a_worker_whose_heartbeat_stopped_is_replaced(worker):
    rq = worker.rq
    with rq.locked() as q:
        q["worker"] = {"pid": os.getppid(), "seen": time.time() - 120, "status": "running"}
    a = rq.add("ok", "a")
    worker.start()
    worker.wait(a["id"], "done")
