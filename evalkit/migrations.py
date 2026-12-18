"""Numbered migrations: `evalkit migrate` is the only code that changes the shape of the database.

Each step has a number, the schema version it brings the database to. `migrate` applies the steps above the
database's `meta.schema_version` in order, and writes each step's number when that step is done; `db.connect` refuses
a database whose version is not `LATEST`. Every step is idempotent and checks the state it changes (does the column
exist, are rows still in the old shape), never a date or a marker of its own: run twice, the second run changes
nothing.

Steps before 5 were not numbered: the code of that time ran all of them on every connect and wrote its version
number whatever it had done. So a stamp below 5 says little, and a database stamped 4 or lower runs step 4 again
(it only adds what is missing). From 5 on, the stamp is written by the step that did the work.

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
migration. On a database from before the lease (schema 8), a run with status running stops it instead; crashed runs
can be named in EVALKIT_MIGRATE_IGNORE_RUNS.
"""
import json
import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import db

TRUSTED_FROM = 5   # stamps below this were written by code that ran every step on every connect
IGNORE_RUNS = "EVALKIT_MIGRATE_IGNORE_RUNS"   # run ids the migration may leave unfinished (crashed runs)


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


def refuse_while_running(con, version=None):
    """UnfinishedRuns while a process holds the GPU lease (runqueue.held). On a database without the lease table
    (before schema 9): while a run has status running, except the ones named in EVALKIT_MIGRATE_IGNORE_RUNS."""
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


def pending(con) -> list[Step]:
    """The steps `migrate` would apply, in order."""
    have = db.schema_version(con)
    first = have + 1 if have >= TRUSTED_FROM else 0
    return [STEPS[v] for v in sorted(STEPS) if v >= first]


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
        todo = [(s.version, s.title) for s in pending(con)]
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


# ---------- step 4: the tables, columns and hashes of schema 4 ----------

# columns added to tables after they first shipped
NEW_COLUMNS = {
    "run": [("suite_version_id", "INTEGER REFERENCES suite_version(id)"), ("collection", "TEXT"),
            ("foreign_vram_mib", "INTEGER"),    # VRAM outside llama-server at run start, see runner.foreign_vram
            ("evalkit_dirty", "INTEGER"), ("evalkit_diff_sha", "TEXT")],   # uncommitted code, see code_state.py
    "explore_run": [("evalkit_dirty", "INTEGER"), ("evalkit_diff_sha", "TEXT")],
    "suite": [("kind", "TEXT NOT NULL DEFAULT 'suite'")],
    "explore_candidate": [("out_after_round", "INTEGER"), ("out_reason", "TEXT"),   # racing (evalkit/explore.py)
                          ("stage", "INTEGER"), ("rationale", "TEXT")],              # planned studies (explore_plan.py)
    "config": [("status", "TEXT"), ("status_note", "TEXT"),   # preferred / archived / test / active, see configs.load_all
               ("label", "TEXT")],                              # configs.display_name: the model variant
    "sample": [("gpu_power_avg_w", "REAL"), ("gpu_power_peak_w", "REAL"), ("gpu_energy_j", "REAL"),
               ("gpu_temp_peak_c", "INTEGER"), ("gpu_util_avg_pct", "REAL"), ("gpu_clock_avg_mhz", "REAL"),
               ("cpu_util_avg_pct", "REAL"), ("ram_used_peak_mib", "INTEGER"),
               ("structured", "TEXT")],   # answer-format enforcement state, see evalkit/structured.py
}
# The hash rules of task and config versions changed three times. Each change rehashed the stored rows once and left
# its key in meta; a database that lacks one of them still has rows hashed by an older rule.
HASH_RULES = {"hash_rules_v2": ("task_version", "config_version"),   # names left out of both identities
              "hash_rules_v3": ("task_version",),                    # grader settings left out
              "hash_rules_v4": ("task_version",)}                    # the prompt as rendered, not as written down


@step(4, "the tables, columns and hashes of schema 4", own_transaction=True)
def _schema_4(con):
    split_config_versions(con)
    con.commit()
    con.execute("BEGIN IMMEDIATE")
    try:
        for sql in _statements(db.SCHEMA):
            con.execute(sql)
        added = 0
        for table, cols in NEW_COLUMNS.items():
            have = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
            for name, typ in cols:
                if name not in have:
                    con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
                    added += 1
        db.seed_codes(con)
        rehashed = rehash(con)
        stamp(con, 4)
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    return {k: v for k, v in (("columns added", added), ("rows rehashed", rehashed)) if v}


def rehash(con) -> int:
    """Stored task and config versions hashed by the current rules (tasks.content_hash, db.config_hash), when a hash
    rule change has not reached them (HASH_RULES). Rows that now hash the same keep the plain hash on the current or
    newest one; the others get -superseded-<id>. A database without versions has nothing to rehash."""
    from .tasks import content_hash
    done = {r[0] for r in con.execute("SELECT key FROM meta")}
    missing = [k for k in HASH_RULES if k not in done]
    if not missing or not con.execute("SELECT 1 FROM task_version UNION ALL SELECT 1 FROM config_version").fetchone():
        return 0
    tables = {t for k in missing for t in HASH_RULES[k]}
    n = 0
    for table, col, fn, order in (("task_version", "files", content_hash, "is_current DESC, id DESC"),
                                  ("config_version", "spec", db.setup_hash, "id DESC")):
        if table not in tables:
            continue
        rows = con.execute(f"SELECT id, {col}, hash FROM {table} ORDER BY {order}").fetchall()
        con.execute(f"UPDATE {table} SET hash = 'migrating-' || id")
        seen = set()
        for r in rows:
            h = fn(json.loads(r[col]))
            new = h if h not in seen else f"{h}-superseded-{r['id']}"
            con.execute(f"UPDATE {table} SET hash=? WHERE id=?", (new, r["id"]))
            n += new != r["hash"]
            seen.add(h)
    con.executemany("INSERT INTO meta VALUES (?, ?)", [(k, time.strftime("%Y-%m-%d")) for k in missing])
    return n


