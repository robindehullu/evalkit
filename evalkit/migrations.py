"""Numbered migrations: `evalkit migrate` is the only code that changes the shape of the database.

Each step has a number, the schema version it brings the database to. `migrate` applies the steps above the
database's `meta.schema_version` in order, and writes each step's number when that step is done; `db.connect` refuses
a database whose version is not `LATEST`. Every step is idempotent and checks the state it changes (does the column
exist, are rows still in the old shape), never a date or a marker of its own: run twice, the second run changes
nothing.

A new database is schema 0. Step 11 writes the tables of `db.SCHEMA`. Step 12 drops columns and tables that no
reader uses, on a database that reached schema 11 with the code before this squash. Step 13 adds
`explore_candidate.out_code`. Step 14
rehashes config versions without the engine build. Step 15 adds the parallel tests' tables and rebuilds `queue_item`
and `lease` for them; step 17 rebuilds `queue_item` for its holds, and step 18 rebuilds it and `queue_control`
for the words pause (the queue) and postpone (an item). Step 19 adds `config.thinking`, step 20 `config.languages`, step 21
`sample.ended_by`, step 22 `sample.outdated_limit`, and takes the reply caps out of the answer key, step 24
`version_kept`; step 25 marks more answers in `outdated_limit`. A database older than schema 11 is refused: migrate it with
an evalkit checkout that still has those steps (commit b8ad32e), then migrate with this code.

Adding a migration (take the next free number, one above the highest step below):
  @step(N, "what it changes, in a few words")
  def _something(con):
      if <the state is already there>:   # checked by state: a column, a table, rows in the old shape
          return {}
      con.execute("ALTER TABLE ...")
      return {"rows changed": n}
`migrate` runs it inside one transaction (BEGIN IMMEDIATE ... COMMIT, the version written in it), so a failure
leaves the database at the version before. A step that has to manage its own transaction (PRAGMA foreign_keys,
which SQLite only changes outside one) passes own_transaction=True and writes its version itself (stamp). Then
document the new shape in SCHEMA.md, and add a test that runs the step on a database at the version before.

No step runs while a process holds the GPU lease (runqueue.Lease), since code from before the step could still be
writing the old shape (UnfinishedRuns). A run that crashed holds no lease once it has expired, so it does not stop a
migration.
"""
import contextlib
import json
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import db, harness, stream, suites

IGNORE_RUNS = "EVALKIT_MIGRATE_IGNORE_RUNS"   # run ids the migration may leave unfinished (crashed runs)
BASELINE = 11


@dataclass(frozen=True)
class Step:
    version: int
    title: str
    apply: Callable
    own_transaction: bool = False


STEPS: dict[int, Step] = {}


def step(version: int, title: str, own_transaction: bool = False):
    def register(fn):
        assert version not in STEPS, f"two migration steps numbered {version}"
        STEPS[version] = Step(version, title, fn, own_transaction)
        return fn
    return register


class UnfinishedRuns(RuntimeError):
    """A migration would run while runs are unfinished: code from before it may still be writing."""

    def __init__(self, run_ids, version=None, holder=None):
        self.run_ids, self.holder = run_ids, holder
        ids = ",".join(map(str, run_ids))
        if holder:
            from . import runqueue
            msg = (f"{runqueue.describe(holder)} holds the GPU: the database moves to schema {version or LATEST} only"
                   " when no run is going, because a run on older evalkit code would keep writing the old shape. Let"
                   " it finish or stop it (`evalkit queue stop`)")
        else:
            msg = (f"runs {ids} are unfinished (status running): the database moves to schema {version or LATEST} only"
                   " when no run is going, because a run on older evalkit code would keep writing the old shape. Let"
                   f" them finish or stop them. If they crashed and will never finish, run this once with"
                   f" {IGNORE_RUNS}={ids}.")
        super().__init__(msg)


class OldSchema(RuntimeError):
    """The database is older than the squashed baseline: migrate it with an older checkout first."""

    def __init__(self, have: int):
        self.have = have
        super().__init__(
            f"this database is at schema {have}, older than the baseline (schema {BASELINE}). Migrate it with an"
            f" evalkit checkout that still has those steps (`git checkout b8ad32e`), then run `evalkit migrate`"
            " with this code")


