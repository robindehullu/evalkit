"""`evalkit sync`: bring the database in line with the repo. Runs on demand, never as a side effect of another command.

What it does, in order:
- checks every task, suite, config, study and parallel test file against its schema (evalkit/specs.py): a broken file stops it;
- registers new task versions and retires deleted tasks (tasks.sync);
- fills the dimension tables: models, tasks, suites and their versions, a config row per yaml with what it can take
  and which of its versions is current (catalog.sync_all);
- stores the views in the file (views.create_views), for readers outside evalkit.

It is cached by file hash: `fingerprint` hashes everything a sync reads (below), and the database keeps the
fingerprint of the last sync in meta.sync_inputs. When nothing changed, `evalkit sync` says so and does nothing.
`due` compares the two: `evalkit run` refuses to start while a sync is due (SyncDue), so a run never works from
yamls the database has not seen; `evalkit run --sync` (what the queue worker runs) syncs first and says so.

What the fingerprint covers, by part:
  tasks      every file under tasks/
  suites     suites/*.yaml
  configs    configs/*.yaml and configs/archive/*.yaml, in site_config.files_root (moving the folder changes nothing)
  models     models.yaml
  harnesses  every file under harnesses/ (part of the harness tasks' versions and answer keys)
  machine    the files a config's identity hashes (model files, hash_files) and its engine's program: path, size and
             modification time (a rebuilt server, a replaced model file). site.toml changes nothing a sync writes
  code       the evalkit modules whose rules decide what a sync writes (CODE)
A process writes with the modules it loaded. When evalkit's code on disk has changed since then (a merge while a
collection run goes from suite to suite), `run` leaves the sync to a new process: otherwise old rules would be written
and recorded as the new code's.

Studies (explore/) and parallel tests (parallel/) are checked by a sync but are not in the fingerprint: nothing in the database depends on them.
"""
import json
import subprocess
import sys
from pathlib import Path

import yaml

from . import configs, db, paths, site_config, specs

PARTS = ("tasks", "suites", "configs", "models", "harnesses", "machine", "code")
CODE = ("tasks.py", "catalog.py", "suites.py", "configs.py", "support.py", "structured.py", "harness.py", "db.py",
        "server_args.py", "engines/*.py", "graders/pyrules.py")
SKIP = {"__pycache__", ".pytest_cache"}
# `python -c` arguments: the database file, the root, "1" to force
NEW_PROCESS = ("import sys; from pathlib import Path; from evalkit import db, sync; "
               "sync.run(db.connect(Path(sys.argv[1])), Path(sys.argv[2]), force=sys.argv[3] == '1')")


class SyncDue(RuntimeError):
    """The repo changed since the last sync: the database does not know what a run would ask."""

    def __init__(self, parts):
        self.parts = parts
        super().__init__(f"a sync is due ({', '.join(parts)} changed since the last sync): run `evalkit sync` first,"
                         " or `evalkit run --sync` (the queue syncs before every run)")


def _tree(root: Path, pattern: str) -> str:
    out = []
    for p in sorted(root.glob(pattern)):
        if p.is_file() and not (set(p.relative_to(root).parts) & SKIP) and p.suffix != ".pyc":
            out.append((str(p.relative_to(root)), db.sha(p.read_bytes())))
    return db.sha(out)


def _stat(p) -> list:
    try:
        st = Path(p).stat()
    except OSError:
        return [str(p), None]   # missing: the sync leaves that config's versions as they are
    return [str(p), st.st_size, st.st_mtime_ns]


def _machine(root: Path) -> str:
    """Path, size and mtime of the files the configs' identities depend on outside the repo. A broken yaml is left
    out: it changes the `configs` part, and the sync then reports it."""
    out = []
    folder = site_config.files_root(root) / "configs"
    for f in sorted(folder.glob("*.yaml")) + sorted((folder / "archive").glob("*.yaml")):
        try:
            data = yaml.safe_load(f.read_text())
        except yaml.YAMLError:
            continue
        if specs.check_config(data, f.name):
            continue
        try:
            files = configs.identity_paths(configs.expand(data))
        except FileNotFoundError:   # a checkpoint folder or build that is not on this machine: as a missing file in _stat
            out.append([f.name, None])
            continue
        out.append([f.name, [_stat(p) for p in files]])
    return db.sha(out)


