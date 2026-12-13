"""Run queue: suite x config runs waiting their turn on the GPU, worked off one at a time.

The queue lives in data/run-queue.json (edited under a file lock, so the dashboard, the CLI and the
worker can all change it). One worker process runs the waiting items in order:

  .venv/bin/python -m evalkit.runqueue work          # usually in tmux session "evalkit-queue"
  .venv/bin/python -m evalkit.runqueue add -s core-skills -c flung-8b-bf16 [--front] [--reps N] [--notes ..]
  .venv/bin/python -m evalkit.runqueue list | remove ID | cancel ID | pause | resume

Each item runs `evalkit run -s SUITE -c CONFIG` with its output in data/logs/queue-item-<id>.log.
Cancelling sends Ctrl-C to that run: evalkit marks the run interrupted, stops the model server and keeps
the answers it already has (a later run of the same suite and config reuses them).
The worker waits while another `evalkit run` is going (for example an old queue script), so two runs
never share the GPU."""
import argparse
import contextlib
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QFILE = ROOT / "data" / "run-queue.json"
LOCK = ROOT / "data" / "run-queue.lock"
LOGDIR = ROOT / "data" / "logs"
EVALKIT = ROOT / ".venv" / "bin" / "evalkit"
TMUX = "evalkit-queue"
FINISHED = ("done", "failed", "cancelled", "interrupted")


@contextlib.contextmanager
def locked():
    """Read the queue, let the caller change it, write it back; all under one lock."""
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCK, "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        q = json.loads(QFILE.read_text()) if QFILE.exists() else {}
        q.setdefault("items", []), q.setdefault("next_id", 1), q.setdefault("paused", False), q.setdefault("worker", {})
        yield q
        tmp = QFILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(q, indent=1))
        os.replace(tmp, QFILE)


def read():
    with locked() as q:
        return json.loads(json.dumps(q))


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (OSError, TypeError):
        return False


def names(kind):
    d = ROOT / kind
    return sorted(p.stem for p in d.glob("*.yaml"))


def add(suite, config, reps=None, notes=None, front=False, estimate=None):
    if suite not in names("suites"):
        raise ValueError(f"unknown suite {suite!r}")
    if config not in names("configs"):
        raise ValueError(f"unknown config {config!r}")
    if reps is not None and not (1 <= int(reps) <= 20):
        raise ValueError("reps must be 1-20")
    with locked() as q:
        it = {"id": q["next_id"], "suite": suite, "config": config, "reps": int(reps) if reps else None,
              "notes": (notes or "").strip()[:200] or None, "state": "waiting", "added": time.time(), "estimate": estimate}
        q["next_id"] += 1
        if front:
            first = next((i for i, x in enumerate(q["items"]) if x["state"] == "waiting"), len(q["items"]))
            q["items"].insert(first, it)
        else:
            q["items"].append(it)
        return it


def _find(q, iid):
    for x in q["items"]:
        if x["id"] == int(iid):
            return x
    raise ValueError(f"no queue item {iid}")


def remove(iid):
    with locked() as q:
        x = _find(q, iid)
        if x["state"] == "running":
            raise ValueError("item is running; cancel it instead")
        q["items"].remove(x)


def move(iid, step):
    """Move a waiting item up (-1) or down (+1) among the waiting items."""
    with locked() as q:
        x = _find(q, iid)
        w = [i for i, y in enumerate(q["items"]) if y["state"] == "waiting"]
        pos = q["items"].index(x)
        if pos not in w:
            raise ValueError("only waiting items can be moved")
        k = w.index(pos) + int(step)
        if 0 <= k < len(w):
            j = w[k]
            q["items"][pos], q["items"][j] = q["items"][j], q["items"][pos]


def cancel(iid):
    with locked() as q:
        x = _find(q, iid)
        if x["state"] == "waiting":
            x.update(state="cancelled", finished=time.time())
            return
        if x["state"] != "running":
            raise ValueError(f"item is {x['state']}")
        x["cancel"] = True
        pid = x.get("pid")
    if alive(pid):
        os.kill(pid, signal.SIGINT)  # evalkit stops cleanly: run marked interrupted, model server stopped


def retry(iid):
    x = _find(read(), iid)
    return add(x["suite"], x["config"], x.get("reps"), x.get("notes"))


def clear_finished():
    with locked() as q:
        q["items"] = [x for x in q["items"] if x["state"] not in FINISHED]


def set_paused(p):
    with locked() as q:
        q["paused"] = bool(p)


def other_runs():
    """Other users of the GPU: `evalkit run` processes and old queue scripts (data/queue-*.sh), which leave a
    short gap between their steps that must not be mistaken for a free GPU."""
    out = subprocess.run(["pgrep", "-af", "evalkit run |bash .*queue-.*[.]sh"], capture_output=True, text=True).stdout.splitlines()
    return [l for l in out if "pgrep" not in l and (" -s " in l or ".sh" in l)]