def refuse_while_running(con, version=None):
    """UnfinishedRuns while a process holds the GPU lease (runqueue.held)."""
    from . import runqueue
    if con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'lease'").fetchone():
        r = con.execute("SELECT * FROM lease WHERE resource = 'gpu'").fetchone()
        h = dict(zip(r.keys(), tuple(r))) if r else None
        if h and runqueue.held(h):
            raise UnfinishedRuns([h["run_id"]] if h["run_id"] is not None else [], version, h)
        return
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'run'").fetchone():
        return
    running = [r[0] for r in con.execute("SELECT id FROM run WHERE status = 'running' ORDER BY id")]
    allowed = {int(x) for x in os.environ.get(IGNORE_RUNS, "").replace(",", " ").split()}
    if [r for r in running if r not in allowed]:
        raise UnfinishedRuns(running, version)


def stamp(con, version: int):
    con.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    con.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(version),))


def _tables(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _columns(con, table: str) -> set[str]:
    if table not in _tables(con):
        return set()
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


def pending(con) -> list[Step]:
    """The steps `migrate` would apply, in order. OldSchema when the database is older than the baseline."""
    have = db.schema_version(con)
    if have > LATEST:
        return []
    if have == 0 and not (_tables(con) - {"meta"}):
        return [STEPS[v] for v in sorted(STEPS)]
    if have < BASELINE:
        raise OldSchema(have)
    return [STEPS[v] for v in sorted(STEPS) if v > have]


def migrate(con, log=print) -> list[tuple[int, dict]]:
    """Apply the pending steps, then refresh what the code defines and the database stores: the codes
    (db.seed_codes) and the views (views.create_views), each only when it differs. A database already up to date
    is not written. Returns [(version, {what: rows changed})]."""
    from . import views
    if db.schema_version(con) > LATEST:   # its views and codes are a newer code's: leave them
        raise db.SchemaMismatch(db.db_path(con), db.schema_version(con), LATEST)
    steps = pending(con)
    if steps:
        refuse_while_running(con)
    done = []
    for s in steps:
        if s.own_transaction:
            n = s.apply(con) or {}
            if db.schema_version(con) < s.version:   # the state was already there: nothing to do but the stamp
                stamp(con, s.version)
                con.commit()
        else:
            con.commit()
            con.execute("BEGIN IMMEDIATE")
            try:
                refuse_while_running(con, s.version)
                n = s.apply(con) or {}
                stamp(con, s.version)
                con.execute("COMMIT")
            except BaseException:
                con.execute("ROLLBACK")
                raise
        done.append((s.version, n))
        changed = {k: v for k, v in n.items() if v}
        log(f"schema {s.version}: {s.title}" + (f" ({', '.join(f'{k} {v}' for k, v in changed.items())})" if changed else ""))
    if db.codes_missing(con):
        db.seed_codes(con)
    if not views.stored_current(con):
        views.create_views(con)
        log("views refreshed")
    con.commit()
    return done


def migrated(path: Path, log=lambda *a: None):
    """A connection for writing (db.connect) to the database at path, created and migrated first when needed. For
    `evalkit migrate`, new databases and tests."""
    con = db.open_raw(path)
    try:
        migrate(con, log)
    finally:
        con.close()
    return db.connect(path)


def status(path: Path) -> dict:
    """{version, latest, pending: [(version, title)]} of the database at path, read-only; nothing is applied. Codes
    to add to a database at this code's schema are pending too, with version None."""
    if not path.exists():
        return {"version": 0, "latest": LATEST, "pending": [(s.version, s.title) for s in STEPS.values()]}
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        try:
            todo = [(s.version, s.title) for s in pending(con)]
        except OldSchema as e:
            return {"version": db.schema_version(con), "latest": LATEST, "pending": [(None, str(e))]}
        if db.schema_version(con) == LATEST and db.codes_missing(con):
            todo.append((None, f"add the codes {', '.join(db.codes_missing(con))}"))
        return {"version": db.schema_version(con), "latest": LATEST, "pending": todo}
    finally:
        con.close()


def _statements(sql: str):
    """The statements of a script, one by one (executescript would commit the transaction they belong to)."""
    buf = ""
    for line in sql.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            yield buf.strip()
            buf = ""
    assert not buf.strip(), f"incomplete statement: {buf[:200]}"


def _drop_views(con):
    for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'view'").fetchall():
        con.execute(f'DROP VIEW IF EXISTS "{name}"')


@step(BASELINE, "the tables of schema 11")
def _baseline(con) -> dict:
    """A new database gets db.SCHEMA. A database already at schema 11 keeps its tables."""
    if "sample" in _tables(con):
        return {}
    for sql in _statements(db.SCHEMA):
        con.execute(sql)
    db.seed_codes(con)
    if not con.execute("SELECT 1 FROM queue_control WHERE id = 1").fetchone():
        con.execute("INSERT INTO queue_control (id, on_hold, changed_at) VALUES (1, 0, NULL)")
    return {"tables added": 1}


@step(12, "drop columns and tables with no reader")
def _cleanup(con) -> dict:
    """Schema 12: drop what nothing reads, fold config_support into config, and treat a missing is_current as 0.
    Checked by state: leftover tables and columns, config.vision missing."""
    n = {}
    _drop_views(con)
    cols = _columns(con, "config")
    if "vision" not in cols:
        con.execute("ALTER TABLE config ADD COLUMN vision INTEGER NOT NULL DEFAULT 0")
        con.execute("ALTER TABLE config ADD COLUMN context INTEGER")
        n["columns added"] = n.get("columns added", 0) + 2
    if "config_support" in _tables(con):
        con.execute("""UPDATE config SET
            vision = COALESCE((SELECT vision FROM config_support s WHERE s.name = config.name), vision),
            context = COALESCE((SELECT context FROM config_support s WHERE s.name = config.name), context)""")
        # a yaml that never ran has config_support and no config row: sync writes those after this step
        con.execute("DROP TABLE config_support")
        n["tables dropped"] = n.get("tables dropped", 0) + 1
    for table in ("task_label", "setup_rekey", "accepted_build"):
        if table in _tables(con):
            con.execute(f"DROP TABLE {table}")
            n["tables dropped"] = n.get("tables dropped", 0) + 1
    drops = (
        ("config_version_info", "imported"),
        ("task", "current_version_id"),
        ("run", "suite_spec"),
        ("run", "foreign_vram_mib"),
    )
    for table, col in drops:
        if col in _columns(con, table):
            con.execute(f"ALTER TABLE {table} DROP COLUMN {col}")
            n["columns dropped"] = n.get("columns dropped", 0) + 1
    gone = con.execute("DELETE FROM meta WHERE key IN ('hash_rules_v2', 'hash_rules_v3', 'hash_rules_v4',"
                       " 'config_versions')").rowcount
    if gone:
        n["meta keys dropped"] = gone
    if "is_current" in _columns(con, "config_version"):
        filled = con.execute("UPDATE config_version SET is_current = 0 WHERE is_current IS NULL").rowcount
        if filled:
            n["is_current filled"] = filled
    return n


@step(13, "store why a study candidate is out as a code")
def _out_code(con) -> dict:
    """Schema 13: explore_candidate.out_code. Old rows get a code from the stored reason once; later writes set both."""
    n = {}
    if "out_code" not in _columns(con, "explore_candidate"):
        con.execute("ALTER TABLE explore_candidate ADD COLUMN out_code TEXT")
        n["columns added"] = 1
    filled = 0
    for row in con.execute("SELECT id, out_reason FROM explore_candidate WHERE out_reason IS NOT NULL AND out_code IS NULL"):
        code = _code_of_reason(row["out_reason"])
        if code:
            con.execute("UPDATE explore_candidate SET out_code = ? WHERE id = ?", (code, row["id"]))
            filled += 1
    if filled:
        n["codes filled"] = filled
    return n


def _code_of_reason(reason: str) -> str | None:
    """The out_code a stored out_reason stood for, for rows written before schema 13."""
    if reason.startswith("dropped"):
        return "dropped"
    if reason.startswith("failed"):
        return "failed"
    if reason.startswith("same as"):
        return "same_as"
    if reason.startswith("beaten by"):
        return "beaten_by"
    if reason.startswith("not clearly faster"):
        return "not_faster"
    return None


@step(14, "leave the engine build out of config version hashes")
def _build_out_of_identity(con) -> dict:
    """Schema 14: config_version.hash by db.config_hash, which no longer covers the build. Rows still hashed with the
    build are rehashed. Versions of one config that differ in the build alone share the new hash: the current one (else
    the newest) takes it, the others keep their old hash and stay as history."""
    groups = {}
    for r in con.execute("SELECT cv.id, cv.hash, cv.spec, cv.version, cv.is_current, c.name FROM config_version cv"
                         " JOIN config c ON c.id = cv.config_id").fetchall():
        spec = json.loads(r["spec"])
        old = db.sha({"config": r["name"], "setup": {k: v for k, v in spec.items() if k not in db.NOT_SETUP}})
        new = db.config_hash(r["name"], spec)
        if r["hash"] == old != new:
            groups.setdefault(new, []).append((r["is_current"] or 0, r["version"], r["id"]))
    n = 0
    for new, rows in groups.items():
        if not db.version_for(con, new):
            con.execute("UPDATE config_version SET hash = ? WHERE id = ?", (new, max(rows)[2]))
            n += 1
    return {"versions rehashed": n} if n else {}


PARALLEL_TABLES = """
CREATE TABLE parallel_run (                -- one run of a parallel test (parallel/<name>.yaml)
  id INTEGER PRIMARY KEY, test TEXT NOT NULL, test_hash TEXT NOT NULL, spec TEXT NOT NULL,
  environment_id INTEGER REFERENCES environment(id), evalkit_commit TEXT, evalkit_dirty INTEGER,
  evalkit_diff_sha TEXT, argv TEXT, notes TEXT, started_at REAL NOT NULL, finished_at REAL, status TEXT NOT NULL,
  queue_item_id INTEGER REFERENCES queue_item(id)
);
CREATE TABLE parallel_setup (              -- one config of a run, as its server is started for the highest level
  id INTEGER PRIMARY KEY, parallel_run_id INTEGER NOT NULL REFERENCES parallel_run(id), position INTEGER NOT NULL,
  config TEXT NOT NULL, hash TEXT, spec TEXT, engine_build TEXT, load_s REAL, server_log TEXT,
  served_parallel INTEGER,                 -- requests its server takes at once; NULL: it does not say
  outcome TEXT,                            -- parallel.OUTCOMES; NULL: not finished
  detail TEXT,                             -- the error's words, for people
  UNIQUE (parallel_run_id, config)
);
CREATE TABLE parallel_request (            -- one request of one client
  id INTEGER PRIMARY KEY, parallel_setup_id INTEGER NOT NULL REFERENCES parallel_setup(id), workload TEXT NOT NULL,
  level INTEGER NOT NULL, n INTEGER NOT NULL, client INTEGER NOT NULL,
  started_at REAL NOT NULL, ttft_s REAL, wall_s REAL NOT NULL,
  prompt_tokens INTEGER, cached_tokens INTEGER, gen_tokens INTEGER,
  error_kind TEXT REFERENCES error_kind(kind), error_detail TEXT,
  vram_peak_mib INTEGER, gpu_power_avg_w REAL,
  UNIQUE (parallel_setup_id, workload, level, n)
);
"""
QUEUE_ITEM_15 = """
CREATE TABLE queue_item_15 (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  kind        TEXT NOT NULL CHECK (kind IN ('suite_run', 'study', 'parallel')),
  suite       TEXT, config TEXT, study TEXT, parallel TEXT, reps INTEGER, notes TEXT,
  state       TEXT NOT NULL CHECK (state IN ('waiting', 'paused', 'running', 'done', 'failed', 'cancelled',
                                             'interrupted')),
  position    INTEGER NOT NULL,
  front       INTEGER NOT NULL DEFAULT 0,
  stop_asked  TEXT CHECK (stop_asked IN ('pause', 'cancel')),
  pid         INTEGER,
  added_at    REAL NOT NULL, started_at REAL, finished_at REAL, paused_at REAL, resumed_at REAL, held_at REAL,
  starts      INTEGER NOT NULL DEFAULT 0, ran_s REAL, rc INTEGER,
  outcome     TEXT CHECK (outcome IN ('done', 'held', 'failed', 'interrupted')),
  log         TEXT, estimate TEXT, removed_at REAL
)"""
LEASE_15 = """
CREATE TABLE lease_15 (
  resource    TEXT PRIMARY KEY CHECK (resource IN ('gpu', 'worker')),
  holder_pid  INTEGER NOT NULL,
  purpose     TEXT NOT NULL CHECK (purpose IN ('queue_item', 'run', 'study', 'survey', 'parallel', 'worker')),
  queue_item_id INTEGER REFERENCES queue_item(id),
  run_id      INTEGER REFERENCES run(id),
  explore_run_id INTEGER REFERENCES explore_run(id),
  parallel_run_id INTEGER REFERENCES parallel_run(id),
  acquired_at REAL NOT NULL, renewed_at REAL NOT NULL, expires_at REAL NOT NULL
)"""


def _rebuild(con, table: str, create: str, values: dict[str, str] | None = None, dropped=()):
    """Give `table` the definition `create`, which makes it under a temporary name: copy every row, drop the old
    table, rename. A column gets what the old table has under its name, or the SQL that `values` gives for it. An old
    column the new table lacks is an error unless `dropped` names it. For what ALTER TABLE cannot change (a CHECK),
    inside _rebuilding, and with no view left, since a rename checks every view. The next id of an AUTOINCREMENT table
    stays what it was."""
    new = re.search(r"CREATE TABLE (\w+)", create)[1]
    seq = con.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)).fetchone()
    values = {**{c: c for c in _columns(con, table) if c not in dropped}, **(values or {})}
    indexes = [r[0] for r in con.execute("SELECT sql FROM sqlite_master WHERE type = 'index' AND tbl_name = ?"
                                         " AND sql IS NOT NULL", (table,))]
    con.execute(create)
    con.execute(f"INSERT INTO {new} ({', '.join(values)}) SELECT {', '.join(values.values())} FROM {table}")
    con.execute(f"DROP TABLE {table}")
    con.execute(f"ALTER TABLE {new} RENAME TO {table}")
    for sql in indexes:
        con.execute(sql)
    if seq:   # dropping the table forgot it, and ids are never reused
        con.execute("DELETE FROM sqlite_sequence WHERE name IN (?, ?)", (table, new))
        con.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, seq[0]))


