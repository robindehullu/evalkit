"""Run queue and the GPU lease: one process at a time runs models, and the queue worker works off the items in order.

Everything lives in the database (schema 9, SCHEMA.md "The queue and the GPU"): the items in `queue_item`, whether it is
paused in `queue_control`, who holds the GPU and who is the worker in `lease`, the model servers evalkit started in
`model_server` (evalkit/runner.py). The dashboard, the command line and the worker all change it, each in its own short
write transaction. The commands (`evalkit queue ...`, evalkit/cli.py):

  evalkit queue start                                 # start a worker if one is needed (after a reboot)
  evalkit queue work                                  # be the worker, in this terminal
  evalkit queue add -s short-questions -c flung-8b-bf16 [--front] [--reps N] [--notes ..]
  evalkit queue add -e qwen4-35b-a3b                  # a study (explore/<name>.yaml)
  evalkit queue add -p qwen4-35b-a3b-engines          # a parallel test (parallel/<name>.yaml)
  evalkit queue add --pause [--after ID] [--poweroff] # the queue pauses there; then the machine powers off
  evalkit queue poweroff ID                           # give a pause that waits its power-off (asks for sudo)
  evalkit queue list | cancel ID | retry ID | postpone ID | requeue ID | move ID -1|+1
  evalkit queue pause | stop | resume                 # the whole queue

The worker runs only while there is work, and starts itself. Adding an item, requeueing or retrying one and resuming
the queue start a worker (start_worker) when the queue has something to run and no worker holds the `worker` lease: a
process of its own (`evalkit queue work`, output in data/logs/queue-worker.log) that outlives the command or the
dashboard that started it. It stops when nothing is left to start: no item waits, or the queue is paused. It decides
that in the same write transaction as it lets the lease go (Lease.release_if), so an item added meanwhile is either
seen by it or finds no worker and starts one. Before it stops it stops a kept model server, if the GPU is free.
Between items it compares the checkout's code with the code it started on: when it changed (a merge), it stops and
`evalkit queue work` runs itself again on the new code. A worker is needed but not running (read()'s
`worker_needed`) only after a reboot or a crash: items wait, or an item was left running that nobody holds the GPU for;
`evalkit queue start` starts one.

The GPU lease. A process that runs models (`evalkit run`, `evalkit explore`, the survey, `evalkit parallel`) holds the
`gpu` lease and renews it every RENEW_S seconds. A lease whose holder process is gone is free at once; one whose holder is alive but
not renewing (stopped, hung, locked out of the database) expires after LEASE_S, and that holder stops at its next
answer or candidate (LeaseLost) as interrupted. Taking it is one conditional write, so two holders can't exist, and
the taker stops the model servers whose holder is gone. A direct `evalkit run` takes it or refuses (GpuBusy, which
names the holder). The worker reserves it for the item it starts, and the item's process takes it over (it finds its
item in EVALKIT_QUEUE_ITEM) and, as it lets go, writes how it ended into its item (`outcome`). The worker waits while
someone else holds it. The worker itself holds the `worker` lease: a second worker waits until the first is gone. A
run is live while its row says running and the lease is held for it (`fact_run.live`); a run that crashed keeps
status running in its row, and shows as not live once its lease is gone.

Each item runs `evalkit run -s SUITE -c CONFIG --sync` (a study: `evalkit explore STUDY`, a parallel test:
`evalkit parallel TEST`), its output appended to data/logs/queue-item-<id>.log. `--sync` syncs the database with the repo first when a sync is due (and
before each suite of a collection), so a yaml edited while the item waited does not make the run refuse to start.
The run records its item in `run.queue_item_id` (a study: `explore_run.queue_item_id`, a parallel test:
`parallel_run.queue_item_id`).

Postponing an item (postpone ID) sets it aside for later: it is skipped until someone requeues it. A running one gets
Ctrl-C. evalkit then marks that database run interrupted, stops the model server and keeps the answers it already has;
only the answer being generated at that moment is lost. What is asked is also written into the item (`stop_asked`),
which its process reads at each answer or candidate (StopAsked): one Ctrl-C can be lost, and the process then stops
there instead. Requeueing (requeue ID) puts the item back in line at its old place, and its next run reuses those
answers, so it continues where it stopped. Cancelling stops it for good the same way.
A pause in the queue (kind `pause`) runs nothing: when the worker reaches it, it is done and the queue is paused, as
after `evalkit queue pause`; `resume` goes on with what follows it. It is reached when no waiting item is before it and
the GPU is free, however the items before it ended. With a power-off (evalkit/poweroff.py) the worker then stops as
always and powers the machine off, unless the queue was resumed meanwhile; the queue stays paused, so nothing starts
after the next boot.
The queue-wide actions, which take no id (postpone and requeue are for one item and need its id):
  pause    nothing new starts. The running item finishes.
  stop     pause, and stop the running item now (Ctrl-C). It goes back in line at its place with the answers it has,
           so resuming the queue continues it.
  resume   the queue goes on.

A collection shares one model server inside one process. Nothing is kept from one queue item to the next: each
item starts its own server. The worker stops any leftover server as soon as it has nothing to start and nobody
holds the GPU."""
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

from . import db, paths, poweroff, site_config