def worker_alive(q):
    w = q.get("worker") or {}
    return alive(w.get("pid")) and time.time() - w.get("seen", 0) < 30


def start_worker():
    """Start the worker in tmux session evalkit-queue (it outlives the dashboard)."""
    if worker_alive(read()):
        return "already running"
    py = ROOT / ".venv" / "bin" / "python"
    subprocess.run(["tmux", "new-session", "-d", "-s", TMUX, "-c", str(ROOT), f"{py} -m evalkit.runqueue work"], check=True)
    return "started"


def work(poll=3):
    me = os.getpid()
    with locked() as q:
        if worker_alive(q) and q["worker"]["pid"] != me:
            sys.exit(f"another worker is running (pid {q['worker']['pid']})")
        for x in q["items"]:  # left over from a crash or reboot
            if x["state"] == "running" and not alive(x.get("pid")):
                x.update(state="interrupted", finished=time.time())
        q["worker"] = {"pid": me, "seen": time.time(), "status": "idle"}
    print(f"queue worker {me} on {QFILE}", flush=True)
    free_before = False
    while True:
        with locked() as q:
            q["worker"].update(seen=time.time())
            nxt = next((x for x in q["items"] if x["state"] == "waiting"), None)
            busy = other_runs()
            if q["paused"]:
                q["worker"]["status"] = "paused"
                nxt = None
            elif nxt and (busy or not free_before):
                q["worker"]["status"] = ("waiting for another run to finish: " + busy[0][:160]) if busy else "checking the GPU stays free"
                nxt = None
            else:
                q["worker"]["status"] = "idle" if not nxt else "running"
            if nxt:
                LOGDIR.mkdir(parents=True, exist_ok=True)
                log = LOGDIR / f"queue-item-{nxt['id']}.log"
                cmd = [str(EVALKIT), "run", "-s", nxt["suite"], "-c", nxt["config"]]
                if nxt.get("reps"):
                    cmd += ["--reps", str(nxt["reps"])]
                cmd += ["--notes", f"queue item {nxt['id']}" + (f": {nxt['notes']}" if nxt.get("notes") else "")]
                lf = open(log, "w")
                lf.write(f"=== {time.strftime('%T')} {nxt['suite']} {nxt['config']}\n$ {' '.join(cmd)}\n")
                lf.flush()
                p = subprocess.Popen(cmd, cwd=ROOT, stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                     start_new_session=True)
                nxt.update(state="running", started=time.time(), pid=p.pid, log=str(log.relative_to(ROOT) if log.is_relative_to(ROOT) else log))
                print(f"{time.strftime('%T')} start #{nxt['id']} {nxt['suite']} {nxt['config']} (pid {p.pid})", flush=True)
        free_before = not busy
        if not nxt:
            time.sleep(poll)
            continue
        while p.poll() is None:  # keep the heartbeat fresh during long runs
            time.sleep(poll)
            with locked() as q:
                q["worker"].update(seen=time.time(), status="running")
        lf.close()
        with locked() as q:
            x = _find(q, nxt["id"])
            x.update(finished=time.time(), rc=p.returncode,
                     state="cancelled" if x.get("cancel") else "done" if p.returncode == 0 else "failed")
            print(f"{time.strftime('%T')} {x['state']} #{x['id']} rc={p.returncode}", flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m evalkit.runqueue", description=__doc__.split("\n")[0])
    sp = ap.add_subparsers(dest="cmd", required=True)
    a = sp.add_parser("add"); a.add_argument("-s", "--suite", required=True); a.add_argument("-c", "--config", required=True)
    a.add_argument("--reps", type=int); a.add_argument("--notes"); a.add_argument("--front", action="store_true")
    sp.add_parser("list"); sp.add_parser("work"); sp.add_parser("pause"); sp.add_parser("resume"); sp.add_parser("clear")
    for c in ("remove", "cancel", "retry"):
        sp.add_parser(c).add_argument("id", type=int)
    o = ap.parse_args(argv)
    if o.cmd == "add":
        print(add(o.suite, o.config, o.reps, o.notes, o.front))
    elif o.cmd == "list":
        q = read()
        print(f"worker: {'running, ' + q['worker'].get('status', '') if worker_alive(q) else 'not running'}"
              f"{' (paused)' if q['paused'] else ''}")
        for x in q["items"]:
            print(f"#{x['id']:<4} {x['state']:<11} {x['suite']:<26} {x['config']}")
    elif o.cmd == "work":
        work()
    elif o.cmd in ("pause", "resume"):
        set_paused(o.cmd == "pause")
    elif o.cmd == "clear":
        clear_finished()
    else:
        {"remove": remove, "cancel": cancel, "retry": retry}[o.cmd](o.id)


if __name__ == "__main__":
    main()
