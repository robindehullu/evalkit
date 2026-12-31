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
    "server_error": "the server is up, but failed on this request (HTTP 500 with its own error.type), for example "
                    "because it could not read what the model wrote",
    "timeout": "no reply within the task's time limit",
    "token_limit": "the server refused the request: prompt and reply do not fit in its context",
    "harness": "an external harness (harnesses/) ended the task with an error of its own",
    "request": "the server refused this request (HTTP 4xx) or sent a reply evalkit cannot read",
}
# sample.ended_by: how an answer that is no error ended (evalkit/stream.py sets it). Stored in table ended_by, as above.
ENDED_BY = {
    "model": "the model stopped by itself",
    "context": "its context was full",
    "token_cap": "it reached the token limit evalkit or the harness set, below its context",
    "loop": "evalkit cut it, because it kept repeating itself",
    "time_limit": "it reached the time limit",
    "agent_limit": "the agent task ran out of its total turns or tokens",
}
INVALID_REASONS = {   # sample.invalid_code -> what was wrong with the answers set aside
    "seed_reused": "rep>1 ran with the rep-1 seed (runner bug, fixed in evalkit 2026-12-13)",
    "sampling_missing": "the request lacked the config's sampling params (runner bug, fixed 2026-12-13)",
    "build_unrepresentative": "made with an engine build shown not to give accurate or representative results",
    "speed_unrepresentative": "something outside the config and its engine build distorted its speed and duration",
}


# The tables of this code's schema. A new database gets them from the baseline step in evalkit/migrations.py.
# A later change to the shape is a step of its own there, never an edit here.
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS environment (
  id INTEGER PRIMARY KEY, hash TEXT NOT NULL UNIQUE, spec TEXT NOT NULL, created_at REAL NOT NULL);

CREATE TABLE IF NOT EXISTS developer (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, country TEXT, url TEXT);
CREATE TABLE IF NOT EXISTS model (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, family TEXT, developer_id INTEGER REFERENCES developer(id),
  architecture TEXT, params_b REAL, active_params_b REAL, context_max INTEGER, modalities TEXT, license TEXT,
  released TEXT, source TEXT, notes TEXT);

CREATE TABLE IF NOT EXISTS config (        -- one per config yaml; sync writes the row before the first run
  id          INTEGER PRIMARY KEY,
  name        TEXT NOT NULL UNIQUE,
  created_at  REAL NOT NULL,
  status      TEXT,                      -- preferred / archived / test / active
  status_note TEXT,
  label       TEXT,                      -- the name it is shown with (configs.display_name)
  retired     INTEGER NOT NULL DEFAULT 0,
  vision      INTEGER NOT NULL DEFAULT 0, -- what the yaml can take (evalkit/support.py)
  context     INTEGER,                   -- tokens, NULL = unknown
  thinking    INTEGER NOT NULL DEFAULT 1, -- 0: it answers without thinking (support.thinks)
  languages   TEXT,                      -- JSON list of codes the model's maker lists, NULL = unknown (evalkit/support.py)
  effort      TEXT,                      -- how hard it thinks (specs.EFFORTS), NULL = not stated (support.effort)
  effort_of   TEXT                       -- the config whose file made this one for a further effort, NULL: a file's own
);