ROOT = paths.root()   # the data and repo files; the code and its .venv are paths.CHECKOUT
LOGDIR = ROOT / "data" / "logs"
EVALKIT = paths.CHECKOUT / ".venv" / "bin" / "evalkit"
RESTART = "restart"   # work() returns it when the code changed: `evalkit queue work` runs itself again
FINISHED = ("done", "failed", "cancelled", "interrupted")  # "postponed" is not finished: it can be requeued
ITEM_ENV = "EVALKIT_QUEUE_ITEM"   # set by the worker for the process of the item it starts: the item's id
# The lease's timing. A holder renews every RENEW_S; a renewal that finds the database locked waits at most BUSY_S
# and tries again at once. The expiry, LEASE_S, only frees a lease whose holder is alive but not renewing (stopped,
# hung, or locked out of the database that long): a holder that is gone frees its lease at once (held()). So LEASE_S
# can be long: it outlasts any ordinary write of another process (a sync, a migration step) by far, and costs only
# the views' `live` (which can't see processes) up to a minute after a crash when no worker runs to clear it.
LEASE_S = 60.0
RENEW_S = 5.0
BUSY_S = 2.0
# what can be asked of a running item (queue_item.stop_asked): what becomes of it once its process has stopped
ASKED = {"postpone": "postponed", "requeue": "back in line", "cancel": "cancelled"}
PURPOSES = {"queue_item": "reserved by the queue worker for queue item {queue_item_id}",
            "run": "evalkit run", "study": "evalkit explore", "survey": "evalkit explore --survey",
            "parallel": "evalkit parallel", "worker": "the queue worker"}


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
    if h.get("parallel_run_id") is not None:
        what += f", parallel run {h['parallel_run_id']}"
    return f"{what} (pid {h['holder_pid']}, since {time.strftime('%F %T', time.localtime(h['acquired_at']))})"


def live_sql(lease: str) -> str:
    """SQL: the lease row `lease` has not expired. The views and the estimate use this rule; SQL can't see whether
    the holder process still exists (held() does), so the worker deletes the rows of holders that are gone."""
    return f"{lease}.expires_at > unixepoch('subsec')"


# ---------- the database ----------

def db_file() -> Path:
    return ROOT / "data" / "evalkit.sqlite"


def connect(path=None, timeout=60.0, readonly=False) -> sqlite3.Connection:
    """A connection of its own (autocommit; _tx opens a write transaction), to a database at this code's schema. The
    queue functions open one per call, so callers with a read-only connection (the dashboard) can use them.
    readonly: `mode=ro`, for reads; it never checkpoints a write-ahead log another process left behind."""
    from . import migrations
    path = Path(path or db_file())
    if not path.exists():
        raise db.SchemaMismatch(path, 0, migrations.LATEST)
    con = (sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=timeout, isolation_level=None) if readonly
           else sqlite3.connect(path, timeout=timeout, isolation_level=None))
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

def busy(e: sqlite3.OperationalError) -> bool:
    """The database was locked by another connection past the wait (SQLITE_BUSY, SQLITE_LOCKED)."""
    return e.sqlite_errorcode & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def held(r: dict) -> bool:
    """A lease row is held: not expired, and its holder process still exists on this machine. A holder that was
    killed or crashed frees its lease at once; the expiry is for a holder that is alive but not renewing (stopped,
    hung, locked out of the database). Views can't see processes: live_sql is the expiry alone."""
    return r["expires_at"] > time.time() and alive(r["holder_pid"])


def holder(resource="gpu", path=None, con=None) -> dict | None:
    """The lease held on a resource (`gpu`, `worker`), or None when it is free. Reads only."""
    c = con or connect(path, readonly=True)
    try:
        r = c.execute("SELECT * FROM lease WHERE resource = ?", (resource,)).fetchone()
        return dict(r) if r and held(r) else None
    finally:
        if con is None:
            c.close()


class LeaseLost(RuntimeError):
    """This process's lease expired while it was not renewed (the process was stopped, or the database stayed locked
    past the expiry) and another process took the resource. The run or study stops at its next boundary."""

    def __init__(self, resource: str, now: dict | None):
        self.resource, self.holder = resource, now
        super().__init__(f"lost the {resource} lease: it was not renewed in time (this process was stopped, or the"
                         f" database stayed locked) and {describe(now) if now else 'another process'} took it. Stopped"
                         " here; the answers so far are kept, and its next run continues from them")


class StopAsked(KeyboardInterrupt):
    """The queue asked this item's process to stop (queue_item.stop_asked, ASKED), read at a boundary of its run or
    study. It is the queue's Ctrl-C (runqueue._interrupt sends both), for when that one signal was lost:
    CPython drops the KeyboardInterrupt its SIGINT handler raises while a finalizer or a weakref callback runs
    ("Exception ignored in"), and every import runs such callbacks. Everything that handles Ctrl-C handles this too."""

    def __init__(self, asked: str):
        self.asked = asked
        super().__init__(f"the queue asked this item to stop ({ASKED[asked]}): stopped here; the answers so far are"
                         " kept")


