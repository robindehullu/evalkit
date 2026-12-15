"""Run management for the dashboard: the run queue (evalkit/runqueue.py). Every run goes through it.

GET  /api/queue                          queue, worker state, suites and configs to choose from
GET  /api/queue/preview?suite=&config=   how many answers a run would add (the to_run view) and how long they take
                                         (evalkit/estimate.py); nothing is started or written
POST /api/queue/{add,remove,move,cancel,retry,clear,pause,resume,start}   JSON body
     pause / resume with {"id": N} hold or continue one item; without an id they hold or release the whole queue

POSTs are checked in server.py (header, token, origin). The queue's rules are runqueue.py's; this file validates
the request body, asks the owners and caches the estimates."""
import sqlite3
import sys
import threading
import time
from pathlib import Path

import paths

sys.path.insert(0, str(paths.CODE))
from evalkit import estimate as est  # noqa: E402
from evalkit import runqueue as rq  # noqa: E402

from errors import BadRequest, HttpError, NotFound, is_busy  # noqa: E402

ROOT = paths.ROOT

RUNNING_TTL_S = 15   # a running item's estimate counts down with the clock; the others change only with the data


def sync_due(suite, config):
    """Whether a suite, task or config yaml has changed since the database last synced it, so that what the database
    says is still to run is out of date. Meant for the lifecycle work's check in evalkit (RECON follow-up 4.4): the
    integration calls it here and shows its answer next to the preview. None = not checked."""
    return None


def fingerprint(root, db):
    """What an estimate depends on besides its arguments: the database (its write-ahead log changes with every
    commit) and the config yamls (what a config can take). A tuple that changes when either does."""
    files = [Path(db), Path(f"{db}-wal"), Path(root) / "models.yaml", *sorted((Path(root) / "configs").rglob("*.yaml"))]
    out = []
    for f in files:
        try:
            st = f.stat()
        except OSError:
            continue
        out.append((str(f), st.st_mtime_ns, st.st_size))
    return tuple(out)


class PlanCache:
    """estimate.plan results, kept until the fingerprint changes (and, for a running item, for RUNNING_TTL_S)."""

    def __init__(self):
        self.entries, self.lock = {}, threading.Lock()

    def plan(self, con, fp, suite, config, *, busy_since=None, load=True):
        key = (suite, config, busy_since, load)
        with self.lock:
            hit = self.entries.get(key)
        if hit and hit[0] == fp and (busy_since is None or time.time() - hit[1] < RUNNING_TTL_S):
            return hit[2]
        try:
            p = est.plan(suite, config, con=con, busy_since=busy_since, load=load)
        except sqlite3.OperationalError as e:
            if not is_busy(e):
                raise
            return None   # the database is busy: the queue still shows, without an estimate
        with self.lock:
            self.entries = {k: v for k, v in self.entries.items() if v[0] == fp}   # drop what an older state made
            self.entries[key] = (fp, time.time(), p)
        return p


CACHE = PlanCache()


def check_names(suite, config, missing=NotFound):
    """missing: what an unknown name raises (NotFound for a URL, BadRequest for a name in a request body)."""
    if not suite or not config:
        raise BadRequest("suite and config are needed")
    if suite not in rq.names("suites"):
        raise missing(f"unknown suite {suite}")
    if config not in rq.names("configs"):
        raise missing(f"unknown config {config}")


def preview(con, suite, config):
    check_names(suite, config)
    p = est.plan(suite, config, con=con)
    return {"to_run": p["to_run"], "reused": p["reused"], "eta_s": p["eta_s"], "load_s": p["load_s"],
            "basis": p["basis"], "sync_due": sync_due(suite, config)}


def check_root(root):
    """The queue module (evalkit/runqueue.py) has a root of its own, the checkout it is in; the page shows the database
    of `root` (EVALKIT_ROOT). When they differ, the queue on the page would not be the one the database's runs go through:
    refuse rather than show or change another root's queue. (runqueue should resolve its root from EVALKIT_ROOT.)"""
    if Path(rq.ROOT).resolve() != Path(root).resolve():
        raise HttpError(500, f"the queue works on the root {rq.ROOT} but the dashboard on {root}: "
                             "start both with the same EVALKIT_ROOT")


