"""Run queue and the GPU lease: one process at a time runs models, and the queue worker works off the items in order.

Everything lives in the database (schema 9, SCHEMA.md "The queue and the GPU"): the items in `queue_item`, the hold in
`queue_control`, who holds the GPU and who is the worker in `lease`, the model server a run left loaded in
`kept_server` (evalkit/runner.py). The dashboard, the command line and the worker all change it, each in its own short
write transaction. The commands (`evalkit queue ...`, evalkit/cli.py):

  evalkit queue work                                  # the worker, usually in tmux session "evalkit-queue"
  evalkit queue start                                 # start the worker there
  evalkit queue add -s core-skills -c flung-8b-bf16 [--front] [--reps N] [--notes ..]
  evalkit queue add -e qwen4-35b-a3b                  # a study (explore/<name>.yaml)
  evalkit queue list | remove ID | cancel ID | retry ID | pause ID | resume ID | move ID -1|+1 | regroup | clear
  evalkit queue hold | stop | release                 # the whole queue

The GPU lease. A process that runs models (`evalkit run`, `evalkit explore`, the survey) holds the `gpu` lease and
renews it every RENEW_S seconds; one that is not renewed expires after LEASE_S. Taking it is one conditional write, so
two holders can't exist. A direct `evalkit run` takes it or refuses (GpuBusy, which names the holder). The worker
reserves it for the item it starts, and the item's process takes it over (it finds its item in EVALKIT_QUEUE_ITEM).
The worker waits while someone else holds it. The worker itself holds the `worker` lease: a second worker refuses to
start. A run is live while its row says running and the lease is held for it (`fact_run.live`); a run that crashed
keeps status running in its row, and shows as not live once its lease has expired.

Each item runs `evalkit run -s SUITE -c CONFIG --keep-server --sync` (a study: `evalkit explore STUDY`), its output
appended to data/logs/queue-item-<id>.log. `--sync` syncs the database with the repo first when a sync is due (and
before each suite of a collection), so a yaml edited while the item waited does not make the run refuse to start.
The run records its item in `run.queue_item_id` (a study: `explore_run.queue_item_id`).

Pausing an item (pause ID) holds it: a waiting one is skipped, a running one gets Ctrl-C. evalkit then marks that
database run interrupted, stops the model server and keeps the answers it already has; only the answer being
generated at that moment is lost. Resuming (resume ID) puts the item back in line at its old place, and its next run
reuses those answers, so it continues where it stopped. Cancelling stops it for good the same way.
The two queue-wide actions:
  hold     the running item stops at its next clean boundary (between the suites of a collection, between the
           candidates of a study; a plain suite finishes) and nothing new starts. An item stopped by the hold exits
           with HELD_RC and goes back to waiting at its place; it continues from there, reusing its answers.
  stop     hold, and pause the running item now (Ctrl-C; its answers are kept and resume continues it).
  release  ends the hold.

Grouping by model: items that need the same model server sit next to each other, so the model is loaded once per
group instead of once per item. Same server = same llama-server command for configs evalkit starts itself (the
Prelude thinking and no-thinking configs share one), same llama-swap URL and model otherwise.
  - `add` puts a new item right after the last waiting item with the same server, or straight after the running
    item if that one uses it; otherwise at the end. `--front` still means next, and is not jumped by grouping.
  - `regroup` sorts the waiting items into groups once, in order of each group's first item (paused items and
    the order inside a group stay as they are). Moving items by hand afterwards is respected.
  - The worker passes --keep-server, so a llama-server stays loaded from one item to the next when the next one
    has the same server command; any other next item stops it first, and the worker stops it as soon as it has
    nothing to start and nobody holds the GPU. llama-swap keeps its own model loaded for 10 minutes, which covers a
    llama-swap group."""
import contextlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import db, paths