class Lease:
    """One process's lease on a resource. take() is one conditional write: it succeeds when the resource is free, its
    lease expired or its holder process is gone, or (for an item's process, `takeover`) the worker reserved it for
    that queue item."""

    def __init__(self, path, resource, purpose, *, queue_item_id=None, pid=None):
        self.path, self.resource, self.purpose = Path(path), resource, purpose
        self.queue_item_id, self.pid = queue_item_id, pid or os.getpid()
        self.acquired = None
        self._stop, self._thread, self.lost = threading.Event(), None, False

    def take(self, takeover=None, con=None) -> bool:
        now = time.time()
        c = con or connect(self.path)
        try:
            r = c.execute("SELECT holder_pid, acquired_at FROM lease WHERE resource = ?", (self.resource,)).fetchone()
            gone = (r["holder_pid"], r["acquired_at"]) if r and r["holder_pid"] != self.pid \
                and not alive(r["holder_pid"]) else (None, None)
            cur = c.execute(
                "INSERT INTO lease (resource, holder_pid, purpose, queue_item_id, run_id, explore_run_id,"
                " parallel_run_id, acquired_at, renewed_at, expires_at) VALUES (?, ?, ?, ?, NULL, NULL, NULL, ?, ?, ?)"
                " ON CONFLICT(resource) DO UPDATE SET holder_pid = excluded.holder_pid, purpose = excluded.purpose,"
                " queue_item_id = excluded.queue_item_id, run_id = NULL, explore_run_id = NULL,"
                " parallel_run_id = NULL,"
                " acquired_at = excluded.acquired_at, renewed_at = excluded.renewed_at, expires_at = excluded.expires_at"
                " WHERE lease.expires_at <= ? OR (lease.holder_pid = ? AND lease.acquired_at = ?)"
                " OR (? IS NOT NULL AND lease.queue_item_id = ? AND lease.purpose = 'queue_item')",
                (self.resource, self.pid, self.purpose, self.queue_item_id, now, now, now + LEASE_S, now, *gone,
                 takeover, takeover))
            if cur.rowcount != 1:
                return False
            self.acquired = now
            return True
        finally:
            if con is None:
                c.close()

    def _where(self):
        return "resource = ? AND holder_pid = ? AND acquired_at = ?", (self.resource, self.pid, self.acquired)

    def renew(self, con=None) -> bool:
        """Push the expiry LEASE_S ahead. False when the lease is no longer ours. One try: it waits at most BUSY_S
        for the write lock, then raises sqlite3.OperationalError (busy)."""
        now = time.time()
        w, args = self._where()
        c = con or connect(self.path, timeout=BUSY_S)
        try:
            return c.execute(f"UPDATE lease SET renewed_at = ?, expires_at = ? WHERE {w}",
                             (now, now + LEASE_S, *args)).rowcount == 1
        finally:
            if con is None:
                c.close()

    def ours(self) -> bool:
        """This process still holds the lease (its row is still the one it took; expired but not taken counts).
        Reads only."""
        if self.lost or self.acquired is None:
            return False
        w, args = self._where()
        con = connect(self.path, readonly=True)
        try:
            return con.execute(f"SELECT 1 FROM lease WHERE {w}", args).fetchone() is not None
        finally:
            con.close()

    def check(self):
        """Called as the GPU is taken (gpu_lease) and at each boundary of a run or study, from its main thread. Raise
        LeaseLost when another process has taken the lease, and, in a queue item's process, StopAsked when the queue
        asked the item to stop. Reads only."""
        if not self.ours():
            self.lost = True
            raise LeaseLost(self.resource, holder(self.resource, self.path))
        if self.queue_item_id is None or self.purpose == "queue_item":
            return   # a run started by hand, or the worker's reservation
        con = connect(self.path, readonly=True)
        try:
            r = con.execute("SELECT stop_asked FROM queue_item WHERE id = ?", (self.queue_item_id,)).fetchone()
        finally:
            con.close()
        if r and r["stop_asked"]:
            # the queue's Ctrl-C may still be on its way (it is sent right after stop_asked is written): arriving
            # now, it would cut the clean stop short
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            raise StopAsked(r["stop_asked"])

    def attach(self, run_id=None, explore_run_id=None, parallel_run_id=None):
        """Note the run (or study run, or parallel run) the lease is held for now: its row is live while the lease is."""
        w, args = self._where()
        con = connect(self.path)
        try:
            con.execute(f"UPDATE lease SET run_id = ?, explore_run_id = ?, parallel_run_id = ? WHERE {w}",
                        (run_id, explore_run_id, parallel_run_id, *args))
        finally:
            con.close()

    def release(self, outcome=None):
        """Let the resource go. An item's process writes how it ended (`outcome`: done, failed, interrupted)
        into its queue item in the same transaction, so whoever finds the item without a holder knows."""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=BUSY_S + 5)
        if self.acquired is None:
            return
        w, args = self._where()
        with _tx(self.path) as con:
            if outcome and self.queue_item_id is not None and self.purpose != "queue_item":
                con.execute("UPDATE queue_item SET outcome = ? WHERE id = ? AND state = 'running'",
                            (outcome, self.queue_item_id))
            con.execute(f"DELETE FROM lease WHERE {w}", args)
        self.acquired = None

    def release_if(self, cond) -> bool:
        """Let the resource go if cond(con) holds, decided in the same write transaction as the release, so nothing
        another process writes falls between the two. When it does not hold, keep the lease and its renewals and
        return False."""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=BUSY_S + 5)
        w, args = self._where()
        with _tx(self.path) as con:
            let_go = cond(con)
            if let_go:
                con.execute(f"DELETE FROM lease WHERE {w}", args)
        if let_go:
            self.acquired = None
            return True
        self._stop = threading.Event()
        self.keep_renewed()
        return False

    def keep_renewed(self, quiet=False):
        """Renew the lease every RENEW_S seconds from a thread of this process until release(). While the database is
        locked, each try waits BUSY_S and the next follows at once, so a renewal goes through as soon as the lock is
        free and never waits out the expiry in one call. Sets `lost` when another process took the lease (quiet: say
        nothing, for the worker's reservation, which the item's process takes over)."""
        def loop():
            con = connect(self.path, timeout=BUSY_S)
            wait, told = RENEW_S, False
            try:
                while not self._stop.wait(wait):
                    try:
                        ok = self.renew(con)
                    except sqlite3.OperationalError as e:
                        if not busy(e):
                            raise
                        if not (told or quiet):
                            print(f"the database is locked: renewing the {self.resource} lease as soon as it is free",
                                  flush=True)
                        wait, told = 0.05, True
                        continue
                    wait, told = RENEW_S, False
                    if not ok:
                        self.lost = True
                        if not quiet:
                            print(f"lost the {self.resource} lease: it was not renewed in time and another process"
                                  " took it", flush=True)
                        return
            except BaseException:
                self.lost = True   # a bug: the traceback shows, and the holder stops at its next boundary
                raise
            finally:
                con.close()
        self._thread = threading.Thread(target=loop, daemon=True, name=f"lease-{self.resource}")
        self._thread.start()
        return self