@contextlib.contextmanager
def _rebuilding(con, version: int):
    """The transaction of a step that rebuilds tables, with foreign keys off (only possible outside a transaction), so
    dropping a table other tables point at neither fails nor touches their rows. Checks that no reference broke, and
    stamps `version`; a failure leaves the database as it was."""
    con.commit()
    con.execute("PRAGMA foreign_keys = OFF")
    try:
        con.execute("BEGIN IMMEDIATE")
        refuse_while_running(con, version)
        broken = _broken_references(con)
        yield
        if _broken_references(con) != broken:
            raise RuntimeError("rebuilding the tables broke a foreign key: nothing was changed")
        stamp(con, version)
        con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.execute("PRAGMA foreign_keys = ON")


@step(15, "the parallel tests' tables, queue items and lease", own_transaction=True)
def _parallel(con) -> dict:
    """Schema 15: tables parallel_run, parallel_setup and parallel_request; queue_item takes kind `parallel` and its
    test's name; lease takes purpose `parallel` and its parallel_run_id. The two CHECK lists make the last two a
    rebuild."""
    n = {}
    with _rebuilding(con, 15):
        if "parallel_run" not in _tables(con):
            for sql in _statements(PARALLEL_TABLES):
                con.execute(sql)
            n["tables added"] = 3
        if "parallel" not in _columns(con, "queue_item"):
            _drop_views(con)   # `migrate` stores them again
            _rebuild(con, "queue_item", QUEUE_ITEM_15)
            n["tables rebuilt"] = 1
        if "parallel_run_id" not in _columns(con, "lease"):
            _drop_views(con)
            _rebuild(con, "lease", LEASE_15)
            n["tables rebuilt"] = n.get("tables rebuilt", 0) + 1
    return n


