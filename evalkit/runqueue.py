"""Run queue: suite x config runs waiting their turn on the GPU, worked off one at a time.

The queue lives in data/run-queue.json (edited under a file lock, so the dashboard, the CLI and the
worker can all change it). One worker process runs the waiting items in order:

  .venv/bin/python -m evalkit.runqueue work          # usually in tmux session "evalkit-queue"
  .venv/bin/python -m evalkit.runqueue add -s core-skills -c flung-8b-bf16 [--front] [--reps N] [--notes ..]
  .venv/bin/python -m evalkit.runqueue add -e qwen4-35b-a3b      # an exploration study (evalkit/explore.py)
  .venv/bin/python -m evalkit.runqueue list | remove ID | cancel ID | pause [ID] | resume [ID]

Every run goes through this queue: there are no queue scripts any more. Each item runs
`evalkit run -s SUITE -c CONFIG --sync` with its output appended to data/logs/queue-item-<id>.log: `--sync` syncs
the database with the repo first when a sync is due (and before each suite of a collection), and the log shows it, so
a yaml edited while the item waited does not make the run refuse to start.

Pausing an item (pause ID) holds it: a waiting item is skipped, a running one gets Ctrl-C. evalkit then marks
that database run interrupted, stops the model server and keeps the answers it already has; only the answer
being generated at that moment is lost. Resuming (resume ID) puts the item back in line at its old place, and
its next run reuses those answers, so it continues where it stopped. Cancelling stops it for good the same way.
`pause` / `resume` without an ID hold the whole queue instead: the current suite finishes, nothing new starts.
A collection item stops before its next suite and goes back to waiting at its place; after `resume` it
continues from that suite, reusing the answers it has.
The worker still waits while an `evalkit run` started outside the queue is going, so two runs never share
the GPU.

Grouping by model (2026-12-14): items that need the same model server sit next to each other, so the model is
loaded once per group instead of once per item. Same server = same llama-server command for configs evalkit starts
itself (the Prelude thinking and no-thinking configs share one), same llama-swap URL and model otherwise.
  - `add` puts a new item right after the last waiting item with the same server, or straight after the running
    item if that one uses it; otherwise at the end. `--front` still means next, and is not jumped by grouping.
  - `regroup` sorts the waiting items into groups once, in order of each group's first item (paused items and
    the order inside a group stay as they are). Moving items by hand afterwards is respected.
  - The worker passes --keep-server, so a llama-server stays loaded from one item to the next when the next one
    has the same server command; any other next item stops it first, and the worker stops it as soon as it has
    nothing to start (queue empty or paused, or waiting for a run outside the queue). llama-swap keeps its own
    model loaded for 10 minutes, which covers a llama-swap group."""
import argparse
import contextlib
import fcntl
import json
import os
import signal
import subprocess
import sys
import time

from . import paths

ROOT = paths.root()   # the data and repo files; the code and its .venv are paths.CHECKOUT
QFILE = ROOT / "data" / "run-queue.json"
LOCK = ROOT / "data" / "run-queue.lock"
LOGDIR = ROOT / "data" / "logs"
EVALKIT = paths.CHECKOUT / ".venv" / "bin" / "evalkit"
TMUX = "evalkit-queue"
HELD_RC = 75   # `evalkit run` stopped between the suites of a collection because the queue was put on hold
FINISHED = ("done", "failed", "cancelled", "interrupted")  # "paused" is not finished: it can be resumed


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


def _configs():
    from . import configs
    return configs.load_all(ROOT)


def server_key(config, cfgs=None):
    """Items with the same key need the same model server: loading it once serves all of them."""
    ep = ((cfgs or _configs()).get(config) or {}).get("endpoint") or {}
    if ep.get("type") == "openai":
        return json.dumps(["openai", ep.get("url", "").rstrip("/"), ep.get("model")])
    return json.dumps(ep, sort_keys=True) if ep else config