@contextlib.contextmanager
def gpu_lease(path, purpose, queue_item_id=None):
    """Hold the GPU lease for this process while the block runs, renewed from a thread; GpuBusy when someone else
    holds it. A queue item's process (queue_item_id) takes over what the worker reserved for its item, and writes how
    it ended into its item as it lets go. An item that was asked to stop while its process started stops here
    (StopAsked), before it loads a model. Taking the GPU stops the model servers whose holder is gone."""
    lease = Lease(path, "gpu", purpose, queue_item_id=queue_item_id)
    while not lease.take(takeover=queue_item_id):
        h = holder("gpu", path)
        if h:
            raise GpuBusy(h)
        # it expired, or its holder ended, between the two reads: try again
    lease.keep_renewed()
    outcome = "failed"
    try:
        lease.check()   # a Ctrl-C during the imports can be lost (StopAsked)
        from . import runner
        runner.stop_orphans(Path(path).parent)   # a server left by a run killed outright holds the GPU and its port
        yield lease
        outcome = "done"
    except SystemExit as e:
        outcome = "done" if e.code in (0, None) else "failed"
        raise
    except (KeyboardInterrupt, LeaseLost):
        outcome = "interrupted"
        raise
    finally:
        lease.release(outcome)


def queue_item_env() -> int | None:
    """The queue item this process runs for (set by the worker), or None for a run started by hand."""
    v = os.environ.get(ITEM_ENV)
    return int(v) if v else None


def _is_paused(con) -> bool:
    r = con.execute("SELECT paused FROM queue_control WHERE id = 1").fetchone()
    return bool(r and r[0])


def is_paused(path=None) -> bool:
    """Is the queue paused? Reads only."""
    con = connect(path, readonly=True)
    try:
        return _is_paused(con)
    finally:
        con.close()


def _startable(con) -> bool:
    """The queue would start an item now if the GPU were free: it is not paused and an item waits."""
    return not _is_paused(con) and con.execute(
        "SELECT 1 FROM queue_item WHERE state = 'waiting' AND removed_at IS NULL LIMIT 1").fetchone() is not None


def _orphans(con, mine=None) -> list:
    """Items left running that nobody holds the GPU for: their process ended while no worker watched it (a crash, a
    reboot, a worker that died). Only a worker records how they ended (_reap)."""
    out = []
    for x in con.execute("SELECT * FROM queue_item WHERE state = 'running' AND id IS NOT ?", (mine,)).fetchall():
        r = con.execute("SELECT * FROM lease WHERE resource = 'gpu' AND queue_item_id = ?", (x["id"],)).fetchone()
        if not (r and held(r)):
            out.append(x)
    return out


def _needs_work(con) -> bool:
    """There is work for a worker: an item to start, or one to reap."""
    return _startable(con) or bool(_orphans(con))


def needs_work(path=None) -> bool:
    """_needs_work, on a connection of its own. Reads only."""
    con = connect(path, readonly=True)
    try:
        return _needs_work(con)
    finally:
        con.close()


def alive(pid) -> bool:
    """The process exists on this machine. EPERM (another user's process) counts: only "no such process" is gone."""
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (OSError, TypeError):   # ProcessLookupError, or no pid at all
        return False
    return True


def group_alive(pgid) -> bool:
    """A process of the group still exists (a model server and what it started)."""
    try:
        os.killpg(pgid, 0)
    except PermissionError:
        return True
    except (OSError, TypeError):
        return False
    return True


# ---------- the items ----------

def names(kind):
    """The names of a kind: suites, configs (with the efforts of each file), explore (studies) or parallel."""
    if kind == "configs":
        from . import configs
        return configs.names(ROOT)
    d = (ROOT if kind == "suites" else site_config.files_root(ROOT)) / kind
    return sorted(p.stem for p in d.glob("*.yaml"))


def _configs():
    from . import configs
    return configs.load_all(ROOT)


def server_key(config, cfgs=None):
    """Items with the same key need the same model server: loading it once serves all of them."""
    from . import engines
    cfg = (cfgs or _configs()).get(config)
    return json.dumps(engines.of(cfg).server_key(cfg), sort_keys=True) if cfg else config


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
    and its name as config, a parallel test as kind "parallel" with suite "parallel" and its name as config, a pause
    as kind "pause" without either, and with `poweroff` when it is to power the machine off: "authorized", or "expired"
    when a reboot ended that; keys of what has not happened are left out."""
    x = {"id": r["id"], "state": r["state"], "suite": r["suite"], "config": r["config"], "reps": r["reps"],
         "notes": r["notes"], "added": r["added_at"], "estimate": json.loads(r["estimate"]) if r["estimate"] else None}
    if r["kind"] == "study":
        x.update(kind="explore", study=r["study"], suite="explore", config=r["study"])
    if r["kind"] == "parallel":
        x.update(kind="parallel", parallel=r["parallel"], suite="parallel", config=r["parallel"])
    if r["kind"] == "pause":
        x["kind"] = "pause"
        if r["poweroff"] and r["state"] in ("waiting", "postponed"):
            x["poweroff"] = "authorized" if poweroff.ready(r["poweroff"]) else "expired"
    for key, col in (("started", "started_at"), ("finished", "finished_at"), ("postponed_at", "postponed_at"),
                     ("requeued", "requeued_at"), ("ran_s", "ran_s"), ("rc", "rc"),
                     ("log", "log"), ("pid", "pid")):
        if r[col] is not None:
            x[key] = r[col]
    if r["starts"]:
        x["starts"] = r["starts"]
    if r["front"]:
        x["front"] = True
    if r["stop_asked"]:
        x[r["stop_asked"]] = True   # a key of ASKED
    return x


def _worker(con, paused):
    """The worker's lease and what it is doing, or {} when no worker holds the lease."""
    w = holder("worker", con=con)
    if not w:
        return {}
    g = holder("gpu", con=con)
    if g and g["queue_item_id"] is not None:
        status = "running"
    elif paused:
        status = "paused"
    elif g:
        status = "waiting for a run started outside the queue: " + describe(g)
    else:
        status = "idle"
    return {"pid": w["holder_pid"], "seen": w["renewed_at"], "expires": w["expires_at"], "status": status}