ROOT = paths.root()   # the data and repo files; the code and its .venv are paths.CHECKOUT
LOGDIR = ROOT / "data" / "logs"
EVALKIT = paths.CHECKOUT / ".venv" / "bin" / "evalkit"
TMUX = "evalkit-queue"
HELD_RC = 75   # `evalkit run` / `evalkit explore` stopped at a boundary because the queue was put on hold
FINISHED = ("done", "failed", "cancelled", "interrupted")  # "paused" is not finished: it can be resumed
ITEM_ENV = "EVALKIT_QUEUE_ITEM"   # set by the worker for the process of the item it starts: the item's id
LEASE_S = 30.0   # a lease not renewed for this long is free
RENEW_S = 5.0    # how often a holder renews its lease
# The queue's files before schema 9. Nothing reads or writes them (migration step 9 copies the old queue file, which
# it finds next to the database); tests/test_dashboard_http.py still sets these names.
QFILE = ROOT / "data" / "run-queue.json"
LOCK = ROOT / "data" / "run-queue.lock"
PURPOSES = {"queue_item": "reserved by the queue worker for queue item {queue_item_id}",
            "run": "evalkit run", "study": "evalkit explore", "survey": "evalkit explore --survey", "worker": "the queue worker"}


class GpuBusy(RuntimeError):
    """Another process holds the GPU lease."""

    def __init__(self, holder: dict):
        self.holder = holder
        super().__init__(f"the GPU is in use: {describe(holder)}. Queue the run instead (`evalkit queue add`), or wait"
                         " until it is free")


def describe(h: dict) -> str:
    """Who holds a lease, for people: what for, which item, run or study, which process, since when."""
    what = PURPOSES[h["purpose"]].format(**h)
    if h["purpose"] != "queue_item" and h.get("queue_item_id") is not None:
        what += f" of queue item {h['queue_item_id']}"
    if h.get("run_id") is not None:
        what += f", run {h['run_id']}"
    if h.get("explore_run_id") is not None:
        what += f", study run {h['explore_run_id']}"
    return f"{what} (pid {h['holder_pid']}, since {time.strftime('%F %T', time.localtime(h['acquired_at']))})"


def live_sql(lease: str) -> str:
    """SQL: the lease row `lease` is held (not expired). The views, the estimate and the migrations use this rule."""
    return f"{lease}.expires_at > unixepoch('subsec')"


# ---------- the database ----------

def db_file() -> Path:
    return ROOT / "data" / "evalkit.sqlite"


def connect(path=None) -> sqlite3.Connection:
    """A write connection of its own (autocommit; _tx opens a transaction), to a database at this code's schema. The
    queue functions open one per call, so callers with a read-only connection (the dashboard) can use them."""
    from . import migrations
    path = Path(path or db_file())
    if not path.exists():
        raise db.SchemaMismatch(path, 0, migrations.LATEST)
    con = sqlite3.connect(path, timeout=60, isolation_level=None)
    con.row_factory = sqlite3.Row
    have = db.schema_version(con)
    if have != migrations.LATEST:
        con.close()
        raise db.SchemaMismatch(path, have, migrations.LATEST)
    return con


@contextlib.contextmanager
def _tx(path=None):
    """A connection inside one write transaction (BEGIN IMMEDIATE): read, decide and write without anyone between."""
    con = connect(path)
    try:
        con.execute("BEGIN IMMEDIATE")
        try:
            yield con
        except BaseException:
            con.execute("ROLLBACK")
            raise
        con.execute("COMMIT")
    finally:
        con.close()


# ---------- the lease ----------

def holder(resource="gpu", path=None, con=None) -> dict | None:
    """The live lease on a resource (`gpu`, `worker`), or None when it is free."""
    c = con or connect(path)
    try:
        r = c.execute(f"SELECT * FROM lease l WHERE resource = ? AND {live_sql('l')}", (resource,)).fetchone()
        return dict(r) if r else None
    finally:
        if con is None:
            c.close()