def _grouped_pos(q, config):
    """Where a new item goes so it joins the items that need the same model server."""
    cfgs = _configs()
    key = server_key(config, cfgs)
    items = q["items"]
    for i in range(len(items) - 1, -1, -1):
        if items[i]["state"] == "waiting" and server_key(items[i]["config"], cfgs) == key:
            return i + 1
    run = next((x for x in items if x["state"] == "running"), None)
    if run and server_key(run["config"], cfgs) == key:   # its server is loaded now: go next, after any --front items
        return next((i for i, x in enumerate(items) if x["state"] == "waiting" and not x.get("front")), len(items))
    return len(items)


def regroup():
    """Sort the waiting items into same-server groups, in order of each group's first item. Paused and finished
    items keep their places, and so does the order inside each group. Returns the new order of waiting ids."""
    cfgs = _configs()
    with locked() as q:
        slots = [i for i, x in enumerate(q["items"]) if x["state"] == "waiting"]
        groups = {}
        for i in slots:
            x = q["items"][i]
            groups.setdefault(server_key(x["config"], cfgs), []).append(x)
        new = [x for g in groups.values() for x in g]
        for i, x in zip(slots, new):
            q["items"][i] = x
        return [x["id"] for x in new]


def add_explore(study, notes=None, front=False):
    """Queue an exploration study (explore/<study>.yaml). It shows as suite "explore", config = the study's name."""
    if study not in names("explore"):
        raise ValueError(f"unknown exploration study {study!r}")
    from . import configs, explore
    s = explore.load_all(ROOT)[study]
    n = explore.estimate_starts(s, configs.load_all(ROOT), ROOT)
    with locked() as q:
        it = {"id": q["next_id"], "kind": "explore", "study": study, "suite": "explore", "config": study, "reps": None,
              "notes": (notes or "").strip()[:200] or None, "state": "waiting", "added": time.time(),
              "estimate": {"eta_s": explore.eta_s(n), "basis": f"{n} server starts x ~4 min"}}
        q["next_id"] += 1
        first = next((i for i, x in enumerate(q["items"]) if x["state"] == "waiting"), len(q["items"]))
        q["items"].insert(first if front else len(q["items"]), it)
        if front:
            it["front"] = True
        return it


def add(suite, config, reps=None, notes=None, front=False, estimate=None):
    if suite not in names("suites"):
        raise ValueError(f"unknown suite {suite!r}")
    if config not in names("configs"):
        if (ROOT / "configs" / "archive" / f"{config}.yaml").exists():
            raise ValueError(f"config {config!r} is archived (configs/archive/): kept for reference only;"
                             " move it back to configs/ to run it again")
        raise ValueError(f"unknown config {config!r}")
    if reps is not None and not (1 <= int(reps) <= 20):
        raise ValueError("reps must be 1-20")
    with locked() as q:
        it = {"id": q["next_id"], "suite": suite, "config": config, "reps": int(reps) if reps else None,
              "notes": (notes or "").strip()[:200] or None, "state": "waiting", "added": time.time(), "estimate": estimate}
        q["next_id"] += 1
        if front:
            it["front"] = True
            first = next((i for i, x in enumerate(q["items"]) if x["state"] == "waiting"), len(q["items"]))
            q["items"].insert(first, it)
        else:
            q["items"].insert(_grouped_pos(q, config), it)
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


def _interrupt(iid, flag):
    """Ask the worker to stop a running item: set the flag the worker reads when the run exits, send Ctrl-C."""
    with locked() as q:
        x = _find(q, iid)
        x[flag] = True
        pid = x.get("pid")
    if alive(pid):
        os.kill(pid, signal.SIGINT)  # evalkit stops cleanly: run marked interrupted, model server stopped


def pause(iid):
    """Hold an item: a waiting one is skipped until resumed, a running one is stopped and keeps its answers."""
    with locked() as q:
        x = _find(q, iid)
        if x["state"] == "waiting":
            x.update(state="paused", paused_at=time.time())
            return
        if x["state"] != "running":
            raise ValueError(f"item is {x['state']}")
    _interrupt(iid, "pause")