def _read(con, gpu=False):
    con.execute("BEGIN")   # one snapshot
    paused = _is_paused(con)
    seq = con.execute("SELECT seq FROM sqlite_sequence WHERE name = 'queue_item'").fetchone()
    w = _worker(con, paused)
    q = {"items": [shape(r) for r in _line(con)], "paused": paused, "worker": w,
         "worker_needed": not w and _needs_work(con), "next_id": (seq[0] if seq else 0) + 1}
    if gpu:
        q["gpu"] = holder("gpu", con=con)
    con.execute("COMMIT")
    return q


def read(path=None):
    """The queue: {items, paused, worker {pid, seen, expires, status} or {}, worker_needed, next_id}.
    worker_needed: no worker runs though there is work for one (after a reboot or a crash; `evalkit queue start`)."""
    con = connect(path, readonly=True)
    try:
        return _read(con)
    finally:
        con.close()


def status(path=None):
    """read(), plus `gpu`: the GPU lease's row (holder()) or None when the GPU is free, in the same snapshot. This is
    what `evalkit queue list --json` prints for programs outside evalkit (desk, gamekit's gaming hold): `paused` is
    the queue's, the running items are those with state "running". Reads only."""
    con = connect(path, readonly=True)
    try:
        return _read(con, gpu=True)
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


def _notes(notes):
    return (notes or "").strip()[:200] or None


def add_explore(study, notes=None, front=False):
    """Queue a study (explore/<study>.yaml): an item of kind study, with no suite or config."""
    if study not in names("explore"):
        raise ValueError(f"unknown study {study!r}")
    from . import configs, explore
    s = explore.load_all(ROOT)[study]
    e = explore.estimate(s, configs.load_all(ROOT), ROOT)
    it = {"kind": "study", "study": study, "notes": _notes(notes), "front": int(bool(front)),
          "estimate": json.dumps({"eta_s": e["eta_s"], "basis": f"{e['starts']} server starts x ~4 min,"
                                  f" {e['scored']} scored setups x ~{explore.SCORE_S / 60:.1f} min"})}
    with _tx() as con:
        items = _line(con)
        x = _insert(con, it, _first_waiting(items) if front else len(items))
    start_worker()
    return x


def add_parallel(test, notes=None, front=False):
    """Queue a parallel test (parallel/<test>.yaml): an item of kind parallel, with no suite or config."""
    if test not in names("parallel"):
        raise ValueError(f"unknown parallel test {test!r}")
    from . import configs, parallel
    t = parallel.load_all(ROOT)[test]
    for c in t["configs"]:
        try:
            configs.runnable(ROOT, c)
        except configs.CannotRun as e:
            raise ValueError(str(e)) from None
    con = db.connect(db_file(), readonly=True)
    try:
        e = parallel.estimate(con, ROOT, t)
    finally:
        con.close()
    it = {"kind": "parallel", "parallel": test, "notes": _notes(notes), "front": int(bool(front)),
          "estimate": json.dumps({"eta_s": e["eta_s"], "basis": e["basis"]})}
    with _tx() as con:
        items = _line(con)
        x = _insert(con, it, _first_waiting(items) if front else len(items))
    start_worker()
    return x


def add(suite, config, reps=None, notes=None, front=False, estimate=None):
    if suite not in names("suites"):
        raise ValueError(f"unknown suite {suite!r}")
    from . import configs, suites, tasks
    try:
        cfg = configs.runnable(ROOT, config)
        if cfg.get("effort_of"):
            configs.check_suite_effort(cfg, suites.parts(suite, suites.load_all(ROOT), tasks.index(ROOT)))
    except configs.CannotRun as e:
        raise ValueError(str(e)) from None
    if reps is not None and not (1 <= int(reps) <= 20):
        raise ValueError("reps must be 1-20")
    it = {"kind": "suite_run", "suite": suite, "config": config, "reps": int(reps) if reps else None,
          "notes": _notes(notes), "front": int(bool(front)), "estimate": json.dumps(estimate) if estimate else None}
    with _tx() as con:
        items = _line(con)
        x = _insert(con, it, _first_waiting(items) if front else len(items))
    start_worker()
    return x


def _pause_place(con, front, after):
    """Where in the list a new pause goes. Refused where the queue would reach it at once."""
    items = _line(con)
    if after is not None:
        x = _row(con, after)
        if x["state"] in FINISHED:
            raise ValueError(f"item is {x['state']}: a pause goes after one that still has to run")
        pos = next(i for i, y in enumerate(items) if y["id"] == x["id"]) + 1
    else:
        pos = _first_waiting(items) if front else len(items)
    if not any(x["state"] in ("waiting", "running") and x["kind"] != "pause" for x in items[:pos]):
        raise ValueError("nothing runs or waits before it, so the queue would pause at once: `evalkit queue pause`"
                         " does that")
    return pos