def split_config_versions(con):
    """`config` used to hold one row per exact setup, several rows sharing a config name. Now `config` is one row per
    config and `config_version` one row per setup of it (v1, v2 ... in the order they first ran). The old rows keep
    their ids as config_version ids, so every answer and run still points at the setup that made it. Checked by
    state: only a `config` table with a `hash` column is in the old layout."""
    cols = {r[1] for r in con.execute("PRAGMA table_info(config)")}
    if "hash" not in cols:   # new database, or already split
        return
    con.commit()
    con.execute("PRAGMA foreign_keys=OFF")   # only takes effect outside a transaction
    try:
        con.execute("BEGIN IMMEDIATE")
        for (view,) in con.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall():
            con.execute(f"DROP VIEW {view}")   # they name the old tables; migrate makes them again
        # renaming the table makes SQLite point the references in sample, run and config_info at the new name
        con.execute("ALTER TABLE config RENAME TO config_version")
        con.execute("ALTER TABLE sample RENAME COLUMN config_id TO config_version_id")
        con.execute("ALTER TABLE run RENAME COLUMN config_id TO config_version_id")
        con.execute("ALTER TABLE config_info RENAME TO config_version_info")
        con.execute("ALTER TABLE config_version_info RENAME COLUMN config_id TO config_version_id")
        con.execute("CREATE TABLE config (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, created_at REAL NOT NULL)")
        con.execute("INSERT INTO config(name, created_at) SELECT name, MIN(created_at) FROM config_version"
                    " GROUP BY name ORDER BY MIN(created_at), MIN(id)")
        con.execute("ALTER TABLE config_version ADD COLUMN config_id INTEGER REFERENCES config(id)")
        con.execute("ALTER TABLE config_version ADD COLUMN version INTEGER")
        if "is_current" not in cols:
            con.execute("ALTER TABLE config_version ADD COLUMN is_current INTEGER")
        con.execute("UPDATE config_version SET config_id = (SELECT c.id FROM config c WHERE c.name = config_version.name)")
        con.execute("UPDATE config_version SET version = (SELECT COUNT(*) FROM config_version v"
                    " WHERE v.name = config_version.name AND (v.created_at < config_version.created_at"
                    " OR (v.created_at = config_version.created_at AND v.id <= config_version.id)))")
        con.execute("ALTER TABLE config_version DROP COLUMN name")
        con.execute("CREATE UNIQUE INDEX ux_config_version ON config_version(config_id, version)")
        con.execute("INSERT OR REPLACE INTO meta VALUES ('config_versions', ?)", (time.strftime("%Y-%m-%d"),))
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    finally:
        con.execute("PRAGMA foreign_keys=ON")
    bad = con.execute("PRAGMA foreign_key_check").fetchall()
    if bad:
        raise RuntimeError(f"config split left broken references: {[tuple(b) for b in bad[:5]]}")


# ---------- step 5: answer states in their own columns ----------

# How answers were marked before they had columns for it (sample.status and the text in sample.error). Only
# migrate_answer_state reads these (and db.legacy_error_kind its own list).
LEGACY_INVALID = {"rep>1 ran with the rep-1 seed (fixed in evalkit 2026-12-13)": "seed_reused",
                  "request lacked the config's sampling params (runner bug, fixed 2026-12-13)": "sampling_missing"}
LEGACY_SUPERSEDED = "superseded by sample "   # + "<id>: <why>"
NEW_OK_INDEX = ("CREATE UNIQUE INDEX ux_sample_ok ON sample(task_version_id, config_version_id, params_hash, rep)"
                " WHERE status = 'ok' AND superseded_by IS NULL AND invalid_code IS NULL")
# the answer-state columns of schema 5
ANSWER_STATE_COLUMNS = (("error_kind", "TEXT REFERENCES error_kind(kind)"),
                        ("superseded_by", "INTEGER REFERENCES sample(id)"), ("superseded_note", "TEXT"),
                        ("invalid_code", "TEXT REFERENCES invalid_reason(code)"), ("invalid_note", "TEXT"))
# sample.status is ok or error; a trigger refuses anything else (code from before schema 5 wrote 'superseded' and
# 'invalid'). A CHECK cannot be added to an existing table without rebuilding it.
STATUS_GUARD = "\n".join(
    f"CREATE TRIGGER IF NOT EXISTS sample_status_{name} BEFORE {op} ON sample"
    f" WHEN NEW.status NOT IN ('ok', 'error') BEGIN SELECT RAISE(ABORT, 'sample.status is ok or error"
    f" (replaced: superseded_by, set aside: invalid_code)'); END;"
    for name, op in (("insert", "INSERT"), ("update", "UPDATE OF status")))