DURATION_TABLES = ("sample", "explore_measure", "parallel_request")


@step(16, "name how long something took duration_s")
def _duration(con) -> dict:
    """Schema 16: column `wall_s` of the answers, the study probes and the parallel requests is `duration_s`."""
    old = [t for t in DURATION_TABLES if "wall_s" in _columns(con, t)]
    if not old:
        return {}
    _drop_views(con)   # a rename checks every view, and the stored ones read the old name; `migrate` stores them again
    for table in old:
        con.execute(f"ALTER TABLE {table} RENAME COLUMN wall_s TO duration_s")
    return {"columns renamed": len(old)}


QUEUE_ITEM_17 = """
CREATE TABLE queue_item_17 (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  kind        TEXT NOT NULL CHECK (kind IN ('suite_run', 'study', 'parallel', 'hold')),
  suite       TEXT, config TEXT, study TEXT, parallel TEXT,
  poweroff    TEXT,                        -- a hold that powers the machine off: the token of its authorization
  reps        INTEGER, notes TEXT,
  state       TEXT NOT NULL CHECK (state IN ('waiting', 'paused', 'running', 'done', 'failed', 'cancelled',
                                             'interrupted')),
  position    INTEGER NOT NULL,
  front       INTEGER NOT NULL DEFAULT 0,
  stop_asked  TEXT CHECK (stop_asked IN ('pause', 'cancel')),
  pid         INTEGER,
  added_at    REAL NOT NULL, started_at REAL, finished_at REAL, paused_at REAL, resumed_at REAL, held_at REAL,
  starts      INTEGER NOT NULL DEFAULT 0, ran_s REAL, rc INTEGER,
  outcome     TEXT CHECK (outcome IN ('done', 'held', 'failed', 'interrupted')),
  log         TEXT, estimate TEXT, removed_at REAL
)"""


