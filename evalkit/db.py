"""SQLite schema and small helpers. One database file holds everything."""
import hashlib
import json
import sqlite3
import time
from pathlib import Path

SCHEMA_VERSION = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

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

CREATE TABLE IF NOT EXISTS config (
  id          INTEGER PRIMARY KEY,
  name        TEXT NOT NULL,
  hash        TEXT NOT NULL UNIQUE,
  spec        TEXT NOT NULL,             -- resolved spec incl. file hashes, server version, argv
  created_at  REAL NOT NULL
);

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
  config_id      INTEGER NOT NULL REFERENCES config(id),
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

CREATE TABLE IF NOT EXISTS sample (
  id              INTEGER PRIMARY KEY,
  run_id          INTEGER NOT NULL REFERENCES run(id),
  task_version_id INTEGER NOT NULL REFERENCES task_version(id),
  config_id       INTEGER NOT NULL REFERENCES config(id),
  params_hash     TEXT NOT NULL,
  params          TEXT NOT NULL,          -- generation params JSON
  rep             INTEGER NOT NULL,       -- 1-based
  status          TEXT NOT NULL,          -- ok | error | invalid | superseded (replaced by a structured-output rerun)
  error           TEXT,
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
CREATE UNIQUE INDEX IF NOT EXISTS ux_sample_ok ON sample(task_version_id, config_id, params_hash, rep) WHERE status = 'ok';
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
CREATE TABLE IF NOT EXISTS config_info (          -- what a config is, beside its exact spec in config
  config_id INTEGER PRIMARY KEY REFERENCES config(id), model_id INTEGER REFERENCES model(id), quant TEXT,
  variant TEXT, engine TEXT, engine_build TEXT, context INTEGER, sampling TEXT, imported INTEGER NOT NULL DEFAULT 0);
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

CREATE VIEW IF NOT EXISTS v_grade_latest AS
SELECT g.* FROM grade g
WHERE g.id = (SELECT g2.id FROM grade g2 WHERE g2.sample_id = g.sample_id AND g2.grader = g.grader
              ORDER BY g2.created_at DESC, g2.id DESC LIMIT 1);

CREATE VIEW IF NOT EXISTS v_sample AS
SELECT s.id AS sample_id, s.run_id, s.rep, s.status, s.params_hash,
       tv.task_id, tv.version AS task_version, tv.is_current, tv.labels, tv.difficulty,
       c.name AS config, c.id AS config_id,
       s.wall_s, s.prompt_tokens, s.gen_tokens, s.prompt_tps, s.gen_tps, s.draft_n, s.draft_accepted,
       s.vram_peak_mib, s.rss_peak_mib, s.finish_reason,
       g.grader, g.score, g.passed, g.judge_model
FROM sample s
JOIN task_version tv ON tv.id = s.task_version_id
JOIN config c ON c.id = s.config_id
LEFT JOIN v_grade_latest g ON g.sample_id = s.id;
"""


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
    con.execute("PRAGMA foreign_keys=ON")
    con.executescript(SCHEMA)
    con.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
    con.commit()
    migrate(con)
    return con


def config_hash(spec: dict) -> str:
    """A config's identity is its setup, not its name (renaming keeps its results)."""
    return sha({k: v for k, v in spec.items() if k not in ("name", "description")})


NEW_COLUMNS = {
    "run": [("suite_version_id", "INTEGER REFERENCES suite_version(id)"), ("collection", "TEXT")],
    "suite": [("kind", "TEXT NOT NULL DEFAULT 'suite'")],
    "sample": [("gpu_power_avg_w", "REAL"), ("gpu_power_peak_w", "REAL"), ("gpu_energy_j", "REAL"),
               ("gpu_temp_peak_c", "INTEGER"), ("gpu_util_avg_pct", "REAL"), ("gpu_clock_avg_mhz", "REAL"),
               ("cpu_util_avg_pct", "REAL"), ("ram_used_peak_mib", "INTEGER"),
               ("structured", "TEXT")],   # answer-format enforcement state, see evalkit/structured.py
}


def migrate(con):
    """Bring stored data to the current rules: new columns; names are not part of task or config identity."""
    for table, cols in NEW_COLUMNS.items():
        have = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
        for name, typ in cols:
            if name not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
    con.commit()
    from .views import create_views
    create_views(con)
    done = {r["key"] for r in con.execute("SELECT key FROM meta")}
    from .tasks import content_hash
    # one-off rehashes when the hash rules change; rows that now hash the same keep the plain hash on the
    # current/newest one, the others get -superseded-<id>
    for key, targets in (("hash_rules_v2", (("task_version", "files", content_hash, "is_current DESC, id DESC"),
                                            ("config", "spec", config_hash, "id DESC"))),      # names left out
                         ("hash_rules_v3", (("task_version", "files", content_hash, "is_current DESC, id DESC"),))):
        if key in done:                                                                       # ^ grader left out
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
        con.execute("INSERT INTO meta VALUES (?, '2026-12-13')", (key,))
        con.commit()


def upsert_hashed(con, table: str, name_or_none, spec: dict) -> int:
    """Insert a config/environment row keyed by the hash of its spec; return its id."""
    h = config_hash(spec) if table == "config" else sha(spec)
    row = con.execute(f"SELECT id, {'name' if table == 'config' else 'NULL AS name'} FROM {table} WHERE hash=?",
                      (h,)).fetchone()
    if row:
        if table == "config" and name_or_none and row["name"] != name_or_none:   # renamed config file
            con.execute("UPDATE config SET name=?, spec=? WHERE id=?", (name_or_none, jdump(spec), row["id"]))
            con.commit()
        return row["id"]
    if table == "config":
        cur = con.execute("INSERT INTO config(name, hash, spec, created_at) VALUES (?,?,?,?)",
                          (name_or_none, h, jdump(spec), time.time()))
    else:
        cur = con.execute(f"INSERT INTO {table}(hash, spec, created_at) VALUES (?,?,?)", (h, jdump(spec), time.time()))
    con.commit()
    return cur.lastrowid