def answer_state_pending(con) -> bool:
    """Is the database in the shape from before schema 5 (or part of it)? Checked by state, not by a marker."""
    cols = {r["name"] for r in con.execute("PRAGMA table_info(sample)")}
    if not cols:   # no answers table at all: step 4 makes it first
        return False
    if "error" in cols or any(c not in cols for c, _ in ANSWER_STATE_COLUMNS):
        return True
    index = con.execute("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'ux_sample_ok'").fetchone()
    triggers = con.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'trigger' AND name LIKE"
                           " 'sample_status_%'").fetchone()[0]
    old = con.execute("SELECT 1 FROM sample WHERE status NOT IN ('ok', 'error') OR (status = 'error' AND"
                      " error_kind IS NULL) LIMIT 1").fetchone()
    return bool(not index or "superseded_by" not in index[0] or triggers < 2 or old)


@step(5, "answer states in their own columns", own_transaction=True)
def migrate_answer_state(con) -> dict:
    """Schema 5: answer states move out of sample.status and the text in sample.error (now error_detail) into
    their own columns. Status 'superseded' + "superseded by sample N: why" becomes status ok + superseded_by N +
    superseded_note (the note, kept); status 'invalid' + its reason becomes ok + invalid_code + invalid_note (the
    reason); an error gets its error_kind. A trigger then refuses any other status.

    All of it, schema changes and data, is one transaction that writes schema_version 5 last: a failure leaves the
    database as it was, readable by the code from before. Refuses to start while a run is unfinished
    (UnfinishedRuns). Does nothing on a database already in the new shape. Returns {what: rows changed}."""
    if not answer_state_pending(con):
        return {}
    con.commit()
    n = {}
    con.execute("BEGIN IMMEDIATE")
    try:
        refuse_while_running(con, 5)   # inside the write lock: no run can start between the check and the change
        con.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("CREATE TABLE IF NOT EXISTS invalid_reason (code TEXT PRIMARY KEY, meaning TEXT NOT NULL)")
        con.execute("CREATE TABLE IF NOT EXISTS error_kind (kind TEXT PRIMARY KEY, meaning TEXT NOT NULL)")
        db.seed_codes(con)
        cols = {r["name"] for r in con.execute("PRAGMA table_info(sample)")}
        if "error" in cols and "error_detail" not in cols:   # sample.error held three kinds of text
            con.execute("ALTER TABLE sample RENAME COLUMN error TO error_detail")
        for name, typ in ANSWER_STATE_COLUMNS:
            if name not in cols:
                con.execute(f"ALTER TABLE sample ADD COLUMN {name} {typ}")
        # the unique slot of counting answers no longer holds replaced or set-aside ones
        con.execute("DROP INDEX IF EXISTS ux_sample_ok")
        con.execute(NEW_OK_INDEX)
        rows = con.execute("SELECT id, error_detail FROM sample WHERE status = 'superseded'").fetchall()
        by = {}
        for r in rows:
            note = r["error_detail"] or ""
            head = note[len(LEGACY_SUPERSEDED):].split(":", 1)[0]
            if not note.startswith(LEGACY_SUPERSEDED) or not head.isdigit():
                raise RuntimeError(f"sample {r['id']} is superseded but its note does not name the answer that "
                                   f"replaced it: {note!r}")
            by[r["id"]] = (int(head), note)
        con.executemany("UPDATE sample SET status = 'ok', superseded_by = ?, superseded_note = ?, error_detail = NULL"
                        " WHERE id = ?", [(new, note, sid) for sid, (new, note) in by.items()])
        n["superseded"] = len(by)
        rows = con.execute("SELECT id, error_detail FROM sample WHERE status = 'invalid'").fetchall()
        unknown = sorted({r["error_detail"] for r in rows} - set(LEGACY_INVALID))
        if unknown:
            raise RuntimeError(f"invalid answers with a reason that has no invalid_code: {unknown}")
        con.executemany("UPDATE sample SET status = 'ok', invalid_code = ?, invalid_note = error_detail,"
                        " error_detail = NULL WHERE id = ?", [(LEGACY_INVALID[r["error_detail"]], r["id"]) for r in rows])
        n["invalid"] = len(rows)
        rows = con.execute("SELECT id, error_detail FROM sample WHERE status = 'error' AND error_kind IS NULL").fetchall()
        con.executemany("UPDATE sample SET error_kind = ? WHERE id = ?",
                        [(db.legacy_error_kind(r["error_detail"] or ""), r["id"]) for r in rows])
        n["error"] = len(rows)
        other = con.execute("SELECT DISTINCT status FROM sample WHERE status NOT IN ('ok', 'error')").fetchall()
        if other:
            raise RuntimeError(f"sample.status values this migration does not know: {[r[0] for r in other]}")
        for sql in STATUS_GUARD.splitlines():
            con.execute(sql)
        stamp(con, 5)
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    return n


# ---------- step 6: config identity by name + setup, retiring, provenance ----------

# The two imports of November 2026 labelled their config versions by endpoint type: tools/history/h2h_round1.py
# wrote `legacy` (h2h round 1), tools/history/port_hard_coding.py `imported` (the November head-to-head, rounds 2 and 3).
LEGACY_PROVENANCE = {"legacy": "imported:h2h-round-1", "imported": "imported:h2h-rounds-2-3"}
RETIRED_COLUMN = "retired INTEGER NOT NULL DEFAULT 0"   # config, suite: its file is gone (evalkit sync)


class HashCollision(RuntimeError):
    """Two versions of one config would get the same hash: they hold the same setup, which no rule allowed."""