@step(17, "the queue takes holds, which can power the machine off", own_transaction=True)
def _hold(con) -> dict:
    """Schema 17: queue_item takes kind `hold` and has column `poweroff`. The CHECK list makes it a rebuild."""
    if "poweroff" in _columns(con, "queue_item"):
        return {}
    with _rebuilding(con, 17):
        _drop_views(con)   # `migrate` stores them again
        _rebuild(con, "queue_item", QUEUE_ITEM_17)
    return {"tables rebuilt": 1}


QUEUE_ITEM_18 = """
CREATE TABLE queue_item_18 (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  kind        TEXT NOT NULL CHECK (kind IN ('suite_run', 'study', 'parallel', 'pause')),
  suite       TEXT, config TEXT, study TEXT, parallel TEXT,
  poweroff    TEXT,                        -- a pause that powers the machine off: the token of its authorization
  reps        INTEGER, notes TEXT,
  state       TEXT NOT NULL CHECK (state IN ('waiting', 'postponed', 'running', 'done', 'failed', 'cancelled',
                                             'interrupted')),
  position    INTEGER NOT NULL,
  front       INTEGER NOT NULL DEFAULT 0,
  stop_asked  TEXT CHECK (stop_asked IN ('postpone', 'requeue', 'cancel')),
  pid         INTEGER,
  added_at    REAL NOT NULL, started_at REAL, finished_at REAL, postponed_at REAL, requeued_at REAL,
  starts      INTEGER NOT NULL DEFAULT 0, ran_s REAL, rc INTEGER,
  outcome     TEXT CHECK (outcome IN ('done', 'failed', 'interrupted')),
  log         TEXT, estimate TEXT, removed_at REAL
)"""
QUEUE_CONTROL_18 = """
CREATE TABLE queue_control_18 (   -- the queue as a whole: one row
  id          INTEGER PRIMARY KEY CHECK (id = 1),
  paused      INTEGER NOT NULL DEFAULT 0,   -- 1: nothing new starts, the running item finishes
  changed_at  REAL
)"""


