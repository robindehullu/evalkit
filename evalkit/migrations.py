"""Numbered migrations: `evalkit migrate` is the only code that changes the shape of the database.

Each step has a number, the schema version it brings the database to. `migrate` applies the steps above the
database's `meta.schema_version` in order, and writes each step's number when that step is done; `db.connect` refuses
a database whose version is not `LATEST`. Every step is idempotent and checks the state it changes (does the column
exist, are rows still in the old shape), never a date or a marker of its own: run twice, the second run changes
nothing.

A new database is schema 0. Step 11 writes the tables of `db.SCHEMA`. Step 12 drops columns and tables that no
reader uses, on a database that reached schema 11 with the code before this squash. Step 13 adds
`explore_candidate.out_code`. Step 14
rehashes config versions without the engine build. A database older than schema 11 is refused: migrate it with an evalkit checkout that
still has those steps (`spike/migrations-1-11`), then migrate with this code.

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
import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import db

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
            f" evalkit checkout that still has those steps (branch spike/migrations-1-11), then run `evalkit migrate`"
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


LATEST = max(STEPS)