@step(6, "config versions keyed by config name + setup; retired configs and suites; provenance")
def _identity_retired_provenance(con) -> dict:
    """Schema 6:
    - config.retired and suite.retired (0 or 1): sync sets them when the yaml is deleted, and clears them when it is
      back;
    - config_version.provenance, `native | imported:<source>`: imported versions get it from their endpoint type
      (LEGACY_PROVENANCE), the label in their hashed spec, which stays as it is;
    - config_version.hash re-keyed in place to db.config_hash(config name, spec): same rows, ids, versions and
      current flags, so no answer changes state.
    Checked by state: missing columns, imported versions still `native`, hashes not by the rule."""
    n = {}
    for table, col, typ in (("config", "retired", RETIRED_COLUMN), ("suite", "retired", RETIRED_COLUMN),
                            ("config_version", "provenance", f"provenance TEXT NOT NULL DEFAULT '{db.NATIVE}'")):
        if col not in {r[1] for r in con.execute(f"PRAGMA table_info({table})")}:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {typ}")
            n["columns added"] = n.get("columns added", 0) + 1
    prov = 0
    for kind, value in LEGACY_PROVENANCE.items():
        prov += con.execute("UPDATE config_version SET provenance = ? WHERE provenance = ? AND"
                            " json_extract(spec, '$.endpoint.type') = ?", (value, db.NATIVE, kind)).rowcount
    n["provenance set"] = prov
    rows = con.execute("SELECT cv.id, cv.hash, cv.spec, c.name FROM config_version cv JOIN config c"
                       " ON c.id = cv.config_id ORDER BY cv.id").fetchall()
    new = {r[0]: db.config_hash(r[3], json.loads(r[2])) for r in rows}
    if len(set(new.values())) != len(new):   # two versions of one config with one setup: the old rule forbade it
        raise HashCollision("config versions that hash the same under the new rule: "
                           f"{sorted(i for i, h in new.items() if list(new.values()).count(h) > 1)}")
    todo = [(new[r[0]], r[0]) for r in rows if r[1] != new[r[0]]]
    if todo:
        con.executemany("UPDATE config_version SET hash = 'migrating-' || id WHERE id = ?", [(i,) for _, i in todo])
        con.executemany("UPDATE config_version SET hash = ? WHERE id = ?", todo)
    n["hashes re-keyed"] = len(todo)
    return {k: v for k, v in n.items() if v}


# ---------- step 7: corrections of grades in their own table ----------

GRADE_OVERRIDE = """CREATE TABLE grade_override (
  id          INTEGER PRIMARY KEY,
  grade_id    INTEGER NOT NULL REFERENCES grade(id),   -- the grade it corrects; that row stays as it was
  score       REAL,                    -- the corrected score, 0..1
  passed      INTEGER,                 -- the corrected verdict, 0/1 (read for graders that pass by their verdict)
  details     TEXT,                    -- JSON: the corrected judgement, or the regrade's details; NULL = none given
  reason      TEXT NOT NULL CHECK (trim(reason) <> ''),
  made_by     TEXT NOT NULL CHECK (trim(made_by) <> ''),   -- who: a user name, or claude-code:<model>
  created_at  REAL NOT NULL,
  carried_from INTEGER REFERENCES grade_override(id)   -- the correction of the grade this one replaced, carried over
                                                       -- because the new grade gave the same result
)"""


@step(7, "corrections of grades in their own table (grade_override)")
def _grade_override(con):
    """Corrections of a grade (evalkit override, judge import --fix, regrade) are rows of grade_override, not grade
    rows with a +fix or +r version suffix. The grades already corrected that way stay as they are."""
    if con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'grade_override'").fetchone():
        return {}
    con.execute(GRADE_OVERRIDE)
    con.execute("CREATE INDEX ix_grade_override_grade ON grade_override(grade_id)")
    return {"tables added": 1}


# ---------- step 8: the answer key split into expected and reference ----------

# What a version's golden meant, by the grader types of its spec, as the graders read it at schema 7: exact and numeric
# compared the answer with it, the judge showed it as the reference. Frozen here: this is the meaning golden had.
GOLDEN_READ_AS = {"exact": "expected", "numeric": "expected", "judge": "reference"}


@step(8, "the answer key split into task_version.expected and task_version.reference")
def _expected_reference(con) -> dict:
    """Schema 8: task_version.expected (JSON: what an automatic grader compares an answer against) and
    task_version.reference (JSON text: the prose the judge is shown), filled from golden by the grader types of each
    version's spec (GOLDEN_READ_AS); a version whose graders read golden both ways gets it in both. golden stays as it
    is and is no longer read; versions made from now on leave it NULL. Checked by state: missing columns, versions
    with a golden that neither column holds yet."""
    n = {}
    have = {r[1] for r in con.execute("PRAGMA table_info(task_version)")}
    for col in ("expected", "reference"):
        if col not in have:
            con.execute(f"ALTER TABLE task_version ADD COLUMN {col} TEXT")
            n["columns added"] = n.get("columns added", 0) + 1
    rows = con.execute("SELECT id, spec, golden FROM task_version WHERE golden IS NOT NULL AND golden <> 'null'"
                       " AND expected IS NULL AND reference IS NULL ORDER BY id").fetchall()
    for r in rows:
        g = json.loads(r[1]).get("grader")
        types = {x.get("type") for x in (g if isinstance(g, list) else [g]) if isinstance(x, dict)}
        for col in sorted({GOLDEN_READ_AS[t] for t in types if t in GOLDEN_READ_AS}):
            con.execute(f"UPDATE task_version SET {col} = golden WHERE id = ?", (r[0],))
            n[f"{col} filled"] = n.get(f"{col} filled", 0) + 1
        if not types & set(GOLDEN_READ_AS):
            n["golden no grader read"] = n.get("golden no grader read", 0) + 1
    return n


