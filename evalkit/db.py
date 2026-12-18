"""The database: opening it, its tables, and small helpers. One database file holds everything.

Opening changes nothing (connect). The shape of the file is the business of evalkit/migrations.py, run by
`evalkit migrate`; filling it from the repo is evalkit/sync.py (`evalkit sync`)."""
import hashlib
import json
import sqlite3
import time
from pathlib import Path

# sample.error_kind: why an answer failed (runner.AnswerError and its subclasses raise them). `evalkit migrate` stores
# them in table error_kind, which sample.error_kind references: a new kind needs a new entry here and a migrate.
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


# The tables as of schema 5. A new database gets them from migration step 4 (and the index and triggers on sample
# from step 5); an older one keeps its tables and the steps change them. A later change to the shape is a step of its
# own in evalkit/migrations.py, never an edit here.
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
  golden      TEXT,                      -- JSON; the answer key before schema 8 (now expected, reference), no longer read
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
  hash        TEXT NOT NULL UNIQUE,      -- config_hash(name, spec)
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


def jdump(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False, default=str)


def sha(x) -> str:
    if not isinstance(x, (bytes, str)):
        x = jdump(x)
    if isinstance(x, str):
        x = x.encode()
    return hashlib.sha256(x).hexdigest()


class SchemaMismatch(RuntimeError):
    """The database is not at the schema this code is written for: run `evalkit migrate`."""

    def __init__(self, path, have: int, want: int):
        self.have, self.want = have, want
        if not Path(path).exists():
            msg = f"no database at {path}: `evalkit migrate` creates it"
        elif have < want:
            msg = (f"{path} is at schema {have}, this code needs schema {want}: run `evalkit migrate` (back up the"
                   f" database first)")
        else:
            msg = f"{path} is at schema {have}, newer than this code (schema {want}): update evalkit"
        super().__init__(msg)


class HashNotByRule(RuntimeError):
    """A stored config version has the hash of another config's setup: the hash was not made by config_hash (a config
    renamed by hand, or a database that `evalkit migrate` has not re-keyed)."""


class CodesMissing(SchemaMismatch):
    """The database is at this code's schema but lacks codes this code may write (error_kind, invalid_reason)."""

    def __init__(self, path, have: int, missing: list[str]):
        self.have, self.want, self.missing = have, have, missing
        RuntimeError.__init__(self, f"{path} lacks the codes {', '.join(missing)} that this code may write: run"
                                    " `evalkit migrate`")


def db_path(con) -> str:
    """The file of a connection's main database."""
    return next(r[2] for r in con.execute("PRAGMA database_list") if r[1] == "main")


def schema_version(con) -> int:
    """meta.schema_version, 0 for a database without one (new, or empty)."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone():
        return 0
    row = con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    return int(row[0]) if row else 0


def open_raw(path: Path) -> sqlite3.Connection:
    """The database file as it is, created when missing; for `evalkit migrate` (evalkit/migrations.py) only. Nothing
    is checked and no temporary views are made: a migration renames columns that the views read."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=60)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    return con


def connect(path: Path, readonly: bool = False) -> sqlite3.Connection:
    """Open the database. It changes nothing: migrations are `evalkit migrate`, syncing is `evalkit sync`.

    readonly: open the file read-only (`mode=ro`), for commands that only read (report, show, dry runs). A database
    behind this code's schema raises SchemaMismatch either way; one ahead of it is refused for writing only. The
    views on this connection are TEMP copies made from views.py now, so evalkit reads with the rules of the code that
    runs, whatever views the file holds (`evalkit migrate` and `evalkit sync` refresh those for other readers)."""
    from . import migrations, views
    want = migrations.LATEST
    if not path.exists():
        raise SchemaMismatch(path, 0, want)
    if readonly:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=60)
    else:
        con = sqlite3.connect(path, timeout=60)
    con.row_factory = sqlite3.Row
    have = schema_version(con)
    if have < want or (have > want and not readonly):
        con.close()
        raise SchemaMismatch(path, have, want)
    if not readonly:
        con.execute("PRAGMA foreign_keys=ON")
        missing = codes_missing(con)
        if missing:
            con.close()
            raise CodesMissing(path, have, missing)
    views.temp_views(con)
    return con


# Keys of a resolved spec that are not the setup: `launch` is how this machine starts it (command, port, file paths).
NOT_SETUP = ("name", "description", "launch")


def setup_hash(spec: dict) -> str:
    """The hash of a setup alone, whatever config holds it: the resolved spec without NOT_SETUP.
    explore matches its candidates by it (a renamed candidate keeps its measurements)."""
    return sha({k: v for k, v in spec.items() if k not in NOT_SETUP})


def config_hash(name: str, spec: dict) -> str:
    """A config version's identity: the config's name and its resolved setup (configs.resolve). Two config yamls
    that resolve to the same setup are two configs with versions of their own. The name is the config's, not the
    one a stored spec carries (a config renamed before this rule keeps the old name in its stored specs)."""
    return sha({"config": name, "setup": {k: v for k, v in spec.items() if k not in NOT_SETUP}})


NATIVE = "native"            # config_version.provenance: made by this evalkit
IMPORTED = "imported:"       # + <source>: imported from elsewhere (no exact spec, cannot be rerun)


def check_provenance(provenance: str) -> str:
    """provenance itself when it is `native` or `imported:<source>`; ValueError otherwise."""
    if provenance != NATIVE and not (provenance.startswith(IMPORTED) and len(provenance) > len(IMPORTED)):
        raise ValueError(f"provenance is {NATIVE!r} or '{IMPORTED}<source>', not {provenance!r}")
    return provenance