def add_pause(notes=None, front=False, after=None, poweroff_too=False):
    """Put a pause in the queue: at the end, before the waiting items (front) or right after item `after`. poweroff_too:
    the machine powers off when the queue reaches it; asks for the sudo password on the terminal first, and adds
    nothing without it (poweroff.NotAuthorized)."""
    token = None
    if poweroff_too:
        con = connect(readonly=True)
        try:
            _pause_place(con, front, after)   # what is refused does not ask for a password
        finally:
            con.close()
        token = poweroff.authorize(ROOT)
    it = {"kind": "pause", "poweroff": token, "notes": _notes(notes), "front": int(bool(front))}
    with _tx() as con:
        x = _insert(con, it, _pause_place(con, front, after))
    start_worker()
    return x


def _pause_ahead(con, iid):
    """The row of a pause the queue has not reached."""
    x = _row(con, iid)
    if x["kind"] != "pause":
        raise ValueError(f"item {x['id']} is not a pause: `evalkit queue add --pause --after {x['id']} --poweroff`")
    if x["state"] not in ("waiting", "postponed"):
        raise ValueError(f"item is {x['state']}")
    return x


def authorize_poweroff(iid, password=None):
    """Let a pause that is in the queue power the machine off: one added without it, or whose authorization a reboot
    ended. Asks for the sudo password on the terminal, unless the dashboard passes it."""
    con = connect(readonly=True)
    try:
        x = _pause_ahead(con, iid)
    finally:
        con.close()
    if not (x["poweroff"] and poweroff.ready(x["poweroff"])):
        token = poweroff.authorize(ROOT, password)
        with _tx() as con:
            _pause_ahead(con, iid)   # the queue may have reached it while the password was asked
            con.execute("UPDATE queue_item SET poweroff = ? WHERE id = ?", (token, x["id"]))


def _find(q, iid):
    for x in q["items"]:
        if x["id"] == int(iid):
            return x
    raise ValueError(f"no queue item {iid}")


def move(iid, place):
    """Move a waiting item to a place among the waiting items, counted from 1; a place past the end is the last one.
    Items that are not waiting keep their positions."""
    place = int(place)
    if place < 1:
        raise ValueError("a place in the queue is 1 or higher")
    with _tx() as con:
        x = _row(con, iid)
        if x["state"] != "waiting":
            raise ValueError("only waiting items can be moved")
        items = _line(con)
        slots = [i for i, y in enumerate(items) if y["state"] == "waiting"]
        wait = [items[i] for i in slots if items[i]["id"] != x["id"]]
        wait.insert(place - 1, x)
        for i, y in zip(slots, wait):
            items[i] = y
        _place(con, items)


def _interrupt(iid, ask):
    """Ask the worker to stop a running item: note what is asked (ASKED) and send its process Ctrl-C. A cancel stays a
    cancel, and stopping the queue (requeue) does not undo a postpone. The process also reads what is asked at its next
    boundary (Lease.check, StopAsked): one SIGINT can be lost."""
    with _tx() as con:
        x = _row(con, iid)
        con.execute("UPDATE queue_item SET stop_asked = CASE WHEN stop_asked = 'cancel' OR (stop_asked = 'postpone'"
                    " AND ? = 'requeue') THEN stop_asked ELSE ? END WHERE id = ? AND state = 'running'",
                    (ask, ask, x["id"]))
        pid = x["pid"]
    if alive(pid):
        os.kill(pid, signal.SIGINT)  # evalkit stops cleanly: run marked interrupted, model server stopped


def postpone(iid):
    """Set an item aside for later: it is skipped until requeued. A running one is stopped and keeps its answers."""
    with _tx() as con:
        x = _row(con, iid)
        if x["state"] == "waiting":
            con.execute("UPDATE queue_item SET state = 'postponed', postponed_at = ? WHERE id = ?", (time.time(), x["id"]))
            return
        if x["state"] != "running":
            raise ValueError(f"item is {x['state']}")
    _interrupt(iid, "postpone")


def requeue(iid, estimate=None):
    """Put a postponed (or interrupted) item back in line at its old place; its next run reuses the answers it
    already has."""
    with _tx() as con:
        x = _row(con, iid)
        if x["state"] not in ("postponed", "interrupted"):
            raise ValueError(f"item is {x['state']}, not postponed")
        con.execute("UPDATE queue_item SET state = 'waiting', requeued_at = ?, finished_at = NULL, rc = NULL,"
                    " stop_asked = NULL, estimate = COALESCE(?, estimate) WHERE id = ?",
                    (time.time(), json.dumps(estimate) if estimate else None, x["id"]))
        x = shape(_row(con, x["id"]))
    start_worker()
    return x


def cancel(iid):
    """Stop an item for good. A waiting or postponed one is cancelled; a running one is interrupted and keeps its
    answers. A finished one is taken off the list (its row stays: runs point at it)."""
    with _tx() as con:
        x = _row(con, iid)
        if x["state"] in ("waiting", "postponed"):
            con.execute("UPDATE queue_item SET state = 'cancelled', finished_at = ? WHERE id = ?",
                        (time.time(), x["id"]))
            return
        if x["state"] in FINISHED:
            con.execute("UPDATE queue_item SET removed_at = ? WHERE id = ?", (time.time(), x["id"]))
            return
        if x["state"] != "running":
            raise ValueError(f"item is {x['state']}")
    _interrupt(iid, "cancel")