# ---------- step 9: the queue, the GPU lease and the kept server ----------

QUEUE_TABLES = {
    "queue_item": """CREATE TABLE queue_item (   -- one item of the run queue (evalkit/runqueue.py)
  id          INTEGER PRIMARY KEY AUTOINCREMENT,   -- never reused: data/logs/queue-item-<id>.log
  kind        TEXT NOT NULL CHECK (kind IN ('suite_run', 'study')),
  suite       TEXT,                    -- suite_run: the suite or collection
  config      TEXT,                    -- suite_run: the config
  study       TEXT,                    -- study: explore/<study>.yaml
  reps        INTEGER,
  notes       TEXT,
  state       TEXT NOT NULL CHECK (state IN ('waiting', 'paused', 'running', 'done', 'failed', 'cancelled',
                                             'interrupted')),
  position    INTEGER NOT NULL,        -- its place in line, among the items on the list
  front       INTEGER NOT NULL DEFAULT 0,   -- added with --front: grouping does not jump it
  stop_asked  TEXT CHECK (stop_asked IN ('pause', 'cancel')),   -- what a person asked of it while it ran
  pid         INTEGER,                 -- the process of its running part (Ctrl-C goes there)
  added_at    REAL NOT NULL,
  started_at  REAL,                    -- its latest start
  finished_at REAL,
  paused_at   REAL,
  resumed_at  REAL,
  held_at     REAL,                    -- the hold sent it back in line
  starts      INTEGER NOT NULL DEFAULT 0,
  ran_s       REAL,                    -- running time over all its parts
  rc          INTEGER,                 -- the exit code of its latest part
  outcome     TEXT CHECK (outcome IN ('done', 'held', 'failed', 'interrupted')),   -- how its latest part ended, as
                                       -- its own process wrote it when it let the GPU go
  log         TEXT,                    -- data/logs/queue-item-<id>.log, relative to the root
  estimate    TEXT,                    -- JSON: the estimate stored with it (to_run, reused, eta_s ...)
  removed_at  REAL                     -- taken off the list (remove, clear); the row stays, runs point at it
)""",
    "queue_control": """CREATE TABLE queue_control (   -- the queue as a whole: one row
  id          INTEGER PRIMARY KEY CHECK (id = 1),
  on_hold     INTEGER NOT NULL DEFAULT 0,   -- 1: nothing new starts, the running item stops at its next boundary
  changed_at  REAL
)""",
    "lease": """CREATE TABLE lease (   -- who holds a resource now: one row per resource, live while not expired
  resource    TEXT PRIMARY KEY CHECK (resource IN ('gpu', 'worker')),
  holder_pid  INTEGER NOT NULL,
  purpose     TEXT NOT NULL CHECK (purpose IN ('queue_item', 'run', 'study', 'survey', 'worker')),
  queue_item_id INTEGER REFERENCES queue_item(id),   -- the queue item it is held for
  run_id      INTEGER REFERENCES run(id),            -- the run it is held for now
  explore_run_id INTEGER REFERENCES explore_run(id), -- the study run it is held for now
  acquired_at REAL NOT NULL,
  renewed_at  REAL NOT NULL,
  expires_at  REAL NOT NULL
)""",
    "model_server": """CREATE TABLE model_server (   -- each model server evalkit started that may still run (runner.Server)
  pid         INTEGER PRIMARY KEY,     -- its process group
  argv        TEXT NOT NULL,           -- JSON: its command; a next run with the same one takes a kept server over
  config      TEXT,
  log         TEXT,
  started_at  REAL NOT NULL,
  holder_pid  INTEGER,                 -- the evalkit process using it; NULL while it is kept for the next run
  kept_at     REAL                     -- when a --keep-server run left it running (NULL while in use)
)""",
}
QUEUE_FILE = "run-queue.json"   # the queue before schema 9, next to the database
KEPT_FILE = "kept-server.json"  # the server a --keep-server run left running, before schema 9
STALE_HEARTBEAT_S = 30          # the old worker wrote its heartbeat every few seconds
OLD_STATES = ("waiting", "paused", "running", "done", "failed", "cancelled", "interrupted")


class QueueBusy(RuntimeError):
    """The queue file still has a running item or a live worker, or a kept server still runs: step 9 waits for an
    idle queue."""


class QueueFileUnreadable(RuntimeError):
    """run-queue.json is not a queue step 9 can copy."""


def _queue_file(path: Path) -> dict:
    """run-queue.json, checked: {items, paused, next_id, worker}. QueueFileUnreadable when it is not such a queue."""
    def need(ok, what):
        if not ok:
            raise ValueError(what)
    try:
        old = json.loads(path.read_text())
        need(isinstance(old, dict), "not a JSON object")
        need(isinstance(old.get("items", []), list), "items is not a list")
        need(isinstance(old.get("worker") or {}, dict), "worker is not an object")
        need(isinstance((old.get("worker") or {}).get("seen", 0), (int, float)), "the worker's heartbeat is not a time")
        need(isinstance(old.get("next_id", 1), int), "next_id is not a number")
        for x in old.get("items") or []:
            need(isinstance(x, dict) and type(x.get("id")) is int, f"an item without a numeric id: {str(x)[:80]}")
            need(x.get("state") in OLD_STATES, f"item {x['id']}: unknown state {x.get('state')!r}")
            need(isinstance(x.get("study"), str) if x.get("kind") == "explore" else
                 isinstance(x.get("suite"), str) and isinstance(x.get("config"), str),
                 f"item {x['id']}: no suite and config (or study)")
    except (OSError, ValueError) as e:   # json.JSONDecodeError is a ValueError
        raise QueueFileUnreadable(f"{path} is not a queue step 9 can copy ({e}): fix it or move it away (an empty"
                                  " queue is no file), then migrate again") from None
    return old