CREATE TABLE IF NOT EXISTS config_version (
  id          INTEGER PRIMARY KEY,
  config_id   INTEGER NOT NULL REFERENCES config(id),
  version     INTEGER NOT NULL,
  hash        TEXT NOT NULL UNIQUE,      -- config_hash(name, spec)
  spec        TEXT NOT NULL,
  created_at  REAL NOT NULL,
  is_current  INTEGER NOT NULL DEFAULT 0, -- 1 = the setup the yaml resolves to now
  provenance  TEXT NOT NULL DEFAULT 'native'
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_config_version ON config_version(config_id, version);

CREATE TABLE IF NOT EXISTS config_version_info (
  config_version_id INTEGER PRIMARY KEY REFERENCES config_version(id), model_id INTEGER REFERENCES model(id),
  quant TEXT, variant TEXT, engine TEXT, engine_build TEXT, context INTEGER, sampling TEXT);

CREATE TABLE IF NOT EXISTS task_version (
  id          INTEGER PRIMARY KEY,
  task_id     TEXT NOT NULL,
  version     INTEGER NOT NULL,
  hash        TEXT NOT NULL UNIQUE,
  path        TEXT NOT NULL,
  title       TEXT,
  labels      TEXT NOT NULL,
  difficulty  TEXT,
  spec        TEXT NOT NULL,
  prompt      TEXT NOT NULL,
  system      TEXT,
  golden      TEXT,                      -- the answer key before schema 8; no longer read
  expected    TEXT,
  reference   TEXT,
  files       TEXT NOT NULL,
  created_at  REAL NOT NULL,
  is_current  INTEGER NOT NULL DEFAULT 1,
  UNIQUE (task_id, version)
);
CREATE INDEX IF NOT EXISTS ix_tv_task ON task_version(task_id, is_current);

CREATE TABLE IF NOT EXISTS category (name TEXT PRIMARY KEY, description TEXT);
CREATE TABLE IF NOT EXISTS task (
  id TEXT PRIMARY KEY, category TEXT REFERENCES category(name), title TEXT, aka TEXT, path TEXT);

CREATE TABLE IF NOT EXISTS suite (
  name TEXT PRIMARY KEY, description TEXT, aka TEXT,
  current_version_id INTEGER REFERENCES suite_version(id),
  kind TEXT NOT NULL DEFAULT 'suite', retired INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS suite_version (
  id INTEGER PRIMARY KEY, suite TEXT NOT NULL, version INTEGER NOT NULL, hash TEXT NOT NULL UNIQUE, reps INTEGER,
  params TEXT, params_hash TEXT, n_tasks INTEGER, created_at REAL NOT NULL, note TEXT, UNIQUE (suite, version));
CREATE TABLE IF NOT EXISTS suite_member (
  collection TEXT NOT NULL, position INTEGER NOT NULL, member TEXT NOT NULL,
  PRIMARY KEY (collection, position));
CREATE TABLE IF NOT EXISTS suite_version_task (
  suite_version_id INTEGER NOT NULL REFERENCES suite_version(id),
  task_version_id INTEGER NOT NULL REFERENCES task_version(id),
  PRIMARY KEY (suite_version_id, task_version_id));

CREATE TABLE IF NOT EXISTS queue_item (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  kind        TEXT NOT NULL CHECK (kind IN ('suite_run', 'study')),
  suite       TEXT, config TEXT, study TEXT, reps INTEGER, notes TEXT,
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
);
CREATE INDEX IF NOT EXISTS ix_queue_item_line ON queue_item(removed_at, position);
CREATE TABLE IF NOT EXISTS queue_control (
  id INTEGER PRIMARY KEY CHECK (id = 1), on_hold INTEGER NOT NULL DEFAULT 0, changed_at REAL);
CREATE TABLE IF NOT EXISTS lease (
  resource    TEXT PRIMARY KEY CHECK (resource IN ('gpu', 'worker')),
  holder_pid  INTEGER NOT NULL,
  purpose     TEXT NOT NULL CHECK (purpose IN ('queue_item', 'run', 'study', 'survey', 'worker')),
  queue_item_id INTEGER REFERENCES queue_item(id),
  run_id      INTEGER REFERENCES run(id),
  explore_run_id INTEGER REFERENCES explore_run(id),
  acquired_at REAL NOT NULL, renewed_at REAL NOT NULL, expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS model_server (
  pid INTEGER PRIMARY KEY, argv TEXT NOT NULL, config TEXT, log TEXT, started_at REAL NOT NULL,
  holder_pid INTEGER, kept_at REAL, env TEXT);

CREATE TABLE IF NOT EXISTS run (
  id             INTEGER PRIMARY KEY,
  suite          TEXT NOT NULL,
  suite_version_id INTEGER REFERENCES suite_version(id),
  collection     TEXT,
  config_version_id INTEGER NOT NULL REFERENCES config_version(id),
  environment_id INTEGER NOT NULL REFERENCES environment(id),
  params_hash    TEXT NOT NULL,
  argv           TEXT,
  evalkit_commit TEXT,
  evalkit_dirty  INTEGER,
  evalkit_diff_sha TEXT,
  started_at     REAL NOT NULL,
  finished_at    REAL,
  status         TEXT NOT NULL DEFAULT 'running',
  notes          TEXT,
  load_s         REAL,
  server_log     TEXT,
  queue_item_id  INTEGER REFERENCES queue_item(id),
  engine_build   TEXT
);

CREATE TABLE IF NOT EXISTS invalid_reason (code TEXT PRIMARY KEY, meaning TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS error_kind (kind TEXT PRIMARY KEY, meaning TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS sample (
  id              INTEGER PRIMARY KEY,
  run_id          INTEGER NOT NULL REFERENCES run(id),
  task_version_id INTEGER NOT NULL REFERENCES task_version(id),
  config_version_id INTEGER NOT NULL REFERENCES config_version(id),
  params_hash     TEXT NOT NULL,
  params          TEXT NOT NULL,
  rep             INTEGER NOT NULL,
  status          TEXT NOT NULL,
  error_kind      TEXT REFERENCES error_kind(kind),
  error_detail    TEXT,
  superseded_by   INTEGER REFERENCES sample(id),
  superseded_note TEXT,
  invalid_code    TEXT REFERENCES invalid_reason(code),
  invalid_note    TEXT,
  request         TEXT NOT NULL,
  response        TEXT,
  content         TEXT,
  reasoning       TEXT,
  finish_reason   TEXT,
  started_at      REAL NOT NULL,
  duration_s      REAL,
  prompt_tokens   INTEGER, gen_tokens INTEGER, prompt_tps REAL, gen_tps REAL,
  draft_n         INTEGER, draft_accepted INTEGER,
  vram_peak_mib   INTEGER, rss_peak_mib INTEGER, extra TEXT,
  gpu_power_avg_w REAL, gpu_power_peak_w REAL, gpu_energy_j REAL, gpu_temp_peak_c INTEGER,
  gpu_util_avg_pct REAL, gpu_clock_avg_mhz REAL, cpu_util_avg_pct REAL, ram_used_peak_mib INTEGER,
  structured      TEXT
);
CREATE INDEX IF NOT EXISTS ix_sample_run ON sample(run_id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_sample_ok ON sample(task_version_id, config_version_id, params_hash, rep)
  WHERE status = 'ok' AND superseded_by IS NULL AND invalid_code IS NULL;
CREATE TRIGGER IF NOT EXISTS sample_status_insert BEFORE INSERT ON sample
  WHEN NEW.status NOT IN ('ok', 'error')
  BEGIN SELECT RAISE(ABORT, 'sample.status is ok or error (replaced: superseded_by, set aside: invalid_code)'); END;
CREATE TRIGGER IF NOT EXISTS sample_status_update BEFORE UPDATE OF status ON sample
  WHEN NEW.status NOT IN ('ok', 'error')
  BEGIN SELECT RAISE(ABORT, 'sample.status is ok or error (replaced: superseded_by, set aside: invalid_code)'); END;

CREATE TABLE IF NOT EXISTS grade (
  id             INTEGER PRIMARY KEY,
  sample_id      INTEGER NOT NULL REFERENCES sample(id),
  grader         TEXT NOT NULL,
  grader_version TEXT NOT NULL,
  score          REAL, passed INTEGER, details TEXT,
  judge_model    TEXT, judge_raw TEXT, input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL,
  created_at     REAL NOT NULL,
  UNIQUE (sample_id, grader, grader_version)
);
CREATE TABLE IF NOT EXISTS grade_override (
  id INTEGER PRIMARY KEY,
  grade_id INTEGER NOT NULL REFERENCES grade(id),
  score REAL, passed INTEGER, details TEXT,
  reason TEXT NOT NULL CHECK (trim(reason) <> ''),
  made_by TEXT NOT NULL CHECK (trim(made_by) <> ''),
  created_at REAL NOT NULL,
  carried_from INTEGER REFERENCES grade_override(id)
);
CREATE INDEX IF NOT EXISTS ix_grade_override_grade ON grade_override(grade_id);

CREATE TABLE IF NOT EXISTS file_hash (
  path TEXT NOT NULL, size INTEGER NOT NULL, mtime REAL NOT NULL, sha256 TEXT NOT NULL, source TEXT NOT NULL,
  PRIMARY KEY (path, size, mtime));

CREATE TABLE IF NOT EXISTS explore_run (
  id INTEGER PRIMARY KEY, study TEXT NOT NULL, study_hash TEXT NOT NULL, spec TEXT NOT NULL, rounds INTEGER,
  environment_id INTEGER REFERENCES environment(id), evalkit_commit TEXT, argv TEXT, notes TEXT,
  started_at REAL NOT NULL, finished_at REAL, status TEXT NOT NULL,
  evalkit_dirty INTEGER, evalkit_diff_sha TEXT, queue_item_id INTEGER REFERENCES queue_item(id)
);
CREATE TABLE IF NOT EXISTS explore_candidate (
  id INTEGER PRIMARY KEY, explore_run_id INTEGER NOT NULL REFERENCES explore_run(id), grp TEXT NOT NULL,
  name TEXT NOT NULL, axes TEXT, is_reference INTEGER NOT NULL DEFAULT 0, base_config TEXT, hash TEXT, spec TEXT,
  out_after_round INTEGER, out_code TEXT, out_reason TEXT, stage INTEGER, rationale TEXT,
  UNIQUE(explore_run_id, grp, name)
);
CREATE TABLE IF NOT EXISTS explore_measure (
  id INTEGER PRIMARY KEY, candidate_id INTEGER NOT NULL REFERENCES explore_candidate(id), round INTEGER NOT NULL,
  probe TEXT NOT NULL, rep INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL, error TEXT, started_at REAL,
  duration_s REAL, load_s REAL, prompt_tokens INTEGER, prompt_tps REAL, gen_tokens INTEGER, gen_tps REAL,
  draft_n INTEGER, draft_accepted INTEGER, vram_mib INTEGER, rss_mib INTEGER, rss_anon_mib INTEGER,
  rss_file_mib INTEGER, ram_used_mib INTEGER, resident_mib INTEGER, gpu_power_avg_w REAL, text TEXT, extra TEXT
);
CREATE INDEX IF NOT EXISTS ix_explore_measure ON explore_measure(candidate_id, round);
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


class SetAsideError(ValueError):
    """set_aside was asked for answers it cannot name safely."""


class CodesMissing(SchemaMismatch):
    """The database is at this code's schema but lacks codes this code may write (error_kind, ended_by, invalid_reason)."""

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


class KeepError(ValueError):
    """keep_answers was asked to keep answers without evidence, or of setups that differ in more than their context."""


def setup_hash(spec: dict) -> str:
    """The hash of a setup alone, whatever config holds it: the resolved spec without NOT_SETUP.
    explore matches its candidates by it (a renamed candidate keeps its measurements)."""
    return sha({k: v for k, v in spec.items() if k not in NOT_SETUP})


def config_hash(name: str, spec: dict) -> str:
    """A config version's identity: the config's name and its resolved setup (configs.resolve) without the engine's
    build (`build`, and the files of role `library/...`): a newer build keeps the version and its answers, and each
    run records the build it used (run.engine_build; set_aside for a build shown to be wrong). Two config yamls
    that resolve to the same setup are two configs with versions of their own. The name is the config's, not the
    one a stored spec carries (a config renamed before this rule keeps the old name in its stored specs)."""
    setup = {k: v for k, v in spec.items() if k not in NOT_SETUP and k != "build"}
    if "files" in setup:
        setup["files"] = [f for f in setup["files"] if not str(f.get("role", "")).startswith("library/")]
    return sha({"config": name, "setup": setup})


def set_aside(con, config: str, build: str, reason: str, dry_run: bool = False) -> list[int]:
    """Set aside the answers `config` gave with the engine build whose commit starts with `build`, because that build's
    results are not accurate or representative (`reason`: the evidence). They stay, stop counting and are run again.
    Returns their ids; dry_run writes nothing."""
    if len(build) < 7 or not reason.strip():
        raise SetAsideError("name the build by at least 7 characters of its commit, and give the evidence as a reason")
    ids = [r[0] for r in con.execute(
        "SELECT sample_id FROM fact_answer WHERE config = ? AND valid AND instr(engine_build, ?) = 1 ORDER BY sample_id",
        (config, build))]
    if not dry_run:
        _mark_invalid(con, ids, "build_unrepresentative", f"build {build}: {reason}")
    return ids


def set_aside_runs(con, config: str, runs: list[int], reason: str, dry_run: bool = False) -> list[int]:
    """Set aside the answers `config` gave in `runs` (ids of table run), because something outside the config and its
    build distorted their speed (`reason`: the evidence). As in set_aside, they stay, stop counting and are run again;
    their scores stop counting too. Returns their ids; dry_run writes nothing."""
    if not runs or not reason.strip():
        raise SetAsideError("name at least one run, and give the evidence as a reason")
    for run in runs:
        got = con.execute("SELECT config FROM fact_run WHERE run_id = ?", (run,)).fetchone()
        if got is None or got[0] != config:
            raise SetAsideError(f"run {run} is " + ("not in the database" if got is None else f"a run of {got[0]}, not of {config}"))
    ids = [r[0] for r in con.execute(
        "SELECT sample_id FROM fact_answer WHERE valid AND run_id IN (SELECT value FROM json_each(?)) ORDER BY sample_id",
        (json.dumps(runs),))]
    if not dry_run:
        _mark_invalid(con, ids, "speed_unrepresentative", reason)
    return ids


def _mark_invalid(con, ids: list[int], code: str, note: str):
    con.executemany("UPDATE sample SET invalid_code = ?, invalid_note = ? WHERE id = ?", [(code, note, i) for i in ids])
    con.commit()


NATIVE = "native"            # config_version.provenance: made by this evalkit
IMPORTED = "imported:"       # + <source>: imported from elsewhere (no exact spec, cannot be rerun)


def check_provenance(provenance: str) -> str:
    """provenance itself when it is `native` or `imported:<source>`; ValueError otherwise."""
    if provenance != NATIVE and not (provenance.startswith(IMPORTED) and len(provenance) > len(IMPORTED)):
        raise ValueError(f"provenance is {NATIVE!r} or '{IMPORTED}<source>', not {provenance!r}")
    return provenance


def _has_ended_by(con) -> bool:
    """Table ended_by comes with migration step 21; the steps before it store and check codes too."""
    return con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ended_by'").fetchone() is not None


def seed_codes(con):
    """The codes sample.error_kind, sample.ended_by and sample.invalid_code may hold (db.ERROR_KINDS, db.ENDED_BY,
    db.INVALID_REASONS). `evalkit migrate` stores them; a writing connection refuses a database that lacks one (codes_missing)."""
    con.executemany("INSERT OR IGNORE INTO error_kind(kind, meaning) VALUES (?, ?)", ERROR_KINDS.items())
    if _has_ended_by(con):
        con.executemany("INSERT OR IGNORE INTO ended_by(code, meaning) VALUES (?, ?)", ENDED_BY.items())
    con.executemany("INSERT OR IGNORE INTO invalid_reason(code, meaning) VALUES (?, ?)", INVALID_REASONS.items())


def codes_missing(con) -> list[str]:
    tables = {"error_kind": ("kind", ERROR_KINDS), "invalid_reason": ("code", INVALID_REASONS)}
    if _has_ended_by(con):
        tables["ended_by"] = ("code", ENDED_BY)
    return sorted(code for table, (column, codes) in tables.items()
                  for code in set(codes) - {r[0] for r in con.execute(f"SELECT {column} FROM {table}")})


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
    config's next version (sync writes the config row first; a first run still creates it when it is missing, with
    `label`, the name it is shown with, from configs.display_name). provenance: where the version's answers come from,
    `native` or `imported:<source>` (check_provenance); not part of the identity."""
    check_provenance(provenance)
    if not label:
        raise ValueError(f"config {name}: no label (configs.display_name gives it)")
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


def keep_answers(con, config: str, spec: dict, reason: str, dry_run: bool = False) -> tuple[list[int], list[int]]:
    """Keep the answers of `config`'s older versions that differ from `spec`, its setup now, in nothing but
    settings.context, because the model answers the same and as fast (`reason`: the evidence). They stay valid for
    this one setup, except those the old context may have touched (views.kept_sql), which stay out of date. Returns
    the ids of the answers to current questions that are kept, and of those to ask again; dry_run writes nothing."""
    from . import views
    if not reason.strip():
        raise KeepError("give the evidence that the config is as fast with its new context as a reason")
    context = (spec.get("settings") or {}).get("context")
    if context is None:
        raise KeepError(f"config {config} states no context in its settings")
    now, versions = config_hash(config, spec), []
    for r in con.execute("SELECT cv.id, cv.hash, cv.spec FROM config_version cv JOIN config c ON c.id = cv.config_id"
                         " WHERE c.name = ? AND cv.provenance = ?", (config, NATIVE)):
        old = json.loads(r["spec"])
        if r["hash"] != now and "context" in (old.get("settings") or {}):
            if config_hash(config, {**old, "settings": {**old["settings"], "context": context}}) == now:
                versions.append(r["id"])
    if not versions:
        raise KeepError(f"no older version of config {config} differs from its setup now in the context alone")
    kept, again = [], []
    for sid, keep in con.execute(
            f"SELECT s.id, {views.kept_sql('1')} AND NOT s.outdated_limit FROM sample s"
            " JOIN config_version cv ON cv.id = s.config_version_id JOIN config c ON c.id = cv.config_id"
            f" JOIN task_version tv ON tv.id = s.task_version_id WHERE {views.VALID} AND tv.is_current = 1"
            " AND cv.id IN (SELECT value FROM json_each(?)) ORDER BY s.id", (json.dumps(versions),)):
        (kept if keep else again).append(sid)
    if not dry_run:
        con.executemany("INSERT INTO version_kept(config_version_id, for_hash, reason, kept_at) VALUES (?,?,?,?)"
                        " ON CONFLICT DO NOTHING", [(v, now, reason, time.time()) for v in versions])
        set_current(con, config, now)
        con.commit()
    return kept, again


def version_for(con, version_hash: str) -> int | None:
    """The config_version id a setup's hash (config_hash) stands for: the version stored with that hash, or None."""
    row = con.execute("SELECT id FROM config_version WHERE hash = ?", (version_hash,)).fetchone()
    return row[0] if row else None


def set_current(con, config_name: str, version_hash: str) -> bool:
    """Which version of a config is current: the one the yaml resolves to now (version_for the config_hash of its
    name and setup), and no other. A version that has not run yet has no row, so then none is current. Answers of the
    versions that are not current are out of date (fact_answer.outdated_config), except those kept for this setup
    (keep_answers), which it marks too (config_version.kept). Returns whether another version was current."""
    vid = version_for(con, version_hash)
    other = con.execute("SELECT 1 FROM config_version cv JOIN config c ON c.id = cv.config_id WHERE c.name = ?"
                        " AND cv.is_current = 1 AND cv.id IS NOT ?", (config_name, vid)).fetchone()
    con.execute("UPDATE config_version SET is_current = (id IS ?) WHERE config_id = (SELECT id FROM config"
                " WHERE name = ?)", (vid or -1, config_name))
    con.execute("UPDATE config_version SET kept = id IN (SELECT config_version_id FROM version_kept WHERE for_hash = ?)"
                " WHERE config_id = (SELECT id FROM config WHERE name = ?)", (version_hash, config_name))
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
