"""Test of grouping by model server in the run queue, and of one server load per group.

Checks that `add` and `regroup` put items needing the same model server next to each other, that the worker keeps
a server evalkit started loaded from one item to the next (and across the suites of a collection), that another
server command stops it first, and that the worker stops it once the queue is empty.

Uses a throwaway queue and evalkit root (its own suites, configs and empty database) and stub servers from
tests/fake_server.py that evalkit starts itself (`command` endpoints on ports 5997/5998). llama-swap is pointed at
a closed port so the real one is never unloaded. No GPU, and the real database and queue are not touched:

  .venv/bin/python tools/selftest_queue_grouping.py"""
import json
import os
import socket
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["EVALKIT_LLAMA_SWAP"] = "http://127.0.0.1:9"  # never touch the real llama-swap (children inherit it)
from evalkit import runqueue as rq  # noqa: E402

d = Path(tempfile.mkdtemp(prefix="evalkit-grouping-test-"))
for n in ("tasks", "harnesses", "judging", "models.yaml", "pyproject.toml"):
    if (ROOT / n).exists():
        (d / n).symlink_to(ROOT / n)
for kind in ("suites", "configs"):
    (d / kind).mkdir()
    for f in (ROOT / kind).glob("*.yaml"):
        (d / kind / f.name).symlink_to(f)
pc = (ROOT / "suites" / "pipeline-check.yaml").read_text()
(d / "suites" / "pipeline-check-seed43.yaml").write_text(pc.replace("seed: 42", "seed: 43").replace("aka: smoke\n", ""))
(d / "suites" / "pipeline-pair.yaml").write_text(
    "description: test collection\ncollection: [pipeline-check, pipeline-check-seed43]\n")
stub = [sys.executable, str(ROOT / "tests" / "fake_server.py")]
for name, port, temp in (("stub-managed-a", 5998, 0.1), ("stub-managed-b", 5998, 0.7), ("stub-managed-other", 5997, 0.1)):
    (d / "configs" / f"{name}.yaml").write_text(json.dumps({
        "description": "test", "endpoint": {"type": "command", "command": stub, "port": port, "load_timeout": 60},
        "sampling": {"temperature": temp}}))
(d / "data").mkdir()
os.environ["EVALKIT_ROOT"] = str(d)
rq.ROOT, rq.QFILE, rq.LOCK, rq.LOGDIR = d, d / "q.json", d / "q.lock", d / "data" / "logs"
rq.other_runs = lambda: []  # ignore the real GPU users for this test

fails = []


def check(what, ok):
    print(("ok   " if ok else "FAIL ") + what, flush=True)
    if not ok:
        fails.append(what)


def order():
    return [x["id"] for x in rq.read()["items"] if x["state"] == "waiting"]


def item(i):
    return next(x for x in rq.read()["items"] if x["id"] == i)