def _kept_pid(path: Path):
    """The process group of the server data/kept-server.json names, when it still runs; None otherwise."""
    try:
        pid = json.loads(path.read_text()).get("pid")
    except (OSError, ValueError, AttributeError):   # no file, not JSON, not an object
        return None
    from . import runqueue
    return pid if type(pid) is int and pid > 1 and runqueue.group_alive(pid) else None


def _old_item(x: dict, pos: int) -> dict:
    """A queue item of run-queue.json as a queue_item row. A running item whose process is gone becomes what the
    old worker made of it at its next start: paused when a pause was asked, interrupted otherwise."""
    study = x.get("kind") == "explore"
    stop = "cancel" if x.get("cancel") else "pause" if x.get("pause") else None
    state, finished, paused_at = x["state"], x.get("finished"), x.get("paused_at")
    if state == "running":
        state = "paused" if stop == "pause" else "interrupted"
        stop = None if stop == "pause" else stop
        if state == "paused":
            paused_at = paused_at or x.get("started")
        else:
            finished = finished or x.get("started")
    est = x.get("estimate")
    return {"id": x["id"], "kind": "study" if study else "suite_run", "suite": None if study else x.get("suite"),
            "config": None if study else x.get("config"), "study": x.get("study") if study else None,
            "reps": x.get("reps"), "notes": x.get("notes"), "state": state, "position": pos,
            "front": int(bool(x.get("front"))), "stop_asked": stop, "pid": None,
            "added_at": x.get("added") or 0.0, "started_at": x.get("started"), "finished_at": finished,
            "paused_at": paused_at, "resumed_at": x.get("resumed"), "held_at": x.get("held_at"),
            "starts": x.get("starts") or 0, "ran_s": x.get("ran_s"), "rc": x.get("rc"), "log": x.get("log"),
            "estimate": json.dumps(est) if est is not None else None, "removed_at": None}


@step(9, "the run queue, the GPU lease and the model servers in the database")
def _queue_lease(con) -> dict:
    """Schema 9: tables queue_item, queue_control, lease and model_server, and run.queue_item_id and
    explore_run.queue_item_id. The items of data/run-queue.json are copied with their ids, its hold and its next id;
    the file stays where it is and is no longer read; one that is not a queue stops the step (QueueFileUnreadable).
    Refuses (QueueBusy) while the file has a running item whose process is alive or a worker whose heartbeat is
    fresh, and while the server data/kept-server.json names still runs: that file is not copied, so nothing would
    stop such a server. Checked by state: missing tables and columns, items of the file not in queue_item yet."""
    from . import runqueue
    n = {}
    path = Path(db.db_path(con)).parent / QUEUE_FILE if db.db_path(con) else None
    old = _queue_file(path) if path and path.exists() else {}
    kept = _kept_pid(path.parent / KEPT_FILE) if path else None
    if kept:
        raise QueueBusy(f"the model server kept in {path.parent / KEPT_FILE} still runs (pid {kept}): stop it first"
                        f" (the old queue worker does when it has nothing to start, or `kill -- -{kept}`), then"
                        " migrate")
    items = old.get("items") or []
    w = old.get("worker") or {}
    if w and time.time() - (w.get("seen") or 0) < STALE_HEARTBEAT_S:
        raise QueueBusy(f"the queue worker of {path} is alive (pid {w.get('pid')}, heartbeat"
                        f" {time.time() - w['seen']:.0f} s ago): stop it, then migrate")
    running = [x["id"] for x in items if x.get("state") == "running" and runqueue.alive(x.get("pid"))]
    if running:
        raise QueueBusy(f"queue item {running[0]} of {path} is running: let it finish or stop it, then migrate")
    have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    for name, sql in QUEUE_TABLES.items():
        if name not in have:
            con.execute(sql)
            n["tables added"] = n.get("tables added", 0) + 1
    for table in ("run", "explore_run"):
        if "queue_item_id" not in {r[1] for r in con.execute(f"PRAGMA table_info({table})")}:
            con.execute(f"ALTER TABLE {table} ADD COLUMN queue_item_id INTEGER REFERENCES queue_item(id)")
            n["columns added"] = n.get("columns added", 0) + 1
    con.execute("CREATE INDEX IF NOT EXISTS ix_queue_item_line ON queue_item(removed_at, position)")
    if not con.execute("SELECT 1 FROM queue_control WHERE id = 1").fetchone():
        con.execute("INSERT INTO queue_control (id, on_hold, changed_at) VALUES (1, ?, ?)",
                    (int(bool(old.get("paused"))), time.time() if old else None))
    there = {r[0] for r in con.execute("SELECT id FROM queue_item")}
    rows = [_old_item(x, i) for i, x in enumerate(items) if x["id"] not in there]
    for r in rows:
        con.execute(f"INSERT INTO queue_item ({','.join(r)}) VALUES ({','.join('?' * len(r))})", list(r.values()))
    if rows:
        n["queue items copied"] = len(rows)
    last = max([old.get("next_id", 1) - 1, *(x["id"] for x in items)], default=0)
    seq = con.execute("SELECT seq FROM sqlite_sequence WHERE name = 'queue_item'").fetchone()
    if seq is None and last > 0:
        con.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('queue_item', ?)", (last,))
    elif seq is not None and seq[0] < last:
        con.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'queue_item'", (last,))
    return n