class Lease:
    """One process's lease on a resource. take() is one conditional write: it succeeds when the resource is free, its
    lease expired, or (for an item's process, `takeover`) the worker reserved it for that queue item."""

    def __init__(self, path, resource, purpose, *, queue_item_id=None, pid=None):
        self.path, self.resource, self.purpose = Path(path), resource, purpose
        self.queue_item_id, self.pid = queue_item_id, pid or os.getpid()
        self.acquired = None
        self._stop, self._thread, self.lost = threading.Event(), None, False
        self._renewed = 0.0

    def take(self, takeover=None) -> bool:
        now = time.time()
        con = connect(self.path)
        try:
            cur = con.execute(
                "INSERT INTO lease (resource, holder_pid, purpose, queue_item_id, run_id, explore_run_id, acquired_at,"
                " renewed_at, expires_at) VALUES (?, ?, ?, ?, NULL, NULL, ?, ?, ?)"
                " ON CONFLICT(resource) DO UPDATE SET holder_pid = excluded.holder_pid, purpose = excluded.purpose,"
                " queue_item_id = excluded.queue_item_id, run_id = NULL, explore_run_id = NULL,"
                " acquired_at = excluded.acquired_at, renewed_at = excluded.renewed_at, expires_at = excluded.expires_at"
                " WHERE lease.expires_at <= ? OR (? IS NOT NULL AND lease.queue_item_id = ? AND lease.purpose = 'queue_item')",
                (self.resource, self.pid, self.purpose, self.queue_item_id, now, now, now + LEASE_S, now,
                 takeover, takeover))
            if cur.rowcount != 1:
                return False
            self.acquired, self._renewed = now, now
            return True
        finally:
            con.close()

    def _where(self):
        return "resource = ? AND holder_pid = ? AND acquired_at = ?", (self.resource, self.pid, self.acquired)

    def renew(self, con=None, every=0.0) -> bool:
        """Push the expiry LEASE_S ahead (at most once per `every` seconds). False when the lease is no longer ours."""
        now = time.time()
        if now - self._renewed < every:
            return True
        w, args = self._where()
        c = con or connect(self.path)
        try:
            held = c.execute(f"UPDATE lease SET renewed_at = ?, expires_at = ? WHERE {w}",
                             (now, now + LEASE_S, *args)).rowcount == 1
        finally:
            if con is None:
                c.close()
        self._renewed = now
        return held

    def attach(self, run_id=None, explore_run_id=None):
        """Note the run (or study run) the lease is held for now: its row is live while the lease is."""
        w, args = self._where()
        con = connect(self.path)
        try:
            con.execute(f"UPDATE lease SET run_id = ?, explore_run_id = ? WHERE {w}", (run_id, explore_run_id, *args))
        finally:
            con.close()

    def release(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=RENEW_S + 60)
        if self.acquired is None:
            return
        w, args = self._where()
        con = connect(self.path)
        try:
            con.execute(f"DELETE FROM lease WHERE {w}", args)
        finally:
            con.close()
        self.acquired = None

    def keep_renewed(self):
        """Renew the lease every RENEW_S seconds from a thread of this process until release()."""
        def loop():
            con = connect(self.path)
            try:
                while not self._stop.wait(RENEW_S):
                    try:
                        held = self.renew(con)
                    except sqlite3.OperationalError as e:   # the database stayed busy past the timeout: try again
                        print(f"could not renew the {self.resource} lease: {e}", flush=True)
                        continue
                    if not held:
                        self.lost = True
                        print(f"lost the {self.resource} lease: it was not renewed in time and another process took"
                              " it", flush=True)
                        return
            finally:
                con.close()
        self._thread = threading.Thread(target=loop, daemon=True, name=f"lease-{self.resource}")
        self._thread.start()
        return self


@contextlib.contextmanager
def gpu_lease(path, purpose, queue_item_id=None):
    """Hold the GPU lease for this process while the block runs, renewed from a thread; GpuBusy when someone else
    holds it. A queue item's process (queue_item_id) takes over what the worker reserved for its item."""
    lease = Lease(path, "gpu", purpose, queue_item_id=queue_item_id)
    while not lease.take(takeover=queue_item_id):
        h = holder("gpu", path)
        if h:
            raise GpuBusy(h)
        # it expired between the two reads: try again
    lease.keep_renewed()
    try:
        yield lease
    finally:
        lease.release()


def queue_item_env() -> int | None:
    """The queue item this process runs for (set by the worker), or None for a run started by hand."""
    v = os.environ.get(ITEM_ENV)
    return int(v) if v else None


def on_hold(path=None) -> bool:
    """Is the queue on hold? Read by the worker, and by an item's process at each boundary."""
    con = connect(path)
    try:
        r = con.execute("SELECT on_hold FROM queue_control WHERE id = 1").fetchone()
        return bool(r and r[0])
    finally:
        con.close()


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (OSError, TypeError):
        return False


# ---------- the items ----------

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


def _key(x, cfgs):
    return server_key(x["config"], cfgs) if x["kind"] == "suite_run" else json.dumps(["study", x["study"]])


def _line(con):
    """The items on the list, in their order."""
    return [dict(r) for r in con.execute("SELECT * FROM queue_item WHERE removed_at IS NULL ORDER BY position, id")]


def _place(con, items):
    """Write the order of `items` (the whole list) as their positions."""
    for i, x in enumerate(items):
        if x["position"] != i:
            con.execute("UPDATE queue_item SET position = ? WHERE id = ?", (i, x["id"]))
            x["position"] = i