def listening(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


A, B, O = "stub-managed-a", "stub-managed-b", "stub-managed-other"
check("configs with the same server command share a key, another port does not",
      rq.server_key(A) == rq.server_key(B) != rq.server_key(O))

# --- placement ---
a1 = rq.add("pipeline-check", A)["id"]
o1 = rq.add("pipeline-check", O)["id"]
b1 = rq.add("pipeline-check", B)["id"]
check(f"add puts a same-server item after its group (order {order()})", order() == [a1, b1, o1])
f1 = rq.add("pipeline-check", O, front=True)["id"]
check(f"--front still goes first (order {order()})", order() == [f1, a1, b1, o1])
rq.move(b1, +1)
check(f"a manual move is kept (order {order()})", order() == [f1, a1, o1, b1])
rq.regroup()
check(f"regroup puts groups together, in order of first appearance (order {order()})", order() == [f1, o1, a1, b1])
for i in order():
    rq.cancel(i)
rq.clear_finished()

# --- worker: one load per group ---
i1 = rq.add("pipeline-pair", A)["id"]          # a collection: two suites, one server
i2 = rq.add("pipeline-check", B, reps=2)["id"]  # same server command: takes the kept server over
i3 = rq.add("pipeline-check", O)["id"]          # another server: the kept one is stopped first
import threading  # noqa: E402
threading.Thread(target=rq.work, kwargs={"poll": 1}, daemon=True).start()
t = time.time()
while any(item(i)["state"] not in rq.FINISHED for i in (i1, i2, i3)) and time.time() - t < 180:
    time.sleep(.5)
states = [item(i)["state"] for i in (i1, i2, i3)]
check(f"all three items finish (states {states})", states == ["done"] * 3)
logs = {i: (d / "data" / "logs" / f"queue-item-{i}.log").read_text() for i in (i1, i2, i3)}
starts = sorted(p.name for p in (d / "data" / "logs").glob("server-*.log"))
check(f"one server start per group, not per suite or item (server logs: {starts})",
      len(list((d / "data" / "logs").glob(f"server-{A}-*.log"))) == 1
      and not list((d / "data" / "logs").glob(f"server-{B}-*.log"))
      and len(list((d / "data" / "logs").glob(f"server-{O}-*.log"))) == 1)
check("the collection's second suite reuses the server", logs[i1].count("no reload") == 1)
check("the next item with the same server command reuses it", "no reload" in logs[i2])
check("a different server stops the kept one first", "stopping the server kept" in logs[i3])
c = sqlite3.connect(d / "data" / "evalkit.sqlite")
loads = [r[0] for r in c.execute("SELECT load_s FROM run ORDER BY id")]
check(f"runs that reused a server record load_s 0 ({loads})", len(loads) == 4 and loads.count(0.0) == 2)
t = time.time()
while (listening(5997) or (d / "data" / "kept-server.json").exists()) and time.time() - t < 20:
    time.sleep(.5)
check("with the queue empty the worker stops the kept server",
      not listening(5997) and not listening(5998) and not (d / "data" / "kept-server.json").exists())

# --- a paused run stops its server instead of keeping it ---
os.environ["FAKE_SERVER_DELAY"] = "0.3"   # the stub server inherits it: 30 answers take ~10 s
i4 = rq.add("pipeline-check", A, reps=10)["id"]
t = time.time()
while item(i4)["state"] != "running" and time.time() - t < 30:
    time.sleep(.3)
time.sleep(6)
rq.pause(i4)
t = time.time()
while item(i4)["state"] == "running" and time.time() - t < 60:
    time.sleep(.3)
time.sleep(2)
check(f"a paused run stops its server (state {item(i4)['state']})", item(i4)["state"] == "paused"
      and not listening(5998) and not (d / "data" / "kept-server.json").exists())

# --- holding the queue stops a collection between its suites ---
i5 = rq.add("pipeline-pair", A, reps=8)["id"]   # 24 answers per suite at 0.3 s
t = time.time()
while item(i5)["state"] != "running" and time.time() - t < 30:
    time.sleep(.3)
time.sleep(3)
rq.set_paused(True)
t = time.time()
while item(i5)["state"] == "running" and time.time() - t < 90:
    time.sleep(.3)
log5 = (d / "data" / "logs" / f"queue-item-{i5}.log").read_text()
check(f"on hold, a collection stops before its next suite and waits at its place (state {item(i5)['state']})",
      item(i5)["state"] == "waiting" and "stopping before pipeline-check-seed43" in log5
      and "suite pipeline-check-seed43:" not in log5)
time.sleep(3)
check("while on hold nothing starts and the kept server is stopped",
      item(i5)["state"] == "waiting" and not listening(5998) and not (d / "data" / "kept-server.json").exists())
rq.set_paused(False)
t = time.time()
while item(i5)["state"] not in rq.FINISHED and time.time() - t < 90:
    time.sleep(.3)
log5 = (d / "data" / "logs" / f"queue-item-{i5}.log").read_text()
check(f"released, it continues with the next suite and reuses the first (state {item(i5)['state']})",
      item(i5)["state"] == "done" and "(resumed)" in log5 and "24 reused, 0 to run" in log5)

print("all passed" if not fails else f"{len(fails)} failed; files in {d}")
sys.exit(1 if fails else 0)