def seed_codes(con):
    """The codes sample.error_kind and sample.invalid_code may hold (db.ERROR_KINDS, db.INVALID_REASONS). `evalkit
    migrate` stores them; a writing connection refuses a database that lacks one (codes_missing)."""
    con.executemany("INSERT OR IGNORE INTO error_kind(kind, meaning) VALUES (?, ?)", ERROR_KINDS.items())
    con.executemany("INSERT OR IGNORE INTO invalid_reason(code, meaning) VALUES (?, ?)", INVALID_REASONS.items())


def codes_missing(con) -> list[str]:
    have = {r[0] for r in con.execute("SELECT kind FROM error_kind UNION ALL SELECT code FROM invalid_reason")}
    return sorted((set(ERROR_KINDS) | set(INVALID_REASONS)) - have)


# Errors stored as text before they had a kind (sample.error before schema 5): legacy_error_kind reads them.
LEGACY_SERVER_DOWN = ("HTTP 5", "HTTP Error 5", "URLError", "Connection refused", "RemoteDisconnected",
                      "ConnectionResetError", "server exited", "http 5", "<urlopen error",
                      "Remote end closed connection", "Connection reset")


def legacy_error_kind(text: str, default: str = "request") -> str:
    """The error_kind of an error known only as text: the errors stored before error_kind existed, and harness
    records whose failed request was not watched (the November imports). default: the kind of any other text."""
    if any(t in text for t in LEGACY_SERVER_DOWN):
        return "server_down"
    if "timed out" in text:
        return "timeout"
    return default


def upsert_config_version(con, name: str, spec: dict, provenance: str = NATIVE, *, label: str) -> int:
    """The config_version id of this exact setup of config `name` (config_hash). A setup not seen before becomes the
    config's next version (the config itself is created on its first version, with `label`, its model variant as
    configs.display_name gives it; sync keeps it current). provenance: where the version's answers come from,
    `native` or `imported:<source>` (check_provenance); not part of the identity."""
    check_provenance(provenance)
    if not label:
        raise ValueError(f"config {name}: no label (configs.display_name gives the model variant)")
    h = config_hash(name, spec)
    vid = version_for(con, h)
    row = vid and con.execute("SELECT cv.id, c.name FROM config_version cv JOIN config c ON c.id = cv.config_id"
                              " WHERE cv.id=?", (vid,)).fetchone()
    if row:
        if row["name"] != name:   # the name is part of the hash: only a hash made by another rule gets here
            raise HashNotByRule(f"config version {row['id']} of {row['name']} has the hash of {name}'s setup: its"
                                " hash was not made by db.config_hash (run `evalkit migrate`)")
        return row["id"]
    cfg = con.execute("SELECT id FROM config WHERE name=?", (name,)).fetchone()
    cfg_id = cfg["id"] if cfg else con.execute("INSERT INTO config(name, label, created_at) VALUES (?,?,?)",
                                               (name, label, time.time())).lastrowid
    cur = con.execute("INSERT INTO config_version(config_id, version, hash, spec, created_at, provenance)"
                      " VALUES (?,?,?,?,?,?)",
                      (cfg_id, _next_version(con, cfg_id), h, jdump(spec), time.time(), provenance))
    con.commit()
    return cur.lastrowid


def version_for(con, version_hash: str) -> int | None:
    """The config_version id a setup's hash (config_hash) stands for: the version stored with that hash, else the
    version another build of whose setup was accepted as the same (table accepted_build, evalkit/builds.py); None
    when neither has it."""
    row = con.execute("SELECT id FROM config_version WHERE hash = ? UNION ALL"
                      " SELECT config_version_id FROM accepted_build WHERE hash = ? LIMIT 1",
                      (version_hash, version_hash)).fetchone()
    return row[0] if row else None


def set_current(con, config_name: str, version_hash: str) -> bool:
    """Which version of a config is current: the one the yaml resolves to now (version_for the config_hash of its
    name and setup), and no other. A version that has not run yet has no row, so then none is current. Answers of the
    versions that are not current are out of date (fact_answer.outdated_config). Returns whether another version was
    current."""
    vid = version_for(con, version_hash)
    other = con.execute("SELECT 1 FROM config_version cv JOIN config c ON c.id = cv.config_id WHERE c.name = ?"
                        " AND cv.is_current = 1 AND cv.id IS NOT ?", (config_name, vid)).fetchone()
    con.execute("UPDATE config_version SET is_current = (id IS ?) WHERE config_id = (SELECT id FROM config"
                " WHERE name = ?)", (vid, config_name))
    return bool(other)


def _next_version(con, config_id) -> int:
    return con.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM config_version WHERE config_id=?",
                       (config_id,)).fetchone()[0]


def upsert_hashed(con, table: str, name_or_none, spec: dict) -> int:
    """Insert an environment row keyed by the hash of its spec; return its id. A config version is
    upsert_config_version."""
    if table == "config":
        raise ValueError("a config version is db.upsert_config_version, with its label")
    h = sha(spec)
    row = con.execute(f"SELECT id FROM {table} WHERE hash=?", (h,)).fetchone()
    if row:
        return row["id"]
    cur = con.execute(f"INSERT INTO {table}(hash, spec, created_at) VALUES (?,?,?)", (h, jdump(spec), time.time()))
    con.commit()
    return cur.lastrowid
