"""SQLite schema and small helpers. One database file holds everything."""
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

SCHEMA_VERSION = 5   # 5: answer states in their own columns (migrate_answer_state)

# sample.error_kind: why an answer failed (runner.AnswerError and its subclasses raise them). Every connect seeds
# table error_kind with these, and sample.error_kind references it: a new kind needs only a new entry here.
ERROR_KINDS = {
    "server_down": "the server is down, refused the connection, dropped it or answered HTTP 5xx",
    "timeout": "no reply within the task's time limit",
    "token_limit": "the server refused the request: prompt and reply do not fit in its context",
    "harness": "an external harness (harnesses/) ended the task with an error of its own",
    "request": "the server refused this request (HTTP 4xx) or sent a reply evalkit cannot read",
}
INVALID_REASONS = {   # sample.invalid_code -> what was wrong with the answers set aside
    "seed_reused": "rep>1 ran with the rep-1 seed (runner bug, fixed in evalkit 2026-12-13)",
    "sampling_missing": "the request lacked the config's sampling params (runner bug, fixed 2026-12-13)",
}


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
-- exploration studies (evalkit/explore.py): the fastest way to run a model locally, kept apart from answers
CREATE TABLE IF NOT EXISTS explore_run (
  id INTEGER PRIMARY KEY, study TEXT NOT NULL, study_hash TEXT NOT NULL, spec TEXT NOT NULL, rounds INTEGER,
  environment_id INTEGER REFERENCES environment(id), evalkit_commit TEXT, argv TEXT, notes TEXT,
  started_at REAL NOT NULL, finished_at REAL, status TEXT NOT NULL      -- running, done, interrupted
);
CREATE TABLE IF NOT EXISTS explore_candidate (   -- one combination of the study's options for one group
  id INTEGER PRIMARY KEY, explore_run_id INTEGER NOT NULL REFERENCES explore_run(id), grp TEXT NOT NULL,
  name TEXT NOT NULL, axes TEXT, is_reference INTEGER NOT NULL DEFAULT 0, base_config TEXT, hash TEXT, spec TEXT,
  out_after_round INTEGER, out_reason TEXT,   -- racing: the round after which it stopped, and why
  stage INTEGER, rationale TEXT,             -- planned studies: 1 = one option, 2 = a combination; why it is tried
  UNIQUE(explore_run_id, grp, name)
);
CREATE TABLE IF NOT EXISTS explore_measure (     -- one probe of one candidate in one round
  id INTEGER PRIMARY KEY, candidate_id INTEGER NOT NULL REFERENCES explore_candidate(id), round INTEGER NOT NULL,
  probe TEXT NOT NULL,              -- load, first, decode:<prompt>, long, prefill:<tokens>, end, abort
  rep INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL, error TEXT, started_at REAL, wall_s REAL, load_s REAL,
  prompt_tokens INTEGER, prompt_tps REAL, gen_tokens INTEGER, gen_tps REAL, draft_n INTEGER, draft_accepted INTEGER,
  vram_mib INTEGER, rss_mib INTEGER, rss_anon_mib INTEGER, rss_file_mib INTEGER, ram_used_mib INTEGER,
  resident_mib INTEGER,             -- model files in the page cache, MiB
  gpu_power_avg_w REAL, text TEXT, extra TEXT
);
CREATE INDEX IF NOT EXISTS ix_explore_measure ON explore_measure(candidate_id, round);

CREATE TABLE IF NOT EXISTS task_version (
  id          INTEGER PRIMARY KEY,
  task_id     TEXT NOT NULL,
  version     INTEGER NOT NULL,          -- 1, 2, 3 ... per task_id
  hash        TEXT NOT NULL UNIQUE,      -- sha256 of all files in the task folder
  path        TEXT NOT NULL,             -- folder, relative to the repo
  title       TEXT,
  labels      TEXT NOT NULL,             -- JSON list
  difficulty  TEXT,
  spec        TEXT NOT NULL,             -- full task.yaml as JSON
  prompt      TEXT NOT NULL,             -- rendered user prompt (incl. answer-format suffix)
  system      TEXT,
  golden      TEXT,                      -- JSON (computed by golden_script if given)
  files       TEXT NOT NULL,             -- JSON {relpath: content} of the folder at this version
  created_at  REAL NOT NULL,
  is_current  INTEGER NOT NULL DEFAULT 1,
  UNIQUE (task_id, version)
);
CREATE INDEX IF NOT EXISTS ix_tv_task ON task_version(task_id, is_current);

