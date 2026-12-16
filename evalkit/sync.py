"""`evalkit sync`: bring the database in line with the repo. Runs on demand, never as a side effect of another command.

What it does, in order:
- checks every task, suite, config and study file against its schema (evalkit/specs.py): a broken file stops it;
- registers new task versions and retires deleted tasks (tasks.sync);
- fills the dimension tables: models, tasks, labels, suites and their versions, what each config can take and which
  of its versions is current (catalog.sync_all);
- marks the answer-format state of the answers (structured.mark);
- stores the views in the file (views.create_views), for readers outside evalkit.

It is cached by file hash: `fingerprint` hashes everything a sync reads (below), and the database keeps the
fingerprint of the last sync in meta.sync_inputs. When nothing changed, `evalkit sync` says so and does nothing.
`due` compares the two: `evalkit run` refuses to start while a sync is due (SyncDue), so a run never works from
yamls the database has not seen; `evalkit run --sync` (what the queue worker runs) syncs first and says so.

What the fingerprint covers, by part:
  tasks      every file under tasks/
  suites     suites/*.yaml
  configs    configs/*.yaml and configs/archive/*.yaml
  models     models.yaml
  harnesses  every file under harnesses/ (part of the harness tasks' versions and answer keys)
  machine    the files a config's identity hashes (model files, --mmproj, hash_files) and its server binary: path,
             size and modification time (a rebuilt llama-server, a replaced model file); and site.toml's [server] host
             and default_port, which are in every config version's argv (the rest of site.toml, and its comments,
             change nothing a sync writes)
  code       the evalkit modules whose rules decide what a sync writes (CODE)
Studies (explore/) are checked by a sync but are not in the fingerprint: nothing in the database depends on them.
"""
import json
from pathlib import Path

import yaml

from . import configs, db, paths, site_config

PARTS = ("tasks", "suites", "configs", "models", "harnesses", "machine", "code")
CODE = ("tasks.py", "catalog.py", "suites.py", "configs.py", "support.py", "structured.py", "harness.py", "db.py")
SKIP = {"__pycache__", ".pytest_cache"}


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
    """Path, size and mtime of the files the configs' identities depend on outside the repo, and the parsed server
    host and default port of site.toml.
    Read from the yamls as they are, unchecked: a broken yaml changes the `configs` part, and the sync then reports
    it."""
    out = []
    for f in sorted((root / "configs").glob("*.yaml")) + sorted((root / "configs" / "archive").glob("*.yaml")):
        try:
            data = yaml.safe_load(f.read_text())
        except yaml.YAMLError:
            continue
        ep = data.get("endpoint") if isinstance(data, dict) else None
        if isinstance(ep, dict) and ep.get("type") in ("llama-server", "command"):
            ep = configs.expand(ep)
            files = configs.identity_files(ep) + ([ep["binary"]] if ep.get("binary") else [])
            out.append([f.name, [_stat(p) for p in files]])
    site = site_config.get()
    out.append([site_config.FILE, site.server_host, site.server_port])
    return db.sha(out)


def fingerprint(root: Path) -> dict:
    """{part: hash} of everything a sync reads (see the module docstring)."""
    code = paths.PACKAGE   # the code that runs, which EVALKIT_ROOT does not move
    return {
        "tasks": _tree(root, "tasks/**/*"),
        "suites": _tree(root, "suites/*.yaml"),
        "configs": db.sha([_tree(root, "configs/*.yaml"), _tree(root, "configs/archive/*.yaml")]),
        "models": _tree(root, "models.yaml"),
        "harnesses": _tree(root, "harnesses/**/*"),
        "machine": _machine(root),
        "code": db.sha([(n, db.sha((code / n).read_bytes())) for n in CODE]),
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


def run(con, root: Path, force=False, log=print) -> list[str]:
    """Sync when due (always with force). Returns the parts that had changed ([] when nothing was due)."""
    from . import catalog, explore, structured, suites, tasks, views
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
    current = tasks.sync(con, root, all_tasks)
    catalog.sync_all(con, root, current, all_tasks, log=log)
    structured.mark(con, root, quiet=True)
    views.create_views(con)
    con.execute("INSERT OR REPLACE INTO main.meta VALUES ('sync_inputs', ?)", (db.jdump(now),))
    con.commit()
    log(f"sync: {len(current)} tasks current; models, suites, categories, config info and answer formats synced")
    return changed