def resume(iid, estimate=None):
    """Put a paused (or interrupted) item back in line at its old place; its next run reuses the answers it
    already has."""
    with locked() as q:
        x = _find(q, iid)
        if x["state"] not in ("paused", "interrupted"):
            raise ValueError(f"item is {x['state']}, not paused")
        x.update(state="waiting", resumed=time.time())
        x.pop("finished", None), x.pop("rc", None)
        if estimate:
            x["estimate"] = estimate
        return x


def cancel(iid):
    with locked() as q:
        x = _find(q, iid)
        if x["state"] in ("waiting", "paused"):
            x.update(state="cancelled", finished=time.time())
            return
        if x["state"] != "running":
            raise ValueError(f"item is {x['state']}")
    _interrupt(iid, "cancel")


def retry(iid):
    x = _find(read(), iid)
    if x.get("kind") == "explore":
        return add_explore(x["study"], x.get("notes"))
    return add(x["suite"], x["config"], x.get("reps"), x.get("notes"))


def clear_finished():
    with locked() as q:
        q["items"] = [x for x in q["items"] if x["state"] not in FINISHED]


def set_paused(p):
    with locked() as q:
        q["paused"] = bool(p)


def other_runs():
    """`evalkit run` processes started outside the queue (by hand): the worker waits for them."""
    out = subprocess.run(["pgrep", "-af", "evalkit (run|explore) "], capture_output=True, text=True).stdout.splitlines()
    return [l for l in out if "pgrep" not in l and (" -s " in l or ("evalkit explore " in l and "--report" not in l
                                                                    and "--dry-run" not in l))]


def worker_alive(q):
    w = q.get("worker") or {}
    return alive(w.get("pid")) and time.time() - w.get("seen", 0) < 30


def start_worker():
    """Start the worker in tmux session evalkit-queue (it outlives the dashboard)."""
    if worker_alive(read()):
        return "already running"
    py = paths.CHECKOUT / ".venv" / "bin" / "python"
    subprocess.run(["tmux", "new-session", "-d", "-s", TMUX, "-c", str(paths.CHECKOUT), "-e", f"EVALKIT_ROOT={ROOT}",
                    f"{py} -m evalkit.runqueue work"], check=True)
    return "started"


def _stop_kept():
    """Stop the model server the last item left running (evalkit run --keep-server), if any."""
    if (LOGDIR.parent / "kept-server.json").exists():
        from .runner import stop_kept
        try:
            stop_kept(LOGDIR.parent)
        except Exception as e:  # never let this take the worker down
            print(f"could not stop the kept server: {e}", flush=True)