def retry(iid):
    """Queue an item again, as a new item. A failed or interrupted one is taken off the list, since the new item replaces
    it; when the new one is refused, it stays."""
    con = connect()
    try:
        x = _row(con, iid)
    finally:
        con.close()
    if x["kind"] == "study":
        new = add_explore(x["study"], x["notes"])
    elif x["kind"] == "parallel":
        new = add_parallel(x["parallel"], x["notes"])
    elif x["kind"] == "pause":
        new = add_pause(x["notes"])
    else:
        new = add(x["suite"], x["config"], x["reps"], x["notes"])
    with _tx() as con:
        con.execute("UPDATE queue_item SET removed_at = ? WHERE id = ? AND state IN ('failed', 'interrupted')",
                    (time.time(), x["id"]))
    return new


def pause():
    """Pause the queue: nothing new starts until resume. The running item finishes."""
    with _tx() as con:
        con.execute("UPDATE queue_control SET paused = 1, changed_at = ? WHERE id = 1", (time.time(),))


def resume():
    """The queue goes on after a pause; a worker starts if something waits."""
    with _tx() as con:
        con.execute("UPDATE queue_control SET paused = 0, changed_at = ? WHERE id = 1", (time.time(),))
    start_worker()


def stop():
    """Pause the queue and stop the running item now. It goes back in line at its place, so resume continues it. Returns
    its id, or None when none was running."""
    pause()
    con = connect(readonly=True)
    try:
        r = con.execute("SELECT id FROM queue_item WHERE state = 'running' AND removed_at IS NULL"
                        " ORDER BY position LIMIT 1").fetchone()
    finally:
        con.close()
    if r:
        _interrupt(r[0], "requeue")
    return r[0] if r else None


def worker_alive(q):
    """A worker holds the worker lease (read()'s `worker`)."""
    return (q.get("worker") or {}).get("expires", 0) > time.time()


def start_worker() -> str:
    """Start a worker when there is work for one and none runs: "started", "already running", "paused" or "nothing
    to run". The queue's own actions call it (add, requeue, retry, resume); `evalkit queue start` and the dashboard's
    button too, after a reboot or a crash."""
    con = connect(readonly=True)
    try:
        if holder("worker", con=con):
            return "already running"
        if not _needs_work(con):
            return "paused" if _is_paused(con) else "nothing to run"
    finally:
        con.close()
    _spawn()
    return "started"


def _spawn() -> int:
    """Start `evalkit queue work` in a session of its own, so it outlives whoever started it (a command, the
    dashboard), its output appended to data/logs/queue-worker.log. A thread waits for it: a starter that lives on (the
    dashboard) keeps no zombie, which would count as alive and hold the worker lease. Returns its pid."""
    LOGDIR.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k != ITEM_ENV}
    with open(LOGDIR / "queue-worker.log", "a") as log:
        p = subprocess.Popen([str(EVALKIT), "queue", "work"], cwd=paths.CHECKOUT, stdout=log, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, start_new_session=True, env={**env, "EVALKIT_ROOT": str(ROOT)})
    threading.Thread(target=p.wait, daemon=True, name="queue-worker-wait").start()
    return p.pid


# ---------- the worker ----------

def _stop_kept():
    """Stop the model servers nobody uses: the one a collection left running, and any whose run was killed
    outright."""
    from .runner import stop_kept
    try:
        stop_kept(LOGDIR.parent)
    except sqlite3.OperationalError as e:
        if not busy(e):
            raise
        print(f"could not stop the kept server: {e}", flush=True)   # the database stayed locked: the next idle poll


def _clear_dead(con):
    """Delete the leases whose holder process is gone (killed or crashed), so the views' `live` shows it at once."""
    for r in con.execute("SELECT resource, holder_pid, acquired_at FROM lease").fetchall():
        if not alive(r["holder_pid"]):
            con.execute("DELETE FROM lease WHERE resource = ? AND holder_pid = ? AND acquired_at = ?", tuple(r))


def _end(x, rc) -> tuple[str, dict]:
    """What becomes of an item whose process ended: its state and the columns that go with it. How its process said
    it ended (queue_item.outcome, written as it let the GPU go) decides. Without one (it never took the GPU, or was
    killed outright) its exit code does: 0 done, killed by a signal or unknown (None) interrupted, any other failed.
    What was asked of it (stop_asked) wins over all but done."""
    o = x["outcome"] or ("done" if rc == 0 else
                         "interrupted" if rc is None or rc < 0 else "failed")
    now = time.time()
    if o == "done":
        return "done", {"finished_at": now}
    if x["stop_asked"] == "postpone":
        return "postponed", {"postponed_at": now, "stop_asked": None}
    if x["stop_asked"] == "requeue":
        return "waiting", {"requeued_at": now, "stop_asked": None}
    if x["stop_asked"] == "cancel":
        return "cancelled", {"finished_at": now}
    return o, {"finished_at": now}           # failed or interrupted (requeue runs it again)


def _reap(con, mine=None):
    """Each item left running that nobody holds the GPU for (_orphans) gets the end its process recorded, or
    interrupted."""
    for x in _orphans(con, mine):
        state, extra = _end(x, None)
        sets = {"state": state, "pid": None, **extra}
        con.execute(f"UPDATE queue_item SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
                    (*sets.values(), x["id"]))


def _command(x):
    if x["kind"] == "study":
        cmd = [str(EVALKIT), "explore", x["study"]]
    elif x["kind"] == "parallel":
        cmd = [str(EVALKIT), "parallel", x["parallel"]]
    else:
        cmd = [str(EVALKIT), "run", "-s", x["suite"], "-c", x["config"], "--sync"]
    if x["reps"]:
        cmd += ["--reps", str(x["reps"])]
    if x["notes"]:
        cmd += ["--notes", x["notes"]]
    return cmd