def _row(con, iid):
    try:
        iid = int(iid)
    except (TypeError, ValueError):
        raise ValueError(f"no queue item {iid}") from None
    r = con.execute("SELECT * FROM queue_item WHERE id = ? AND removed_at IS NULL", (iid,)).fetchone()
    if not r:
        raise ValueError(f"no queue item {iid}")
    return dict(r)


def shape(r) -> dict:
    """An item the way read() gives it (the dashboard's shape): a study shows as kind "explore" with suite "explore"
    and its name as config; keys of what has not happened are left out."""
    x = {"id": r["id"], "state": r["state"], "suite": r["suite"], "config": r["config"], "reps": r["reps"],
         "notes": r["notes"], "added": r["added_at"], "estimate": json.loads(r["estimate"]) if r["estimate"] else None}
    if r["kind"] == "study":
        x.update(kind="explore", study=r["study"], suite="explore", config=r["study"])
    for key, col in (("started", "started_at"), ("finished", "finished_at"), ("paused_at", "paused_at"),
                     ("resumed", "resumed_at"), ("held_at", "held_at"), ("ran_s", "ran_s"), ("rc", "rc"),
                     ("log", "log"), ("pid", "pid")):
        if r[col] is not None:
            x[key] = r[col]
    if r["starts"]:
        x["starts"] = r["starts"]
    if r["front"]:
        x["front"] = True
    if r["stop_asked"]:
        x[r["stop_asked"]] = True   # "pause" or "cancel"
    return x


def _worker(con, hold):
    """The worker's lease and what it is doing, or {} when no worker holds the lease."""
    w = holder("worker", con=con)
    if not w:
        return {}
    g = holder("gpu", con=con)
    if g and g["queue_item_id"] is not None:
        status = "running"
    elif hold:
        status = "paused"
    elif g:
        status = "waiting for a run started outside the queue: " + describe(g)
    else:
        status = "idle"
    return {"pid": w["holder_pid"], "seen": w["renewed_at"], "expires": w["expires_at"], "status": status}


def read(path=None):
    """The queue: {items, paused (on hold), worker {pid, seen, expires, status} or {}, next_id}."""
    con = connect(path)
    try:
        con.execute("BEGIN")   # one snapshot
        hold = bool((con.execute("SELECT on_hold FROM queue_control WHERE id = 1").fetchone() or [0])[0])
        seq = con.execute("SELECT seq FROM sqlite_sequence WHERE name = 'queue_item'").fetchone()
        q = {"items": [shape(r) for r in _line(con)], "paused": hold, "worker": _worker(con, hold),
             "next_id": (seq[0] if seq else 0) + 1}
        con.execute("COMMIT")
        return q
    finally:
        con.close()