@step(18, "the queue is paused, an item is postponed", own_transaction=True)
def _postpone(con) -> dict:
    """Schema 18: a hold is a pause of the queue (kind `pause`, `queue_control.paused`), and a paused item is postponed
    (its state, `stop_asked`, `postponed_at`, `requeued_at`). A stop of the queue asks `requeue`. An item that an old
    hold put back in line (outcome held, `held_at`) was interrupted and requeued."""
    if "paused" in _columns(con, "queue_control"):
        return {}
    with _rebuilding(con, 18):
        _drop_views(con)   # `migrate` stores them again
        _rebuild(con, "queue_item", QUEUE_ITEM_18, {
            "kind": "CASE kind WHEN 'hold' THEN 'pause' ELSE kind END",
            "state": "CASE state WHEN 'paused' THEN 'postponed' ELSE state END",
            "stop_asked": "CASE stop_asked WHEN 'pause' THEN 'postpone' ELSE stop_asked END",
            "outcome": "CASE outcome WHEN 'held' THEN 'interrupted' ELSE outcome END",
            "postponed_at": "paused_at", "requeued_at": "COALESCE(resumed_at, held_at)"},
            dropped=("paused_at", "resumed_at", "held_at"))
        _rebuild(con, "queue_control", QUEUE_CONTROL_18, {"paused": "on_hold"}, dropped=("on_hold",))
    return {"tables rebuilt": 2}


@step(19, "whether a config thinks before it answers")
def _thinking(con) -> dict:
    """Schema 19: config.thinking. Every config counts as thinking until the next sync writes it from the yamls, in the
    same step as the labels that no longer say it."""
    if "thinking" in _columns(con, "config"):
        return {}
    _drop_views(con)   # `migrate` stores them again
    con.execute("ALTER TABLE config ADD COLUMN thinking INTEGER NOT NULL DEFAULT 1")
    return {"columns added": 1}


@step(20, "a config has the languages its model's maker lists")
def _languages(con) -> dict:
    """Schema 20: config.languages, a JSON list. NULL = unknown until the next sync writes it from models.yaml."""
    if "languages" in _columns(con, "config"):
        return {}
    con.execute("ALTER TABLE config ADD COLUMN languages TEXT")
    return {"columns added": 1}


