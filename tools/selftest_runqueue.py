"""Run-path test of evalkit.runqueue: finish, pause and resume a running item, hold a waiting one, cancel.

Uses a throwaway queue file and a throwaway evalkit root (EVALKIT_ROOT: links to tasks, suites and configs, its own
empty data/evalkit.sqlite) and serves the stub config from tests/fake_server.py, slowed down so a run can be
paused mid-way. No GPU, and the real database is not touched. Takes about a minute:

  .venv/bin/python tools/selftest_runqueue.py"""
import os
import sqlite3
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from evalkit import runqueue as rq  # noqa: E402

d = Path(tempfile.mkdtemp(prefix="evalkit-queue-test-"))
for n in ("tasks", "suites", "configs", "harnesses", "judging", "models.yaml", "pyproject.toml"):
    if (ROOT / n).exists():
        (d / n).symlink_to(ROOT / n)
(d / "data").mkdir()
os.environ["EVALKIT_ROOT"] = str(d)  # the worker's `evalkit run` children inherit it
rq.QFILE, rq.LOCK, rq.LOGDIR = d / "q.json", d / "q.lock", d / "data" / "logs"
rq.other_runs = lambda: []  # ignore the real GPU users for this test

# the stub server on its usual port, each answer taking 0.4 s
src = (ROOT / "tests" / "fake_server.py").read_text().rsplit("\nHTTPServer(", 1)[0]
ns = {}
exec(compile(src, "fake_server.py", "exec"), ns)
slow_post = ns["H"].do_POST
ns["H"].do_POST = lambda self: (time.sleep(.4), slow_post(self))
srv = ThreadingHTTPServer(("127.0.0.1", 5999), ns["H"])
srv.handle_error = lambda *a: None  # a paused run drops the answer in flight: a broken pipe here is expected
threading.Thread(target=srv.serve_forever, daemon=True).start()

fails = []


def check(what, ok):
    print(("ok   " if ok else "FAIL ") + what, flush=True)
    if not ok:
        fails.append(what)


def item(i):
    return next(x for x in rq.read()["items"] if x["id"] == i)


def wait_for(i, states, limit=120):
    t = time.time()
    while item(i)["state"] not in states and time.time() - t < limit:
        time.sleep(.3)
    return item(i)


def answers():
    c = sqlite3.connect(d / "data" / "evalkit.sqlite")
    return c.execute("SELECT count(*) FROM sample WHERE status='ok'").fetchone()[0]


S, C = "pipeline-check", "stub-server-for-tests"
a = rq.add(S, C, reps=10, notes="selftest pause")      # 30 answers, ~12 s
b = rq.add(S, C, reps=2, notes="selftest held")
rq.pause(b["id"])
check("a waiting item can be paused", item(b["id"])["state"] == "paused")
threading.Thread(target=rq.work, kwargs={"poll": 1}, daemon=True).start()

wait_for(a["id"], ("running",))
time.sleep(5)
rq.pause(a["id"])
x = wait_for(a["id"], ("paused", "done", "failed", "cancelled"))
n1 = answers()
check(f"a running item pauses (state {x['state']}, {n1} of 30 answers kept)", x["state"] == "paused" and 0 < n1 < 30)
time.sleep(4)
check("the worker skips paused items", item(b["id"])["state"] == "paused" and item(a["id"])["state"] == "paused")

rq.resume(a["id"])
x = wait_for(a["id"], ("done", "failed", "cancelled"))
log = (d / "data" / "logs" / f"queue-item-{a['id']}.log").read_text()
check(f"the resumed item finishes (state {x['state']}, part {x.get('starts')})", x["state"] == "done" and x.get("starts") == 2)
check(f"it reused the paused run's answers ({n1} reused) and has all 30", f"{n1} reused" in log and answers() == 30)
check("its log holds both parts", log.count("=== ") == 2 and "(resumed)" in log)

check("a paused item is not resumed by itself", item(b["id"])["state"] == "paused")
rq.cancel(b["id"])
check("a paused item can be cancelled", item(b["id"])["state"] == "cancelled")
try:
    rq.resume(b["id"])
    check("a cancelled item cannot be resumed", False)
except ValueError:
    check("a cancelled item cannot be resumed", True)

srv.shutdown()
print("all passed" if not fails else f"{len(fails)} failed; files in {d}")
sys.exit(1 if fails else 0)