def _insert(con, it, pos):
    """Insert item `it` at index `pos` of the list."""
    items = _line(con)
    it = {"position": -1, "added_at": time.time(), "state": "waiting", **it}
    cols = list(it)
    it["id"] = con.execute(f"INSERT INTO queue_item ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                           [it[c] for c in cols]).lastrowid
    items.insert(pos, it)
    _place(con, items)
    return shape(_row(con, it["id"]))


def _first_waiting(items):
    return next((i for i, x in enumerate(items) if x["state"] == "waiting"), len(items))


def _grouped_pos(items, x, cfgs):
    """Where a new item goes so it joins the items that need the same model server."""
    key = _key(x, cfgs)
    for i in range(len(items) - 1, -1, -1):
        if items[i]["state"] == "waiting" and _key(items[i], cfgs) == key:
            return i + 1
    run = next((y for y in items if y["state"] == "running"), None)
    if run and _key(run, cfgs) == key:   # its server is loaded now: go next, after any --front items
        return next((i for i, y in enumerate(items) if y["state"] == "waiting" and not y["front"]), len(items))
    return len(items)


def regroup():
    """Sort the waiting items into same-server groups, in order of each group's first item. Paused and finished
    items keep their places, and so does the order inside each group. Returns the new order of waiting ids."""
    cfgs = _configs()
    with _tx() as con:
        items = _line(con)
        slots = [i for i, x in enumerate(items) if x["state"] == "waiting"]
        groups = {}
        for i in slots:
            groups.setdefault(_key(items[i], cfgs), []).append(items[i])
        new = [x for g in groups.values() for x in g]
        for i, x in zip(slots, new):
            items[i] = x
        _place(con, items)
        return [x["id"] for x in new]


def _notes(notes):
    return (notes or "").strip()[:200] or None


def add_explore(study, notes=None, front=False):
    """Queue a study (explore/<study>.yaml): an item of kind study, with no suite or config."""
    if study not in names("explore"):
        raise ValueError(f"unknown exploration study {study!r}")
    from . import configs, explore
    s = explore.load_all(ROOT)[study]
    n = explore.estimate_starts(s, configs.load_all(ROOT), ROOT)
    it = {"kind": "study", "study": study, "notes": _notes(notes), "front": int(bool(front)),
          "estimate": json.dumps({"eta_s": explore.eta_s(n), "basis": f"{n} server starts x ~4 min"})}
    cfgs = _configs()
    with _tx() as con:
        items = _line(con)
        return _insert(con, it, _first_waiting(items) if front else _grouped_pos(items, it, cfgs))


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
    it = {"kind": "suite_run", "suite": suite, "config": config, "reps": int(reps) if reps else None,
          "notes": _notes(notes), "front": int(bool(front)), "estimate": json.dumps(estimate) if estimate else None}
    cfgs = _configs()
    with _tx() as con:
        items = _line(con)
        return _insert(con, it, _first_waiting(items) if front else _grouped_pos(items, it, cfgs))


def _find(q, iid):
    for x in q["items"]:
        if x["id"] == int(iid):
            return x
    raise ValueError(f"no queue item {iid}")


def remove(iid):
    """Take an item off the list. Its row stays (runs point at it)."""
    with _tx() as con:
        x = _row(con, iid)
        if x["state"] == "running":
            raise ValueError("item is running; cancel it instead")
        con.execute("UPDATE queue_item SET removed_at = ? WHERE id = ?", (time.time(), x["id"]))


def move(iid, step):
    """Move a waiting item up (-1) or down (+1) among the waiting items."""
    with _tx() as con:
        x = _row(con, iid)
        items = _line(con)
        w = [i for i, y in enumerate(items) if y["state"] == "waiting"]
        pos = next(i for i, y in enumerate(items) if y["id"] == x["id"])
        if pos not in w:
            raise ValueError("only waiting items can be moved")
        k = w.index(pos) + int(step)
        if 0 <= k < len(w):
            j = w[k]
            items[pos], items[j] = items[j], items[pos]
            _place(con, items)


def _interrupt(iid, ask):
    """Ask the worker to stop a running item: note what is asked (a cancel stays a cancel), send its process Ctrl-C."""
    with _tx() as con:
        x = _row(con, iid)
        con.execute("UPDATE queue_item SET stop_asked = CASE WHEN stop_asked = 'cancel' THEN 'cancel' ELSE ? END"
                    " WHERE id = ?", (ask, x["id"]))
        pid = x["pid"]
    if alive(pid):
        os.kill(pid, signal.SIGINT)  # evalkit stops cleanly: run marked interrupted, model server stopped


def pause(iid):
    """Hold an item: a waiting one is skipped until resumed, a running one is stopped and keeps its answers."""
    with _tx() as con:
        x = _row(con, iid)
        if x["state"] == "waiting":
            con.execute("UPDATE queue_item SET state = 'paused', paused_at = ? WHERE id = ?", (time.time(), x["id"]))
            return
        if x["state"] != "running":
            raise ValueError(f"item is {x['state']}")
    _interrupt(iid, "pause")


def resume(iid, estimate=None):
    """Put a paused (or interrupted) item back in line at its old place; its next run reuses the answers it
    already has."""
    with _tx() as con:
        x = _row(con, iid)
        if x["state"] not in ("paused", "interrupted"):
            raise ValueError(f"item is {x['state']}, not paused")
        con.execute("UPDATE queue_item SET state = 'waiting', resumed_at = ?, finished_at = NULL, rc = NULL,"
                    " stop_asked = NULL, estimate = COALESCE(?, estimate) WHERE id = ?",
                    (time.time(), json.dumps(estimate) if estimate else None, x["id"]))
        return shape(_row(con, x["id"]))


def cancel(iid):
    with _tx() as con:
        x = _row(con, iid)
        if x["state"] in ("waiting", "paused"):
            con.execute("UPDATE queue_item SET state = 'cancelled', finished_at = ? WHERE id = ?", (time.time(), x["id"]))
            return
        if x["state"] != "running":
            raise ValueError(f"item is {x['state']}")
    _interrupt(iid, "cancel")


def retry(iid):
    con = connect()
    try:
        x = _row(con, iid)
    finally:
        con.close()
    if x["kind"] == "study":
        return add_explore(x["study"], x["notes"])
    return add(x["suite"], x["config"], x["reps"], x["notes"])


def clear_finished():
    """Take the finished items off the list."""
    with _tx() as con:
        con.execute(f"UPDATE queue_item SET removed_at = ? WHERE removed_at IS NULL AND state IN"
                    f" ({','.join('?' * len(FINISHED))})", (time.time(), *FINISHED))


def hold():
    """The running item stops at its next clean boundary and nothing new starts (until release)."""
    with _tx() as con:
        con.execute("UPDATE queue_control SET on_hold = 1, changed_at = ? WHERE id = 1", (time.time(),))


def release():
    with _tx() as con:
        con.execute("UPDATE queue_control SET on_hold = 0, changed_at = ? WHERE id = 1", (time.time(),))


def stop():
    """Hold the queue and pause the running item now. Returns the id of the item paused, or None."""
    hold()
    con = connect()
    try:
        r = con.execute("SELECT id FROM queue_item WHERE state = 'running' AND removed_at IS NULL"
                        " ORDER BY position LIMIT 1").fetchone()
    finally:
        con.close()
    if r:
        pause(r[0])
    return r[0] if r else None


def set_paused(p):
    """Hold (True) or release (False) the queue."""
    hold() if p else release()


def worker_alive(q):
    """A worker holds the worker lease (read()'s `worker`)."""
    return (q.get("worker") or {}).get("expires", 0) > time.time()


def start_worker():
    """Start the worker in tmux session evalkit-queue (it outlives the dashboard)."""
    if worker_alive(read()):
        return "already running"
    subprocess.run(["tmux", "new-session", "-d", "-s", TMUX, "-c", str(paths.CHECKOUT), "-e", f"EVALKIT_ROOT={ROOT}",
                    f"{EVALKIT} queue work"], check=True)
    return "started"


# ---------- the worker ----------

def _stop_kept():
    """Stop the model server the last item left running (evalkit run --keep-server), if any."""
    from .runner import stop_kept
    try:
        stop_kept(LOGDIR.parent)
    except sqlite3.OperationalError as e:  # the database stayed busy: the next idle poll tries again
        print(f"could not stop the kept server: {e}", flush=True)


def _reap(con, mine=None):
    """Items left running whose process is gone (a crash, a reboot, a worker that died): nobody holds the GPU for them.
    A pause asked for makes them paused, anything else interrupted."""
    now = time.time()
    for x in con.execute(f"SELECT id, stop_asked FROM queue_item q WHERE state = 'running' AND id IS NOT ?"
                         f" AND NOT EXISTS (SELECT 1 FROM lease l WHERE l.resource = 'gpu' AND l.queue_item_id = q.id"
                         f" AND {live_sql('l')})", (mine,)).fetchall():
        if x["stop_asked"] == "pause":
            con.execute("UPDATE queue_item SET state = 'paused', paused_at = ?, stop_asked = NULL, pid = NULL"
                        " WHERE id = ?", (now, x["id"]))
        else:
            con.execute("UPDATE queue_item SET state = 'interrupted', finished_at = ?, pid = NULL WHERE id = ?",
                        (now, x["id"]))


def _command(x):
    if x["kind"] == "study":
        cmd = [str(EVALKIT), "explore", x["study"]]
    else:
        cmd = [str(EVALKIT), "run", "-s", x["suite"], "-c", x["config"], "--keep-server", "--sync"]
    if x["reps"]:
        cmd += ["--reps", str(x["reps"])]
    if x["notes"]:
        cmd += ["--notes", x["notes"]]
    return cmd


def _start_next(me):
    """Start the first waiting item when the queue is not on hold and the GPU is free: reserve the GPU for it and
    start its process. Returns (item, process, log file) or None."""
    with _tx() as con:
        _reap(con)
        if (con.execute("SELECT on_hold FROM queue_control WHERE id = 1").fetchone() or [0])[0]:
            return None
        nxt = next((x for x in _line(con) if x["state"] == "waiting"), None)
        if not nxt:
            return None
        now = time.time()
        if con.execute(
                "INSERT INTO lease (resource, holder_pid, purpose, queue_item_id, acquired_at, renewed_at, expires_at)"
                " VALUES ('gpu', ?, 'queue_item', ?, ?, ?, ?) ON CONFLICT(resource) DO UPDATE SET"
                " holder_pid = excluded.holder_pid, purpose = excluded.purpose, queue_item_id = excluded.queue_item_id,"
                " run_id = NULL, explore_run_id = NULL, acquired_at = excluded.acquired_at,"
                " renewed_at = excluded.renewed_at, expires_at = excluded.expires_at WHERE lease.expires_at <= ?",
                (me, nxt["id"], now, now, now + LEASE_S, now)).rowcount != 1:
            return None   # someone holds the GPU: wait
        LOGDIR.mkdir(parents=True, exist_ok=True)
        log = LOGDIR / f"queue-item-{nxt['id']}.log"
        cmd = _command(nxt)
        lf = open(log, "a")  # a resumed item adds to the log of its earlier runs
        what = f"study {nxt['study']}" if nxt["kind"] == "study" else f"{nxt['suite']} {nxt['config']}"
        lf.write(f"=== {time.strftime('%F %T')} {what}{' (resumed)' if nxt['starts'] else ''}\n$ {' '.join(cmd)}\n")
        lf.flush()
        p = subprocess.Popen(cmd, cwd=ROOT, stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             start_new_session=True,
                             env={**os.environ, "EVALKIT_ROOT": str(ROOT), ITEM_ENV: str(nxt["id"])})
        con.execute("UPDATE queue_item SET state = 'running', started_at = ?, pid = ?, starts = starts + 1, log = ?"
                    " WHERE id = ?", (now, p.pid, str(log.relative_to(ROOT) if log.is_relative_to(ROOT) else log),
                                      nxt["id"]))
    print(f"{time.strftime('%T')} start #{nxt['id']} {what} (pid {p.pid})", flush=True)
    return nxt, p, lf


def _finish(iid, rc):
    """The item's process ended with exit code rc: done, paused, back in line (held), cancelled or failed. The GPU
    reserved for it is free again."""
    with _tx() as con:
        x = _row(con, iid)
        now = time.time()
        ran = (x["ran_s"] or 0) + now - x["started_at"]
        if rc == 0:
            state, extra = "done", {"finished_at": now}
        elif x["stop_asked"] == "pause":
            state, extra = "paused", {"paused_at": now, "stop_asked": None}
        elif rc == HELD_RC and x["stop_asked"] != "cancel":
            state, extra = "waiting", {"held_at": now}   # back in line at its place; continues when released
            rc = None
        else:
            state, extra = ("cancelled" if x["stop_asked"] == "cancel" else "failed"), {"finished_at": now}
        sets = {"state": state, "ran_s": ran, "rc": rc, "pid": None, **extra}
        con.execute(f"UPDATE queue_item SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?", (*sets.values(), iid))
        con.execute("DELETE FROM lease WHERE resource = 'gpu' AND queue_item_id = ?", (iid,))
    print(f"{time.strftime('%T')} {state} #{iid} rc={rc}", flush=True)


def work(poll=3, stop_when=None):
    """The worker: start the waiting items one at a time. stop_when (a threading.Event) ends the loop between polls."""
    me = os.getpid()
    wl = Lease(db_file(), "worker", "worker")
    if not wl.take():
        h = holder("worker")
        sys.exit(f"another worker is running (pid {h['holder_pid'] if h else '?'})")
    done = stop_when.is_set if stop_when else (lambda: False)
    print(f"queue worker {me} on {db_file()}", flush=True)
    try:
        while not done():
            wl.renew(every=RENEW_S)
            started = _start_next(me)
            if not started:
                if holder("gpu") is None:
                    _stop_kept()   # nothing to start and nobody on the GPU: free it
                time.sleep(poll)
                continue
            x, p, lf = started
            while p.poll() is None:  # keep the leases fresh during long runs
                time.sleep(poll)
                wl.renew(every=RENEW_S)
                con = connect()
                try:   # the reservation, until the item's process takes it over
                    con.execute("UPDATE lease SET renewed_at = ?, expires_at = ? WHERE resource = 'gpu'"
                                " AND holder_pid = ? AND queue_item_id = ?", (time.time(), time.time() + LEASE_S, me, x["id"]))
                finally:
                    con.close()
            lf.close()
            _finish(x["id"], p.returncode)
    finally:
        wl.release()