def work(poll=3):
    me = os.getpid()
    with locked() as q:
        if worker_alive(q) and q["worker"]["pid"] != me:
            sys.exit(f"another worker is running (pid {q['worker']['pid']})")
        for x in q["items"]:  # left over from a crash or reboot
            if x["state"] == "running" and not alive(x.get("pid")):
                x.pop("pid", None)
                if x.pop("pause", None):
                    x.update(state="paused", paused_at=time.time())
                else:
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
                q["worker"]["status"] = ("waiting for a run started outside the queue: " + busy[0][:160]) if busy else "checking the GPU stays free"
                nxt = None
            else:
                q["worker"]["status"] = "idle" if not nxt else "running"
            if nxt:
                LOGDIR.mkdir(parents=True, exist_ok=True)
                log = LOGDIR / f"queue-item-{nxt['id']}.log"
                if nxt.get("kind") == "explore":
                    cmd = [str(EVALKIT), "explore", nxt["study"]]
                else:
                    cmd = [str(EVALKIT), "run", "-s", nxt["suite"], "-c", nxt["config"], "--keep-server", "--sync"]
                if nxt.get("reps"):
                    cmd += ["--reps", str(nxt["reps"])]
                cmd += ["--notes", f"queue item {nxt['id']}" + (f": {nxt['notes']}" if nxt.get("notes") else "")]
                lf = open(log, "a")  # a resumed item adds to the log of its earlier runs
                lf.write(f"=== {time.strftime('%F %T')} {nxt['suite']} {nxt['config']}"
                         f"{' (resumed)' if nxt.get('starts') else ''}\n$ {' '.join(cmd)}\n")
                lf.flush()
                p = subprocess.Popen(cmd, cwd=ROOT, stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                     start_new_session=True,
                                     env={**os.environ, "EVALKIT_ROOT": str(ROOT), "EVALKIT_QUEUE_FILE": str(QFILE)})
                nxt.update(state="running", started=time.time(), pid=p.pid, starts=nxt.get("starts", 0) + 1, log=str(log.relative_to(ROOT) if log.is_relative_to(ROOT) else log))
                print(f"{time.strftime('%T')} start #{nxt['id']} {nxt['suite']} {nxt['config']} (pid {p.pid})", flush=True)
        free_before = not busy
        if not nxt:
            _stop_kept()   # nothing to start: free the GPU
            time.sleep(poll)
            continue
        while p.poll() is None:  # keep the heartbeat fresh during long runs
            time.sleep(poll)
            with locked() as q:
                q["worker"].update(seen=time.time(), status="running")
        lf.close()
        with locked() as q:
            x = _find(q, nxt["id"])
            now = time.time()
            x["ran_s"] = x.get("ran_s", 0) + now - x["started"]
            x["rc"] = p.returncode
            if p.returncode == 0:
                x.update(state="done", finished=now)
            elif x.pop("pause", None) and not x.get("cancel"):
                x.update(state="paused", paused_at=now)
            elif p.returncode == HELD_RC and not x.get("cancel"):
                x.update(state="waiting", held_at=now)   # back in line at its place; continues when released
                x.pop("rc", None)
            else:
                x.update(state="cancelled" if x.get("cancel") else "failed", finished=now)
            x.pop("pid", None)
            print(f"{time.strftime('%T')} {x['state']} #{x['id']} rc={p.returncode}", flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m evalkit.runqueue", description=__doc__.split("\n")[0])
    sp = ap.add_subparsers(dest="cmd", required=True)
    a = sp.add_parser("add"); a.add_argument("-s", "--suite"); a.add_argument("-c", "--config")
    a.add_argument("-e", "--explore", help="queue an exploration study (explore/<name>.yaml) instead of a suite")
    a.add_argument("--reps", type=int); a.add_argument("--notes"); a.add_argument("--front", action="store_true")
    sp.add_parser("list"); sp.add_parser("work"); sp.add_parser("clear")
    sp.add_parser("regroup", help="put waiting items that need the same model server next to each other")
    for c in ("pause", "resume"):
        sp.add_parser(c, help=f"{c} item ID, or the whole queue without one").add_argument("id", type=int, nargs="?")
    for c in ("remove", "cancel", "retry"):
        sp.add_parser(c).add_argument("id", type=int)
    o = ap.parse_args(argv)
    if o.cmd == "add" and o.explore:
        print(add_explore(o.explore, o.notes, o.front))
    elif o.cmd == "add":
        if not (o.suite and o.config):
            ap.error("add needs -s SUITE and -c CONFIG, or -e STUDY")
        print(add(o.suite, o.config, o.reps, o.notes, o.front))
    elif o.cmd == "list":
        q = read()
        print(f"worker: {'running, ' + q['worker'].get('status', '') if worker_alive(q) else 'not running'}"
              f"{' (paused)' if q['paused'] else ''}")
        for x in q["items"]:
            print(f"#{x['id']:<4} {x['state']:<11} {x['suite']:<26} {x['config']}")
    elif o.cmd == "work":
        work()
    elif o.cmd in ("pause", "resume") and o.id is None:
        set_paused(o.cmd == "pause")
    elif o.cmd == "pause":
        pause(o.id)
    elif o.cmd == "resume":
        resume(o.id)
    elif o.cmd == "clear":
        clear_finished()
    elif o.cmd == "regroup":
        print("waiting, in run order:", " ".join(f"#{i}" for i in regroup()))
    else:
        {"remove": remove, "cancel": cancel, "retry": retry}[o.cmd](o.id)


if __name__ == "__main__":
    main()