def queue(con, fp, root):
    check_root(root)
    q = rq.read()
    cfgs = rq._configs()
    # the model load counts once per group of items on the same server (the runner keeps it loaded in between)
    prev = next((x["config"] for x in q["items"] if x["state"] == "running"), None)
    for x in q["items"]:
        if x["state"] == "running" and x.get("log"):
            try:
                x["tail"] = (rq.ROOT / x["log"]).read_text(errors="replace").splitlines()[-6:]
            except OSError:
                x["tail"] = []
        if x["state"] not in ("waiting", "paused", "running") or x.get("kind") == "explore":
            continue   # a study has no per-task estimate: the one it was queued with stays
        run = x["state"] == "running"
        same = prev is not None and (prev == x["config"] or rq.server_key(prev, cfgs) == rq.server_key(x["config"], cfgs))
        p = CACHE.plan(con, fp, x["suite"], x["config"], busy_since=est.busy_since(con, x["config"]) if run else None,
                       load=not run and not (x["state"] == "waiting" and same))
        if p:   # live counts: answers other runs made meanwhile are no longer to run
            x["estimate"] = {**(x.get("estimate") or {}), **{k: p[k] for k in ("to_run", "reused", "eta_s", "basis", "load_s")}}
        if x["state"] == "waiting":
            prev = x["config"]
    return {**q, "worker_alive": rq.worker_alive(q), "suites": rq.names("suites"), "configs": rq.names("configs"),
            "now": time.time()}


# the body of each POST: field -> (type, required)
INT, STR, BOOL = int, str, bool
BODIES = {"add": {"suite": (STR, True), "config": (STR, True), "reps": (INT, False), "notes": (STR, False),
                  "front": (BOOL, False)},
          "remove": {"id": (INT, True)}, "move": {"id": (INT, True), "step": (INT, True)},
          "cancel": {"id": (INT, True)}, "retry": {"id": (INT, True)}, "clear": {},
          "pause": {"id": (INT, False)}, "resume": {"id": (INT, False)}, "start": {}}


def check_body(action, body):
    """The body of a POST, checked against BODIES; a missing or mistyped field is a BadRequest."""
    if not isinstance(body, dict):
        raise BadRequest("the body must be a JSON object")
    for field, (kind, required) in BODIES[action].items():
        v = body.get(field)
        if v is None:
            if required:
                raise BadRequest(f"{field} is needed")
        elif not isinstance(v, kind) or (kind is INT and isinstance(v, bool)):
            raise BadRequest(f"{field} must be {'a number' if kind is INT else 'a string' if kind is STR else 'true or false'}")


def counts(con, suite, config):
    """Answers still to run and already there, saved with an item when it is added or resumed."""
    p = est.plan(suite, config, con=con, load=False)
    return {"to_run": p["to_run"], "reused": p["reused"]}


def post(con, path, body, root):
    """Do a queue action. What the queue refuses (runqueue raises ValueError: no such item, item is running ...) is a
    BadRequest with its message; anything else is a bug."""
    check_root(root)
    action = path.rsplit("/", 1)[-1]
    if action not in BODIES:
        raise NotFound(f"unknown action {action}")
    check_body(action, body)
    try:
        return act(con, action, body)
    except (BadRequest, NotFound):
        raise
    except ValueError as e:
        raise BadRequest(str(e)) from e


def act(con, action, body):
    if action == "add":
        check_names(body["suite"], body["config"], BadRequest)
        return rq.add(body["suite"], body["config"], body.get("reps") or None, body.get("notes"),
                      bool(body.get("front")), counts(con, body["suite"], body["config"]))
    if action in ("pause", "resume") and body.get("id") is None:
        return rq.set_paused(action == "pause")
    if action == "resume":
        x = rq._find(rq.read(), body["id"])
        return rq.resume(body["id"], None if x.get("kind") == "explore" else counts(con, x["suite"], x["config"]))
    if action == "start":
        return {"worker": rq.start_worker()}
    fn = {"remove": rq.remove, "cancel": rq.cancel, "retry": rq.retry, "pause": rq.pause}.get(action)
    if fn:
        return fn(body["id"])
    if action == "move":
        return rq.move(body["id"], body["step"])
    return rq.clear_finished()   # clear
