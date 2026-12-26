"""Run management for the dashboard: the run queue (evalkit/runqueue.py). Every run goes through it.

GET  /api/queue                          queue, worker state, suites and configs to choose from
GET  /api/queue/preview?suite=&config=   how many answers a run would add (the to_run view) and how long they take
                                         (evalkit/estimate.py); nothing is started or written
POST /api/queue/{add,add_hold,poweroff,move,cancel,retry,pause,resume,start,hold,release,stop}   JSON body
     add_hold {"after": N, "notes"} puts a hold right after an item; poweroff {"id": N, "password"} lets that hold
     power the machine off. The sudo password goes from the body to sudo (evalkit/poweroff.py) and nowhere else: no
     log, error or answer holds it
     pause / resume {"id": N} hold or continue one item. The queue-wide actions are named (runqueue.py's docstring):
     hold (nothing new starts; the running item finishes), release (ends the hold) and stop
     (hold, and pause the running item now; the result is the item's id, or null when none was running)

POSTs are checked in server.py (header, token, origin). The queue's rules are runqueue.py's; this file validates
the request body, asks the owners and caches the estimates."""
import sqlite3
import threading
import time
from pathlib import Path

from evalkit import configs  # noqa: E402
from evalkit import poweroff  # noqa: E402
from evalkit import estimate as est  # noqa: E402
from evalkit import sync  # noqa: E402
from evalkit import runqueue as rq  # noqa: E402

from .errors import BadRequest, HttpError, NotFound, is_busy

RUNNING_TTL_S = 15   # a running item's estimate counts down with the clock; the others change only with the data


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
    try:
        configs.runnable(rq.ROOT, config)
    except configs.CannotRun as e:
        raise missing(str(e))


def preview(con, suite, config, root):
    check_names(suite, config)
    p = est.plan(suite, config, con=con)
    return {"to_run": p["to_run"], "reused": p["reused"], "eta_s": p["eta_s"], "load_s": p["load_s"],
            "basis": p["basis"], "sync_due": sync.due(con, root)}


def gpu(con):
    """Who holds the GPU now, from the lease (runqueue.holder), or None when it is free: what it is held for, the queue
    item, run, study run or parallel run, the process, since when, and `text`, the sentence runqueue.describe makes of it."""
    h = rq.holder("gpu", con=con)
    if not h:
        return None
    return {**{k: h[k] for k in ("purpose", "queue_item_id", "run_id", "explore_run_id",
                               "parallel_run_id", "holder_pid", "acquired_at")},
            "text": rq.describe(h)}


def queue(con, fp, root):
    q = rq.read()
    cfgs = rq._configs()
    # the model load counts once per group of items on the same server (the runner keeps it loaded in between)
    prev = next((x["config"] for x in q["items"] if x["state"] == "running"), None)
    for x in q["items"]:
        if x["state"] not in ("waiting", "paused", "running") or not is_suite_run(x):
            continue   # no per-task estimate: a study or parallel test keeps the one it was queued with
        run = x["state"] == "running"
        same = prev is not None and (prev == x["config"] or rq.server_key(prev, cfgs) == rq.server_key(x["config"], cfgs))
        p = CACHE.plan(con, fp, x["suite"], x["config"], busy_since=est.busy_since(con, x["config"]) if run else None,
                       load=not run and not (x["state"] == "waiting" and same))
        if p:   # live counts: answers other runs made meanwhile are no longer to run
            x["estimate"] = {**(x.get("estimate") or {}), **{k: p[k] for k in ("to_run", "reused", "eta_s", "basis", "load_s")}}
        if x["state"] == "waiting":
            prev = x["config"]
    return {**q, "worker_alive": rq.worker_alive(q), "gpu": gpu(con), "suites": rq.names("suites"), "configs": rq.names("configs"),
            "now": time.time()}


# the body of each POST: field -> (type, required)
INT, STR, BOOL = int, str, bool
BODIES = {"add": {"suite": (STR, True), "config": (STR, True), "reps": (INT, False), "notes": (STR, False),
                  "front": (BOOL, False)},
          "add_hold": {"after": (INT, True), "notes": (STR, False)},
          "poweroff": {"id": (INT, True), "password": (STR, True)},
          "move": {"id": (INT, True), "step": (INT, True)},
          "cancel": {"id": (INT, True)}, "retry": {"id": (INT, True)},
          "pause": {"id": (INT, True)}, "resume": {"id": (INT, True)}, "start": {}, "hold": {}, "release": {},
          "stop": {}}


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


def is_suite_run(item):
    """Whether a queue item (runqueue.shape) runs a suite on a config: a study, a parallel test and a hold have a
    `kind`."""
    return "kind" not in item


def counts(con, suite, config):
    """Answers still to run and already there, saved with an item when it is added or resumed."""
    p = est.plan(suite, config, con=con, load=False)
    return {"to_run": p["to_run"], "reused": p["reused"]}


def post(con, path, body, root):
    """Do a queue action. What the queue refuses (runqueue raises ValueError: no such item, item is running ...) is a
    BadRequest with its message; anything else is a bug."""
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
    if action == "add_hold":
        return rq.add_hold(body.get("notes"), after=body["after"])
    if action == "poweroff":
        try:
            return rq.authorize_poweroff(body["id"], body["password"])
        except poweroff.NotAuthorized as e:
            raise HttpError(403, str(e)) from None   # not 401: that is the token's
    if action in ("hold", "release"):
        return {"hold": rq.hold, "release": rq.release}[action]()
    if action == "stop":
        return rq.stop()
    if action == "resume":
        x = rq._find(rq.read(), body["id"])
        return rq.resume(body["id"], counts(con, x["suite"], x["config"]) if is_suite_run(x) else None)
    if action == "start":
        return {"worker": rq.start_worker()}
    fn = {"cancel": rq.cancel, "retry": rq.retry, "pause": rq.pause}.get(action)
    if fn:
        return fn(body["id"])
    if action == "move":
        return rq.move(body["id"], body["step"])
    raise NotFound(f"unknown action {action}")