CREATE TABLE IF NOT EXISTS config (        -- one per config (configs/<name>.yaml); its setups are its versions
  id          INTEGER PRIMARY KEY,
  name        TEXT NOT NULL UNIQUE,
  created_at  REAL NOT NULL,
  status      TEXT,                      -- preferred / archived / test / active (the yaml's place and notes, catalog.sync_configs)
  status_note TEXT,                      -- its `preferred:` or `archived:` note: why, and the evidence
  label       TEXT                       -- how it is shown: its model variant (configs.display_name)
);

CREATE TABLE IF NOT EXISTS config_version (   -- one exact setup of a config: what answers are made with
  id          INTEGER PRIMARY KEY,
  config_id   INTEGER NOT NULL REFERENCES config(id),
  version     INTEGER NOT NULL,          -- 1, 2, 3 ... per config, in the order the setups first ran
  hash        TEXT NOT NULL UNIQUE,      -- config_hash(spec)
  spec        TEXT NOT NULL,             -- resolved spec incl. file hashes, server version, argv
  created_at  REAL NOT NULL,
  is_current  INTEGER                    -- 1 = the setup the yaml resolves to now (catalog.sync_configs); NULL = not synced yet
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_config_version ON config_version(config_id, version);

CREATE TABLE IF NOT EXISTS environment (
  id          INTEGER PRIMARY KEY,
  hash        TEXT NOT NULL UNIQUE,
  spec        TEXT NOT NULL,
  created_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS run (
  id             INTEGER PRIMARY KEY,
  suite          TEXT NOT NULL,
  suite_spec     TEXT NOT NULL,          -- resolved suite (task ids, params) at run time
  config_version_id INTEGER NOT NULL REFERENCES config_version(id),
  environment_id INTEGER NOT NULL REFERENCES environment(id),
  params_hash    TEXT NOT NULL,
  argv           TEXT,
  evalkit_commit TEXT,
  started_at     REAL NOT NULL,
  finished_at    REAL,
  status         TEXT NOT NULL DEFAULT 'running',   -- running | done | failed | interrupted
  notes          TEXT,
  load_s         REAL,                   -- server start -> healthy
  server_log     TEXT                    -- path of the server log, if evalkit started the server
);

CREATE TABLE IF NOT EXISTS invalid_reason (   -- why answers were set aside (sample.invalid_code)
  code TEXT PRIMARY KEY, meaning TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS error_kind (       -- why answers failed (sample.error_kind): db.ERROR_KINDS
  kind TEXT PRIMARY KEY, meaning TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS sample (
  id              INTEGER PRIMARY KEY,
  run_id          INTEGER NOT NULL REFERENCES run(id),
  task_version_id INTEGER NOT NULL REFERENCES task_version(id),
  config_version_id INTEGER NOT NULL REFERENCES config_version(id),
  params_hash     TEXT NOT NULL,
  params          TEXT NOT NULL,          -- generation params JSON
  rep             INTEGER NOT NULL,       -- 1-based
  status          TEXT NOT NULL,          -- ok (the model answered) | error (it did not: error_kind)
  error_kind      TEXT REFERENCES error_kind(kind),
  error_detail    TEXT,                   -- what went wrong, for people
  superseded_by   INTEGER REFERENCES sample(id),   -- the answer that replaced this one (a rerun)
  superseded_note TEXT,                   -- why, as text: answers replaced before schema 5 (the old notes)
  invalid_code    TEXT REFERENCES invalid_reason(code),   -- set aside: made wrongly, never counted
  invalid_note    TEXT,
  request         TEXT NOT NULL,          -- JSON body sent
  response        TEXT,                   -- raw JSON response
  content         TEXT,                   -- final answer text
  reasoning       TEXT,                   -- reasoning/thinking text, if the server returns it
  finish_reason   TEXT,
  started_at      REAL NOT NULL,
  wall_s          REAL,
  prompt_tokens   INTEGER,
  gen_tokens      INTEGER,
  prompt_tps      REAL,
  gen_tps         REAL,
  draft_n         INTEGER,
  draft_accepted  INTEGER,
  vram_peak_mib   INTEGER,
  rss_peak_mib    INTEGER,
  extra           TEXT                    -- JSON for anything else
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_sample_ok ON sample(task_version_id, config_version_id, params_hash, rep)
  WHERE status = 'ok' AND superseded_by IS NULL AND invalid_code IS NULL;
STATUS_GUARD
CREATE INDEX IF NOT EXISTS ix_sample_run ON sample(run_id);

CREATE TABLE IF NOT EXISTS grade (
  id             INTEGER PRIMARY KEY,
  sample_id      INTEGER NOT NULL REFERENCES sample(id),
  grader         TEXT NOT NULL,           -- exact | numeric | regex | contains | python_tests | judge | human
  grader_version TEXT NOT NULL,
  score          REAL,                    -- 0..1, NULL = could not grade
  passed         INTEGER,                 -- 0/1
  details        TEXT,                    -- JSON
  judge_model    TEXT,
  judge_raw      TEXT,
  input_tokens   INTEGER,
  output_tokens  INTEGER,
  cost_usd       REAL,
  created_at     REAL NOT NULL,
  UNIQUE (sample_id, grader, grader_version)
);

CREATE TABLE IF NOT EXISTS file_hash (
  path   TEXT NOT NULL,
  size   INTEGER NOT NULL,
  mtime  REAL NOT NULL,
  sha256 TEXT NOT NULL,
  source TEXT NOT NULL,                   -- computed | models.txt
  PRIMARY KEY (path, size, mtime)
);


-- ---------- dimensions (filled by evalkit sync; see SCHEMA.md) ----------
CREATE TABLE IF NOT EXISTS developer (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, country TEXT, url TEXT);
CREATE TABLE IF NOT EXISTS model (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, family TEXT, developer_id INTEGER REFERENCES developer(id),
  architecture TEXT, params_b REAL, active_params_b REAL, context_max INTEGER, modalities TEXT, license TEXT,
  released TEXT, source TEXT, notes TEXT);
CREATE TABLE IF NOT EXISTS config_version_info (  -- what a config version is, beside its exact spec
  config_version_id INTEGER PRIMARY KEY REFERENCES config_version(id), model_id INTEGER REFERENCES model(id), quant TEXT,
  variant TEXT, engine TEXT, engine_build TEXT, context INTEGER, sampling TEXT, imported INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS config_support (      -- what each config yaml can take (evalkit/support.py), by sync
  name TEXT PRIMARY KEY, vision INTEGER NOT NULL, context INTEGER);   -- context: tokens, NULL = unknown
CREATE TABLE IF NOT EXISTS category (name TEXT PRIMARY KEY, description TEXT);
CREATE TABLE IF NOT EXISTS task (
  id TEXT PRIMARY KEY, category TEXT REFERENCES category(name), title TEXT, aka TEXT, path TEXT,
  current_version_id INTEGER REFERENCES task_version(id));
CREATE TABLE IF NOT EXISTS task_label (
  task_version_id INTEGER NOT NULL REFERENCES task_version(id), label TEXT NOT NULL,
  PRIMARY KEY (task_version_id, label));
CREATE TABLE IF NOT EXISTS suite (
  name TEXT PRIMARY KEY, description TEXT, aka TEXT, current_version_id INTEGER REFERENCES suite_version(id));
CREATE TABLE IF NOT EXISTS suite_version (        -- exact question versions + reps + params
  id INTEGER PRIMARY KEY, suite TEXT NOT NULL, version INTEGER NOT NULL, hash TEXT NOT NULL UNIQUE, reps INTEGER,
  params TEXT, params_hash TEXT, n_tasks INTEGER, created_at REAL NOT NULL, note TEXT, UNIQUE (suite, version));
CREATE TABLE IF NOT EXISTS suite_member (        -- collections: which suites they combine, in order
  collection TEXT NOT NULL, position INTEGER NOT NULL, member TEXT NOT NULL,
  PRIMARY KEY (collection, position));
CREATE TABLE IF NOT EXISTS suite_version_task (
  suite_version_id INTEGER NOT NULL REFERENCES suite_version(id),
  task_version_id INTEGER NOT NULL REFERENCES task_version(id), PRIMARY KEY (suite_version_id, task_version_id));

"""


# sample.status is ok or error; a trigger refuses anything else (code from before schema 5 wrote 'superseded' and
# 'invalid'). A CHECK cannot be added to an existing table without rebuilding it.
STATUS_GUARD = "\n".join(
    f"CREATE TRIGGER IF NOT EXISTS sample_status_{name} BEFORE {op} ON sample"
    f" WHEN NEW.status NOT IN ('ok', 'error') BEGIN SELECT RAISE(ABORT, 'sample.status is ok or error"
    f" (replaced: superseded_by, set aside: invalid_code)'); END;"
    for name, op in (("insert", "INSERT"), ("update", "UPDATE OF status")))
SCHEMA = SCHEMA.replace("STATUS_GUARD", STATUS_GUARD)


def jdump(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False, default=str)


def sha(x) -> str:
    if not isinstance(x, (bytes, str)):
        x = jdump(x)
    if isinstance(x, str):
        x = x.encode()
    return hashlib.sha256(x).hexdigest()


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=60)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    split_config_versions(con)   # before SCHEMA: its tables and indexes assume configs and their versions apart
    con.execute("PRAGMA foreign_keys=ON")
    migrate_answer_state(con)    # before SCHEMA too: one transaction, so a failure leaves the old shape readable
    con.executescript(SCHEMA)
    migrate(con)
    con.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
    con.commit()
    return con


def split_config_versions(con):
    """Schema 4 (2026-12-14): `config` used to hold one row per exact setup, several rows sharing a config name.
    Now `config` is one row per config and `config_version` one row per setup of it (v1, v2 ... in the order they
    first ran). The old rows keep their ids as config_version ids, so every answer and run still points at the
    setup that made it. Runs once; a new database gets the new layout from SCHEMA directly."""
    cols = {r[1] for r in con.execute("PRAGMA table_info(config)")}
    if "hash" not in cols:   # new database, or already split
        return
    con.commit()
    con.execute("PRAGMA foreign_keys=OFF")   # only takes effect outside a transaction
    try:
        con.execute("BEGIN IMMEDIATE")
        for (view,) in con.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall():
            con.execute(f"DROP VIEW {view}")   # they name the old tables; SCHEMA and create_views make them again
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


def config_hash(spec: dict) -> str:
    """A config's identity is its setup, not its name (renaming keeps its results)."""
    return sha({k: v for k, v in spec.items() if k not in ("name", "description")})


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
# the answer-state columns of schema 5, added by migrate_answer_state in its transaction
ANSWER_STATE_COLUMNS = (("error_kind", "TEXT REFERENCES error_kind(kind)"),
                        ("superseded_by", "INTEGER REFERENCES sample(id)"), ("superseded_note", "TEXT"),
                        ("invalid_code", "TEXT REFERENCES invalid_reason(code)"), ("invalid_note", "TEXT"))



def migrate(con):
    """Bring stored data to the current rules: new columns, answer states in their own columns; names are not part of
    task or config identity."""
    for table, cols in NEW_COLUMNS.items():
        have = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
        for name, typ in cols:
            if name not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
    seed_codes(con)
    con.commit()
    from .views import create_views
    create_views(con)
    done = {r["key"] for r in con.execute("SELECT key FROM meta")}
    from .tasks import content_hash
    # one-off rehashes when the hash rules change; rows that now hash the same keep the plain hash on the
    # current/newest one, the others get -superseded-<id>
    for key, targets in (("hash_rules_v2", (("task_version", "files", content_hash, "is_current DESC, id DESC"),
                                            ("config_version", "spec", config_hash, "id DESC"))),  # names left out
                         ("hash_rules_v3", (("task_version", "files", content_hash, "is_current DESC, id DESC"),)),
                         ("hash_rules_v4", (("task_version", "files", content_hash, "is_current DESC, id DESC"),))):
        if key in done:              # v3: grader settings left out; v4: the prompt as rendered, not as written down
            continue
        for table, col, fn, order in targets:
            rows = con.execute(f"SELECT id, {col} FROM {table} ORDER BY {order}").fetchall()
            con.execute(f"UPDATE {table} SET hash = 'migrating-' || id")
            seen = set()
            for r in rows:
                h = fn(json.loads(r[col]))
                con.execute(f"UPDATE {table} SET hash=? WHERE id=?", (h if h not in seen else f"{h}-superseded-{r['id']}",
                                                                      r["id"]))
                seen.add(h)
        con.execute("INSERT INTO meta VALUES (?, ?)", (key, time.strftime("%Y-%m-%d")))
        con.commit()


def seed_codes(con):
    """The codes sample.error_kind and sample.invalid_code may hold (db.ERROR_KINDS, db.INVALID_REASONS)."""
    con.executemany("INSERT OR IGNORE INTO error_kind(kind, meaning) VALUES (?, ?)", ERROR_KINDS.items())
    con.executemany("INSERT OR IGNORE INTO invalid_reason(code, meaning) VALUES (?, ?)", INVALID_REASONS.items())


# How answers were marked before they had columns for it (sample.status and the text in sample.error). Only
# migrate_answer_state and legacy_error_kind read these.
LEGACY_INVALID = {"rep>1 ran with the rep-1 seed (fixed in evalkit 2026-12-13)": "seed_reused",
                  "request lacked the config's sampling params (runner bug, fixed 2026-12-13)": "sampling_missing"}
LEGACY_SUPERSEDED = "superseded by sample "   # + "<id>: <why>"
LEGACY_SERVER_DOWN = ("HTTP 5", "HTTP Error 5", "URLError", "Connection refused", "RemoteDisconnected",
                      "ConnectionResetError", "server exited", "http 5", "<urlopen error",
                      "Remote end closed connection", "Connection reset")
NEW_OK_INDEX = ("CREATE UNIQUE INDEX ux_sample_ok ON sample(task_version_id, config_version_id, params_hash, rep)"
                " WHERE status = 'ok' AND superseded_by IS NULL AND invalid_code IS NULL")
IGNORE_RUNS = "EVALKIT_MIGRATE_IGNORE_RUNS"   # run ids the migration may leave unfinished (crashed runs)


def legacy_error_kind(text: str, default: str = "request") -> str:
    """The error_kind of an error known only as text: the errors stored before error_kind existed, and harness
    records whose failed request was not watched (the November imports). default: the kind of any other text."""
    if any(t in text for t in LEGACY_SERVER_DOWN):
        return "server_down"
    if "timed out" in text:
        return "timeout"
    return default


class UnfinishedRuns(RuntimeError):
    """The answer-state migration would run while runs are unfinished: code from before it may still be writing."""

    def __init__(self, run_ids):
        self.run_ids = run_ids
        ids = ",".join(map(str, run_ids))
        super().__init__(
            f"runs {ids} are unfinished (status running): the database moves to schema {SCHEMA_VERSION} only when no"
            f" run is going, because a run on older evalkit code would keep writing the old answer states. Let them"
            f" finish or stop them. If they crashed and will never finish, run this once with {IGNORE_RUNS}={ids}.")


def answer_state_pending(con) -> bool:
    """Is the database in the shape from before schema 5 (or part of it)? Checked by state, not by a marker."""
    cols = {r["name"] for r in con.execute("PRAGMA table_info(sample)")}
    if not cols:   # a new database: SCHEMA makes the current shape
        return False
    if "error" in cols or any(c not in cols for c, _ in ANSWER_STATE_COLUMNS):
        return True
    index = con.execute("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'ux_sample_ok'").fetchone()
    triggers = con.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'trigger' AND name LIKE"
                           " 'sample_status_%'").fetchone()[0]
    old = con.execute("SELECT 1 FROM sample WHERE status NOT IN ('ok', 'error') OR (status = 'error' AND"
                      " error_kind IS NULL) LIMIT 1").fetchone()
    return bool(not index or "superseded_by" not in index[0] or triggers < 2 or old)


def migrate_answer_state(con) -> dict:
    """Schema 5: answer states move out of sample.status and the text in sample.error (now error_detail) into
    their own columns. Status 'superseded' + "superseded by sample N: why" becomes status ok + superseded_by N +
    superseded_note (the note, kept); status 'invalid' + its reason becomes ok + invalid_code + invalid_note (the
    reason); an error gets its error_kind. A trigger then refuses any other status.

    All of it, schema changes and data, is one transaction that writes schema_version last: a failure leaves the
    database as it was, readable by the code from before. Refuses to start while a run is unfinished
    (UnfinishedRuns). Does nothing on a database already in the new shape. Returns {what: rows changed}."""
    if not answer_state_pending(con):
        return {}
    running = [r[0] for r in con.execute("SELECT id FROM run WHERE status = 'running' ORDER BY id")]
    allowed = {int(x) for x in os.environ.get(IGNORE_RUNS, "").replace(",", " ").split()}
    if [r for r in running if r not in allowed]:
        raise UnfinishedRuns(running)
    con.commit()
    n = {}
    con.execute("BEGIN IMMEDIATE")
    try:
        con.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("CREATE TABLE IF NOT EXISTS invalid_reason (code TEXT PRIMARY KEY, meaning TEXT NOT NULL)")
        con.execute("CREATE TABLE IF NOT EXISTS error_kind (kind TEXT PRIMARY KEY, meaning TEXT NOT NULL)")
        seed_codes(con)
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
                        [(legacy_error_kind(r["error_detail"] or ""), r["id"]) for r in rows])
        n["error"] = len(rows)
        other = con.execute("SELECT DISTINCT status FROM sample WHERE status NOT IN ('ok', 'error')").fetchall()
        if other:
            raise RuntimeError(f"sample.status values this migration does not know: {[r[0] for r in other]}")
        for sql in STATUS_GUARD.splitlines():
            con.execute(sql)
        con.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    return n


def upsert_config_version(con, name: str, spec: dict) -> int:
    """The config_version id of this exact setup of config `name`. A setup not seen before becomes the config's
    next version (the config itself is created on its first version)."""
    h = config_hash(spec)
    row = con.execute("SELECT cv.id, cv.config_id, c.name FROM config_version cv JOIN config c ON c.id = cv.config_id"
                      " WHERE cv.hash=?", (h,)).fetchone()
    if row:
        if name and row["name"] != name:   # renamed config file: the config keeps its versions under the new name
            other = con.execute("SELECT id FROM config WHERE name=?", (name,)).fetchone()
            if other:   # the name belongs to another config already: this setup becomes its next version
                con.execute("UPDATE config_version SET config_id=?, version=? WHERE id=?",
                            (other["id"], _next_version(con, other["id"]), row["id"]))
            else:
                con.execute("UPDATE config SET name=? WHERE id=?", (name, row["config_id"]))
            con.execute("UPDATE config_version SET spec=? WHERE id=?", (jdump(spec), row["id"]))
            con.commit()
        return row["id"]
    cfg = con.execute("SELECT id FROM config WHERE name=?", (name,)).fetchone()
    cfg_id = cfg["id"] if cfg else con.execute("INSERT INTO config(name, created_at) VALUES (?,?)",
                                               (name, time.time())).lastrowid
    cur = con.execute("INSERT INTO config_version(config_id, version, hash, spec, created_at) VALUES (?,?,?,?,?)",
                      (cfg_id, _next_version(con, cfg_id), h, jdump(spec), time.time()))
    con.commit()
    return cur.lastrowid


def _next_version(con, config_id) -> int:
    return con.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM config_version WHERE config_id=?",
                       (config_id,)).fetchone()[0]


def upsert_hashed(con, table: str, name_or_none, spec: dict) -> int:
    """Insert an environment row keyed by the hash of its spec; return its id. table="config" (older callers)
    means a config version: see upsert_config_version."""
    if table == "config":
        return upsert_config_version(con, name_or_none, spec)
    h = sha(spec)
    row = con.execute(f"SELECT id FROM {table} WHERE hash=?", (h,)).fetchone()
    if row:
        return row["id"]
    cur = con.execute(f"INSERT INTO {table}(hash, spec, created_at) VALUES (?,?,?)", (h, jdump(spec), time.time()))
    con.commit()
    return cur.lastrowid