# ---------- step 10: setups in the words of evalkit/engines ----------

SETUP_REKEY = """CREATE TABLE setup_rekey (   -- a stored setup written in another format: same setup, same answers
  id          INTEGER PRIMARY KEY,
  table_name  TEXT NOT NULL CHECK (table_name IN ('config_version', 'explore_candidate')),
  row_id      INTEGER NOT NULL,        -- config_version.id or explore_candidate.id
  old_hash    TEXT NOT NULL,
  old_spec    TEXT NOT NULL,           -- JSON: the resolved spec as it was stored
  new_hash    TEXT NOT NULL,
  reason      TEXT NOT NULL,
  rekeyed_at  REAL NOT NULL,
  UNIQUE (table_name, row_id, old_hash)
)"""
REKEY_REASON = "schema 10: the setup is stored by engine, settings and files; host, port and paths are no part of it"
_DRAFTERS_10 = {"draft-mtp": "mtp", "draft-dflash": "dflash", "draft-dflash2": "dflash2", "draft-eagle3": "eagle3",
                "draft-simple": "simple"}


class SetupNotConverted(RuntimeError):
    """A stored setup holds something step 10 cannot put into the new format without guessing."""


def engine_spec(spec: dict) -> dict | None:
    """A resolved spec from before schema 10 (`endpoint`: {type: llama-server | command | openai}) in the format of
    schema 10, as configs.resolve writes it now; None for a spec that is already in it or was imported. Frozen here:
    it converts what was stored, whatever the adapters do later."""
    ep = spec.get("endpoint") or {}
    convert = {"llama-server": _llama_setup, "command": _command_setup, "openai": _external_setup}.get(ep.get("type"))
    if convert is None:
        return None
    known = {"name", "description", "endpoint", "files", "server", "argv", "sampling", "request_extra", "structured_output"}
    if set(spec) - known:
        raise SetupNotConverted(f"{spec.get('name')}: unknown keys {sorted(set(spec) - known)}")
    setup, launch = convert(spec, ep)
    if launch:
        argv = spec["argv"]
        launch = {"argv": argv, "env": {}, "host": argv[argv.index("--host") + 1], "port": int(argv[argv.index("--port") + 1]),
                  **launch, **({"load_timeout": ep["load_timeout"]} if "load_timeout" in ep else {})}
        setup["files"] = [{k: f[k] for k in ("role", "size", "sha256")} for f in launch["files"]]
    return {"name": spec["name"], **{k: v for k, v in setup.items() if v or k == "args"},
            "sampling": spec.get("sampling", {}), "request_extra": spec.get("request_extra", {}),
            **({"structured_output": spec["structured_output"]} if "structured_output" in spec else {}), "launch": launch}


def _files_10(spec, role) -> list[dict]:
    return sorted(({"role": role(f["path"]), **f} for f in spec.get("files") or []), key=lambda f: (f["role"], f["sha256"]))


def _external_setup(spec, ep):
    return {"engine": "external", "url": ep["url"], **({"served_model": ep["model"]} if "model" in ep else {})}, {}


def _command_setup(spec, ep):
    return ({"engine": "command", "command": [str(x) for x in ep["command"]]},
            {"files": _files_10(spec, lambda p: Path(p).name)})


def _llama_setup(spec, ep):
    from . import server_args
    name, args = spec["name"], [str(a) for a in ep.get("args") or []]
    try:
        pairs = server_args.pairs(args)
    except ValueError as e:
        raise SetupNotConverted(f"{name}: {e}") from None
    taken = {}
    for flag in ("-c", "--mmproj", "--spec-type", "--spec-draft-n-max", "--spec-draft-model", "-ctk", "-ctv",
                 "--no-mmproj-offload"):
        values = [v for f, v in pairs if f == server_args.same(flag)]
        if values:
            taken[flag] = values[-1]   # the last one counts
    left = [a for a in pairs if a[0] not in {server_args.same(f) for f in taken}]
    settings = {}
    if "-c" in taken:
        settings["context"] = int(taken["-c"])
    if "--mmproj" in taken:
        settings["vision"] = "cpu" if "--no-mmproj-offload" in taken else "gpu"
    elif "--no-mmproj-offload" in taken:
        raise SetupNotConverted(f"{name}: --no-mmproj-offload without --mmproj")
    if "--spec-type" in taken:
        if taken["--spec-type"] not in _DRAFTERS_10:
            raise SetupNotConverted(f"{name}: --spec-type {taken['--spec-type']}")
        settings["drafter"] = {"type": _DRAFTERS_10[taken["--spec-type"]]}
        if "--spec-draft-n-max" in taken:
            settings["drafter"]["max_tokens"] = int(taken["--spec-draft-n-max"])
    elif {"--spec-draft-n-max", "--spec-draft-model"} & set(taken):
        raise SetupNotConverted(f"{name}: a drafter's arguments without --spec-type")
    if ("-ctk" in taken) != ("-ctv" in taken):
        raise SetupNotConverted(f"{name}: one of -ctk and -ctv without the other")
    if "-ctk" in taken:
        k, v = taken["-ctk"], taken["-ctv"]
        settings["kv"] = k if k == v else {"k": k, "v": v}
    roles = {taken[f]: r for f, r in (("--mmproj", "vision"), ("--spec-draft-model", "drafter")) if f in taken}
    roles.update({v: f for f, v in left if v is not None and v.endswith(".gguf")})
    parts = [f["path"] for f in spec["files"] if f["path"] not in roles]   # the model: every shard, in order
    if ep["model"] not in parts:
        raise SetupNotConverted(f"{name}: its model {ep['model']} is not among its files")
    roles.update({p: "model" if i == 1 else f"model/{i}" for i, p in enumerate(parts, 1)})
    build = {k: v for k, v in spec["server"].items() if k not in ("binary", "source")}
    normal = [[f, "<file>" if v is not None and v.endswith(".gguf") else v] for f, v in sorted(left, key=lambda p: p[0])]
    return ({"engine": "llama-server", "args": normal, "build": build, "settings": settings},
            {"files": _files_10(spec, roles.__getitem__)})