def _old_end(r) -> str | None:
    """How an answer from before schema 21 ended, from what its row says; None when that does not tell."""
    record = json.loads(r["extra"] or "{}").get("harness_record")
    request = json.loads(r["request"] or "{}")
    if record is None:
        return stream.ended_by(r["finish_reason"], r["gen_tokens"], request.get("max_tokens"), r["prompt_tokens"],
                               r["context"])
    stop = str(record.get("stop") or "")
    if stop in harness.ENDS:
        return harness.ENDS[stop]
    if harness.stop_end(stop) == 400:   # refused after the model had worked
        return stream.CONTEXT if "exceeds the context" in stop or "exceed_context_size_error" in stop else None
    if stop not in ("length", "reply hit token limit"):
        return None
    # The record has the tokens of the whole task, and of an agent task's last reply nothing. h2h2's cap is the module's
    # MAX_TOKENS (32768) or the suite's; h2h3's is in the record, and lies below a context of 65,536 or more.
    cap = record.get("max_reply") or (request.get("settings") or {}).get("MAX_TOKENS")
    if cap is None:
        cap = 64000 if (r["gen_tokens"] or 0) == 64000 else 32768
    tokens, prompt, context = r["gen_tokens"] or 0, r["prompt_tokens"] or 0, r["context"]
    if record.get("turns", 1) > 1 and tokens >= 250000:   # AGENT_TOKENS of h2h3: the last reply was given what was left
        return stream.AGENT_LIMIT
    if record.get("turns", 1) == 1 or tokens < cap:
        return stream.ended_by("length", tokens, cap, prompt, context)
    room = context is not None and (prompt + tokens < context or (record.get("max_reply") and context >= 65536))
    return stream.TOKEN_CAP if room else None


@step(21, "how each answer ended")
def _ended_by(con) -> dict:
    """Schema 21: sample.ended_by and the table of its codes. Answers that are no errors get theirs from their row
    once; the ones whose row does not tell stay NULL, and are counted."""
    if "ended_by" in _columns(con, "sample"):
        return {}
    _drop_views(con)   # `migrate` stores them again
    con.execute("CREATE TABLE IF NOT EXISTS ended_by (code TEXT PRIMARY KEY, meaning TEXT NOT NULL)")
    con.executemany("INSERT OR IGNORE INTO ended_by(code, meaning) VALUES (?, ?)", db.ENDED_BY.items())
    con.execute("ALTER TABLE sample ADD COLUMN ended_by TEXT REFERENCES ended_by(code)")
    ends = [(_old_end(r), r["id"]) for r in con.execute(
        "SELECT s.id, s.finish_reason, s.gen_tokens, s.prompt_tokens, s.extra, s.request,"
        " json_extract(v.spec, '$.settings.context') AS context FROM sample s"
        " JOIN config_version v ON v.id = s.config_version_id WHERE s.status = 'ok'").fetchall()]
    con.executemany("UPDATE sample SET ended_by = ? WHERE id = ?", [e for e in ends if e[0]])
    unknown = [i for e, i in ends if e is None]
    return {"answers filled": len(ends) - len(unknown),
            **({f"answers left unknown ({', '.join(map(str, unknown[:20]))}{' ...' if len(unknown) > 20 else ''})":
                len(unknown)} if unknown else {})}


def _without_caps(params: dict) -> dict:
    """Generation params without the caps on a reply that graded suites had before schema 22."""
    if params.get("grade", True) is False:   # a speed probe: its cap is part of the question
        return params
    out = {k: v for k, v in params.items() if k not in ("max_tokens", "harness_overrides")}
    overrides = {k: v for k, v in (params.get("harness_overrides") or {}).items() if k != "MAX_TOKENS"}
    return {**out, **({"harness_overrides": overrides} if overrides else {})}


H2H3_CTX = 65536   # the context h2h3 shortened every agent's history for, whatever the config's was
# answer s was held back by a limit evalkit no longer sets: a cap on its reply, less time than today's limit, or a history
# shortened for a smaller context than its config c has
LIMITED = f"""(s.ended_by = 'token_cap' OR (s.ended_by = 'time_limit' AND s.duration_s < {stream.TIME_LIMIT_S})
  OR (COALESCE(json_extract(s.extra, '$.harness_record.compactions'), 0) > 0
      AND COALESCE(json_extract(s.request, '$.settings.CTX'), {H2H3_CTX}) < c.context))"""


