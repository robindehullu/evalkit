"""SQLite schema and small helpers. One database file holds everything."""
import hashlib
import json
import sqlite3
import time
from pathlib import Path

SCHEMA_VERSION = 4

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

CREATE TABLE IF NOT EXISTS sample (
  id              INTEGER PRIMARY KEY,
  run_id          INTEGER NOT NULL REFERENCES run(id),
  task_version_id INTEGER NOT NULL REFERENCES task_version(id),
  config_version_id INTEGER NOT NULL REFERENCES config_version(id),
  params_hash     TEXT NOT NULL,
  params          TEXT NOT NULL,          -- generation params JSON
  rep             INTEGER NOT NULL,       -- 1-based
  status          TEXT NOT NULL,          -- ok | error | invalid | superseded (a rerun replaced this stale answer)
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
CREATE UNIQUE INDEX IF NOT EXISTS ux_sample_ok ON sample(task_version_id, config_version_id, params_hash, rep) WHERE status = 'ok';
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
       c.name AS config, c.id AS config_id, cv.id AS config_version_id, cv.version AS config_version,
       s.wall_s, s.prompt_tokens, s.gen_tokens, s.prompt_tps, s.gen_tps, s.draft_n, s.draft_accepted,
       s.vram_peak_mib, s.rss_peak_mib, s.finish_reason,
       g.grader, g.score, g.passed, g.judge_model
FROM sample s
JOIN task_version tv ON tv.id = s.task_version_id
JOIN config_version cv ON cv.id = s.config_version_id
JOIN config c ON c.id = cv.config_id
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
    split_config_versions(con)   # before SCHEMA: its tables and indexes assume configs and their versions apart
    con.execute("PRAGMA foreign_keys=ON")
    con.executescript(SCHEMA)
    con.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
    con.commit()
    migrate(con)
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


def stale_sql(s="s", cv="cv", ci="ci") -> str:
    """SQL for 'this ok answer is stale': it still counts until a rerun replaces it (the old row then becomes
    'superseded'). Stale = made without the now enforced answer format (structured.py), or made by an older
    version of its config (the yaml now resolves to another setup); imported answers are never stale this way.
    s = sample, cv = its config_version, ci = its config_version_info."""
    return (f"(COALESCE({s}.structured, '') = 'stale'"
            f" OR (COALESCE({cv}.is_current, 1) = 0 AND COALESCE({ci}.imported, 0) = 0))")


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