def _code(names) -> str:
    code = paths.PACKAGE   # the code that runs, which EVALKIT_ROOT does not move
    return db.sha([(str(f.relative_to(code)), db.sha(f.read_bytes())) for n in names for f in sorted(code.glob(n))])


# the code this process loaded: what decides a sync's writes, and the views it stores (cli imports this module when it
# starts)
WRITES = (*CODE, "views.py")
LOADED = _code(WRITES)


def fingerprint(root: Path) -> dict:
    """{part: hash} of everything a sync reads (see the module docstring)."""
    files = site_config.files_root(root)
    return {
        "tasks": _tree(root, "tasks/**/*"),
        "suites": _tree(root, "suites/*.yaml"),
        "configs": db.sha([_tree(files, "configs/*.yaml"), _tree(files, "configs/archive/*.yaml")]),
        "models": _tree(root, "models.yaml"),
        "harnesses": _tree(root, "harnesses/**/*"),
        "machine": _machine(root),
        "code": _code(CODE),
    }


def stored(con) -> dict:
    row = con.execute("SELECT value FROM main.meta WHERE key = 'sync_inputs'").fetchone()
    return json.loads(row[0]) if row else {}


def due(con, root: Path) -> list[str]:
    """The parts that changed since the last sync, in PARTS order; [] when the database is in line with the repo.
    Reads files only, writes nothing: safe on a read-only connection, and cheap (it hashes about 1 MB)."""
    last, now = stored(con), fingerprint(root)
    return [p for p in PARTS if last.get(p) != now[p]]


def require(con, root: Path):
    """SyncDue unless the database is in line with the repo."""
    parts = due(con, root)
    if parts:
        raise SyncDue(parts)


def _run_in_new_process(con, root: Path, force, log) -> list[str]:
    changed = due(con, root)
    log("sync: evalkit's code changed since this process started; syncing in a new one")
    db_file = con.execute("PRAGMA database_list").fetchone()[2]
    r = subprocess.run([sys.executable, "-c", NEW_PROCESS, db_file, str(root), "1" if force else "0"],
                       cwd=paths.PACKAGE.parent, stdout=subprocess.PIPE, text=True)
    for line in r.stdout.splitlines():
        log(line)
    r.check_returncode()
    return changed


def run(con, root: Path, force=False, log=print) -> list[str]:
    """Sync when due (always with force). Returns the parts that had changed ([] when nothing was due)."""
    if _code(WRITES) != LOADED:
        return _run_in_new_process(con, root, force, log)
    from . import catalog, explore, parallel, suites, tasks, views
    now = fingerprint(root)
    last = stored(con)
    changed = [p for p in PARTS if last.get(p) != now[p]]
    if not changed and not force:
        if not views.stored_current(con):
            views.create_views(con)
        log("sync: up to date")
        return []
    log(f"sync: {', '.join(changed) or 'nothing'} changed{' (forced)' if force else ''}")
    all_tasks = tasks.discover(root)        # checks every task.yaml (specs.check_task)
    suites.load_all(root)                   # every suite
    configs.load_all(root)                  # every config
    explore.load_all(root)                  # every study and the option catalogue
    parallel.load_all(root)                 # every parallel test
    current = tasks.sync(con, root, all_tasks)
    catalog.sync_all(con, root, current, all_tasks, log=log)
    views.create_views(con)
    con.execute("INSERT OR REPLACE INTO main.meta VALUES ('sync_inputs', ?)", (db.jdump(now),))
    con.commit()
    log(f"sync: {len(current)} tasks current; models, suites, categories and config info synced")
    return changed