def _start_next(me):
    """Start the first waiting item when the queue is not paused and the GPU is free: reserve the GPU for it and
    start its process. Returns (item, process, log file, reservation) or None. A pause it reaches is done and
    pauses the queue: (item, None, None, None)."""
    with _tx() as con:
        _clear_dead(con)
        _reap(con)
        if _is_paused(con):
            return None
        nxt = next((x for x in _line(con) if x["state"] == "waiting"), None)
        if not nxt:
            return None
        if nxt["kind"] == "pause":
            if holder("gpu", con=con):
                return None   # a run started outside the queue: its power-off would cut it short
            now = time.time()
            con.execute("UPDATE queue_item SET state = 'done', outcome = 'done', finished_at = ? WHERE id = ?",
                        (now, nxt["id"]))
            con.execute("UPDATE queue_control SET paused = 1, changed_at = ? WHERE id = 1", (now,))
            return nxt, None, None, None
        res = Lease(db_file(), "gpu", "queue_item", queue_item_id=nxt["id"], pid=me)
        if not res.take(con=con):
            return None   # someone holds the GPU: wait
        LOGDIR.mkdir(parents=True, exist_ok=True)
        log = LOGDIR / f"queue-item-{nxt['id']}.log"
        cmd = _command(nxt)
        lf = open(log, "a")  # a requeued item adds to the log of its earlier runs
        what = (f"study {nxt['study']}" if nxt["kind"] == "study" else
                f"parallel test {nxt['parallel']}" if nxt["kind"] == "parallel" else f"{nxt['suite']} {nxt['config']}")
        lf.write(f"=== {time.strftime('%F %T')} {what}{' (resumed)' if nxt['starts'] else ''}\n$ {' '.join(cmd)}\n")
        lf.flush()
        p = subprocess.Popen(cmd, cwd=ROOT, stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             start_new_session=True,
                             env={**os.environ, "EVALKIT_ROOT": str(ROOT), ITEM_ENV: str(nxt["id"])})
        con.execute("UPDATE queue_item SET state = 'running', started_at = ?, pid = ?, starts = starts + 1, log = ?,"
                    " outcome = NULL WHERE id = ?",
                    (res.acquired, p.pid, str(log.relative_to(ROOT) if log.is_relative_to(ROOT) else log), nxt["id"]))
    res.keep_renewed(quiet=True)   # until the item's process takes it over
    print(f"{time.strftime('%T')} start #{nxt['id']} {what} (pid {p.pid})", flush=True)
    return nxt, p, lf, res


def _finish(iid, rc):
    """The item's process ended with exit code rc: done, postponed, back in line, cancelled, interrupted or failed
    (_end). The GPU reserved for it is free again."""
    with _tx() as con:
        x = _row(con, iid)
        state, extra = _end(x, rc)
        sets = {"state": state, "ran_s": (x["ran_s"] or 0) + time.time() - x["started_at"],
                "rc": None if state == "waiting" else rc, "pid": None, **extra}
        con.execute(f"UPDATE queue_item SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?", (*sets.values(), iid))
        con.execute("DELETE FROM lease WHERE resource = 'gpu' AND queue_item_id = ?", (iid,))
    print(f"{time.strftime('%T')} {state} #{iid} rc={rc}", flush=True)


def _code():
    """The checkout's code as the worker compares it between items: its commit and its uncommitted changes."""
    from .code_state import code_state
    st = code_state(paths.CHECKOUT)
    return st["commit"], st["diff_sha"]


def work(poll=3, stop_when=None, code=_code):
    """The worker: start the waiting items one at a time, and stop when nothing is left to start (none waits, or the
    queue is paused). While another worker holds the worker lease it waits, as long as there is work; one whose
    process is gone frees it at once. Returns RESTART when the code (code()) changed after an item, None otherwise.
    stop_when (a threading.Event) ends the loop between polls."""
    me = os.getpid()
    done = stop_when.is_set if stop_when else (lambda: False)
    wl, told = Lease(db_file(), "worker", "worker"), None
    while not wl.take():
        if done() or not needs_work():
            return None
        h = holder("worker")
        if h and h["holder_pid"] != told:
            print(f"another worker is running ({describe(h)}): waiting until it stops", flush=True)
            told = h["holder_pid"]
        time.sleep(poll)
    wl.keep_renewed()
    off = None   # the power-off of the pause that was reached last
    started_on = code()
    print(f"{time.strftime('%F %T')} queue worker {me} on {db_file()}", flush=True)
    try:
        while not done() and wl.ours():
            started = _start_next(me)
            if not started:
                if holder("gpu") is None:
                    _stop_kept()   # nothing to start and nobody on the GPU: free it
                if not needs_work() and wl.release_if(lambda con: not _needs_work(con)
                                                      and not (off and holder("gpu", con=con))):
                    print(f"{time.strftime('%T')} nothing left to start: the worker stops", flush=True)
                    if off and is_paused():   # not resumed since
                        print(f"{time.strftime('%T')} " + (
                            "powering off in a minute (`sudo shutdown -c` stops it)" if poweroff.fire(ROOT, off) else
                            "the power-off is no longer authorized (a reboot ends it): the machine stays on"), flush=True)
                    return None
                time.sleep(poll)
                continue
            x, p, lf, res = started
            off = x["poweroff"]   # a run has none: the queue went on
            if x["kind"] == "pause":
                print(f"{time.strftime('%T')} reached pause #{x['id']}: the queue is paused", flush=True)
                continue
            while p.poll() is None:
                time.sleep(poll)
            res.release()   # the reservation, when the item's process never took it over
            lf.close()
            _finish(x["id"], p.returncode)
            if code() != started_on:
                print(f"{time.strftime('%T')} evalkit's code changed: the worker starts again on it", flush=True)
                return RESTART
        if not done():
            print("another worker took the worker lease (this one was stopped too long): this one stops", flush=True)
    finally:
        wl.release()
    return None