@step(10, "setups stored by engine, settings and files; a kept server's variables")
def _engine_specs(con) -> dict:
    """Schema 10: the spec of every native config version and study candidate in the format of evalkit/engines
    (engine_spec), re-keyed in place: same rows, ids, versions and current flags, so no answer changes state. What was
    stored before is kept in setup_rekey. model_server.env: the variables a server was started with, so a kept one is
    only taken over with the same. Checked by state: the missing table and column, specs still in the old format."""
    n = {}
    have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "setup_rekey" not in have:
        con.execute(SETUP_REKEY)
        n["tables added"] = 1
    if "env" not in {r[1] for r in con.execute("PRAGMA table_info(model_server)")}:
        con.execute("ALTER TABLE model_server ADD COLUMN env TEXT")
        n["columns added"] = 1
    now = time.time()
    rows = con.execute("SELECT cv.id, cv.hash, cv.spec, c.name FROM config_version cv JOIN config c"
                       " ON c.id = cv.config_id ORDER BY cv.id").fetchall()
    _rekey(con, "config_version", [(r[0], r[1], r[2], lambda s, name=r[3]: db.config_hash(name, s)) for r in rows], now, n)
    taken = {}
    for r in con.execute("SELECT id, hash FROM config_version"):
        if taken.setdefault(r[1], r[0]) != r[0]:
            raise HashCollision(f"config versions {taken[r[1]]} and {r[0]} are the same setup in the new format")
    rows = con.execute("SELECT id, hash, spec FROM explore_candidate WHERE spec IS NOT NULL ORDER BY id").fetchall()
    _rekey(con, "explore_candidate", [(r[0], r[1], r[2], db.setup_hash) for r in rows], now, n)
    return n


def _rekey(con, table, rows, now, n):
    todo = []
    for rid, old_hash, old_spec, hash_of in rows:
        spec = engine_spec(json.loads(old_spec))
        if spec is not None:
            todo.append((rid, old_hash, old_spec, hash_of(spec), db.jdump(spec)))
    new = [t[3] for t in todo]
    if table == "config_version" and len(set(new)) != len(new):   # its hash is unique: name the rows
        raise HashCollision(f"config versions that are the same setup in the new format: "
                            f"{sorted(t[0] for t in todo if new.count(t[3]) > 1)}")
    con.executemany("INSERT INTO setup_rekey (table_name, row_id, old_hash, old_spec, new_hash, reason, rekeyed_at)"
                    " VALUES (?,?,?,?,?,?,?)", [(table, t[0], t[1], t[2], t[3], REKEY_REASON, now) for t in todo])
    con.executemany(f"UPDATE {table} SET hash = ?, spec = ? WHERE id = ?", [(t[3], t[4], t[0]) for t in todo])
    if todo:
        n[f"{table} setups converted"] = len(todo)


# ---------- step 11: another build that counts as the same setup; the build each run used ----------

ACCEPTED_BUILD = """CREATE TABLE accepted_build (   -- another build of a config version's engine that counts as its setup
  id                INTEGER PRIMARY KEY,
  config_version_id INTEGER NOT NULL REFERENCES config_version(id),
  hash              TEXT NOT NULL UNIQUE,   -- db.config_hash of the config's setup on the other build
  spec              TEXT NOT NULL,          -- JSON: that setup, as configs.resolve gave it (for a later re-key)
  explore_run_id    INTEGER NOT NULL REFERENCES explore_run(id),         -- the study that compared the two builds
  candidate_id      INTEGER NOT NULL REFERENCES explore_candidate(id),   -- the other build's candidate in it
  kl                REAL NOT NULL,          -- mean KL divergence of its next-token distributions from the version's
  top1_same         REAL NOT NULL,          -- share of positions with the same most likely token
  speed_ratio       REAL,                   -- its decode speed / the version's build's, in the study
  prefill_ratio     REAL,                   -- likewise for prompt processing, the median over the depths
  accepted_at       REAL NOT NULL
)"""


@step(11, "builds that count as a config version's setup (accepted_build); the build each run used")
def _accepted_build(con) -> dict:
    """Table accepted_build (evalkit/builds.py writes it) and column run.engine_build. Runs before this step stay
    NULL: their config version's own spec names the build exactly, as each version then had one build. Checked by
    state: the missing table and column."""
    n = {}
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'accepted_build'").fetchone():
        con.execute(ACCEPTED_BUILD)
        con.execute("CREATE INDEX ix_accepted_build_version ON accepted_build(config_version_id)")
        n["tables added"] = 1
    if "engine_build" not in {r[1] for r in con.execute("PRAGMA table_info(run)")}:
        con.execute("ALTER TABLE run ADD COLUMN engine_build TEXT")
        n["columns added"] = 1
    return n


LATEST = max(STEPS)