@step(22, "replies end at the context, not at a suite's cap")
def _no_reply_caps(con) -> dict:
    """Schema 22: the caps on a reply leave the answer key (params_hash of sample, run and suite_version; `params` keeps
    what was sent), since a reply that ended before its cap is the same reply without it. Only answers to current
    questions move: older ones never count again, and two of them can differ in nothing but the cap. sample.outdated_limit
    marks every rep of a config version's task of which a rep was held back (LIMITED), once: later answers have no such
    limit."""
    if "outdated_limit" in _columns(con, "sample"):
        return {}
    _drop_views(con)   # `migrate` stores them again
    con.execute("ALTER TABLE sample ADD COLUMN outdated_limit INTEGER NOT NULL DEFAULT 0")
    current = "task_version_id IN (SELECT id FROM task_version WHERE is_current = 1)"
    moved = 0
    for params, old in con.execute(f"SELECT DISTINCT params, params_hash FROM sample WHERE {current}").fetchall():
        new = suites.params_key(_without_caps(json.loads(params)))
        if new != old:
            moved += con.execute(f"UPDATE sample SET params_hash = ? WHERE params = ? AND params_hash = ? AND {current}",
                                 (new, params, old)).rowcount
    for sv in con.execute("SELECT id, params, params_hash FROM suite_version").fetchall():
        new = suites.params_key(_without_caps(json.loads(sv["params"])))
        if new != sv["params_hash"]:
            con.execute("UPDATE suite_version SET params_hash = ? WHERE id = ?", (new, sv["id"]))
            con.execute("UPDATE run SET params_hash = ? WHERE suite_version_id = ?", (new, sv["id"]))
    return {"answers whose key lost its cap": moved, "answers to ask again": _ask_again(con, LIMITED)}


def _ask_again(con, limited: str) -> int:
    """Mark (outdated_limit) every rep of a config version's task of which a rep s was held back: `limited`, in SQL."""
    group = "config_version_id, task_version_id, params_hash"
    ok = "status = 'ok' AND superseded_by IS NULL AND invalid_code IS NULL"
    return con.execute(
        f"UPDATE sample SET outdated_limit = 1 WHERE {ok} AND ({group}) IN (SELECT s.config_version_id,"
        " s.task_version_id, s.params_hash FROM sample s JOIN config_version v ON v.id = s.config_version_id"
        " JOIN config c ON c.id = v.config_id JOIN task_version t ON t.id = s.task_version_id"
        " WHERE s.status = 'ok' AND s.superseded_by IS NULL AND s.invalid_code IS NULL AND t.is_current = 1"
        f" AND v.provenance = 'native' AND COALESCE(json_extract(s.params, '$.grade'), 1) <> 0 AND {limited})").rowcount


@step(23, "how hard a config makes the model think")
def _effort(con) -> dict:
    """Schema 23: config.effort and config.effort_of. A config that answers without thinking is "off", also a
    retired one, which no sync writes again; the others are NULL until the next sync reads their yamls."""
    new = [c for c in ("effort", "effort_of") if c not in _columns(con, "config")]
    for c in new:
        con.execute(f"ALTER TABLE config ADD COLUMN {c} TEXT")
    if "effort" in new:
        con.execute("UPDATE config SET effort = 'off' WHERE thinking = 0")
    return {"columns added": len(new)} if new else {}


@step(24, "answers a new context does not touch can be kept")
def _version_kept(con) -> dict:
    """Schema 24: table version_kept and config_version.kept (db.keep_answers), and an index to find the reps of an
    answer (views.kept_sql). Nothing is kept until someone gives the evidence."""
    con.execute("CREATE TABLE IF NOT EXISTS version_kept (config_version_id INTEGER NOT NULL REFERENCES config_version(id),"
                " for_hash TEXT NOT NULL, reason TEXT NOT NULL, kept_at REAL NOT NULL,"
                " PRIMARY KEY (config_version_id, for_hash))")
    con.execute("CREATE INDEX IF NOT EXISTS ix_sample_version ON sample(config_version_id, task_version_id, params_hash)")
    if "kept" in _columns(con, "config_version"):
        return {}
    con.execute("ALTER TABLE config_version ADD COLUMN kept INTEGER NOT NULL DEFAULT 0")
    return {"columns added": 1}


@step(25, "agents have no limit on turns and total tokens")
def _no_agent_limits(con) -> dict:
    """Schema 25: sample.outdated_limit also marks the answers an agent's limit on turns or total tokens held back, with
    the other reps of their task. Answers made since have no such limit."""
    marked = _ask_again(con, "s.ended_by = 'agent_limit' AND NOT s.outdated_limit")
    return {"answers to ask again": marked} if marked else {}


def _broken_references(con) -> list:
    """The rows whose foreign key points at nothing."""
    return sorted(tuple(map(str, r)) for r in con.execute("PRAGMA foreign_key_check"))


LATEST = max(STEPS)
