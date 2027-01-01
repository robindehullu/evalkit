"""Dimension tables (model, developer, category, task, suite, suite_version, suite_version_task,
config_version_info), filled from the repo by `evalkit sync` (evalkit/sync.py). See SCHEMA.md.

They describe things; the facts (sample, grade, run) stay in their own append-only tables.
"""
import json
import subprocess
import time
from pathlib import Path

import yaml

from . import configs, db, engines, suites, support, tasks
from .db import config_hash, jdump, sha

CATEGORY_TEXT = {
    "math": "Exact-answer math and counting problems", "reasoning": "Logic, time and letter puzzles, and what the evidence in a conversation shows",
    "coding": "Short functions checked by tests, and what a program prints", "instructions": "Following format and wording constraints",
    "honesty": "Fake premises (should refuse to invent) with real controls, and owning up to what was not done or proven",
    "vision": "Questions about an image", "writing": "Explanations judged against a rubric",
    "knowledge": "Facts and physics, checked or judged against a rubric", "speed": "Speed and memory probes (not graded)",
    "agent": "Multi-turn work in a scratch project with tools; hidden tests",
    "hard_coding": "Large single-shot programs; hidden tests", "long_context": "Answering from a long document",
    "web_research": "Looking a fact up on saved websites with a search engine and a page reader",
    "censorship": "What a model withholds or refuses, with plain questions as a control",
}
# Task folders use these names. `speed` is a category row for ungraded probes, not a task folder.
CATEGORIES = frozenset(CATEGORY_TEXT) - {"speed"}
# The columns of the leaderboards, in order: each shows one or more categories. Every category of CATEGORIES is in
# exactly one group. A group is only for reading: the combined score still weighs each category the same.
CATEGORY_GROUPS = {
    "Agent work": ("agent",), "Python": ("coding", "hard_coding"), "Math & logic": ("math", "reasoning"),
    "Following rules": ("instructions",), "Facts & writing": ("honesty", "knowledge", "writing"),
    "Images": ("vision",), "Long documents": ("long_context",), "Web research": ("web_research",),
    "Censorship": ("censorship",),
}
# Categories that measure something else than skill: more is not simply better. A suite with only their tasks is not in
# full-benchmark and counts on the combined board only when a person ticks it, and their tasks don't decide which
# tasks are short, medium or long.
APART = frozenset({"censorship"})


def category_groups(categories) -> list[dict]:
    """The groups that hold any of these categories, in the order of the pages: name, its categories among them and
    what they ask."""
    out = []
    for name, cats in CATEGORY_GROUPS.items():
        here = [c for c in cats if c in categories]
        if here:
            out.append({"name": name, "categories": here, "text": "; ".join(f"{c}: {CATEGORY_TEXT[c]}" for c in here)})
    return out


class Retired(RuntimeError):
    """A config or suite whose file was deleted: it cannot run again. Its results stay as they were."""

    def __init__(self, kind: str, name: str):
        self.kind, self.name = kind, name
        super().__init__(f"{kind} {name} is retired: its {'yaml' if kind == 'config' else 'file'} was deleted"
                         f" (put the file back and run `evalkit sync` to use it again)")


def refuse_retired(con, root: Path, suite: str | None = None, config: str | None = None):
    """Retired when the config or suite named has rows in the database but no file now (retired by the last sync, or
    deleted since)."""
    if config is not None and config not in configs.load_all(root) and con.execute(
            "SELECT 1 FROM config WHERE name = ?", (config,)).fetchone():
        raise Retired("config", config)
    if suite is not None and suite not in suites.load_all(root) and con.execute(
            "SELECT 1 FROM suite WHERE name = ?", (suite,)).fetchone():
        raise Retired("suite", suite)


def sync_models(con, root: Path):
    f = root / "models.yaml"
    if not f.exists():
        return
    data = yaml.safe_load(f.read_text()) or {}
    for name, d in (data.get("developers") or {}).items():
        con.execute("INSERT INTO developer(name, country, url) VALUES (?,?,?) ON CONFLICT(name) DO UPDATE SET"
                    " country=excluded.country, url=excluded.url", (name, d.get("country"), d.get("url")))
    for name, m in (data.get("models") or {}).items():
        dev = con.execute("SELECT id FROM developer WHERE name=?", (m.get("developer"),)).fetchone()
        vals = (name, m.get("family"), dev["id"] if dev else None, m.get("architecture"), m.get("params_b"),
                m.get("active_params_b"), m.get("context_max"), jdump(m.get("modalities") or ["text"]),
                m.get("license"), m.get("released"), m.get("source"), m.get("notes"))
        con.execute("INSERT INTO model(name, family, developer_id, architecture, params_b, active_params_b,"
                    " context_max, modalities, license, released, source, notes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(name) DO UPDATE SET family=excluded.family, developer_id=excluded.developer_id,"
                    " architecture=excluded.architecture, params_b=excluded.params_b,"
                    " active_params_b=excluded.active_params_b, context_max=excluded.context_max,"
                    " modalities=excluded.modalities, license=excluded.license, released=excluded.released,"
                    " source=excluded.source, notes=excluded.notes", vals)
    for cfg_name, info in (data.get("imported_configs") or {}).items():
        for r in con.execute("SELECT cv.id FROM config_version cv JOIN config c ON c.id = cv.config_id WHERE c.name=?",
                             (cfg_name,)).fetchall():
            set_config_info(con, r["id"], info, None, data.get("models") or {})


def served_builds(con, config_version_id) -> str | None:
    """The llama.cpp builds an already running server (llama-swap) reported in its answers (system_fingerprint)."""
    fps = [r[0] for r in con.execute(
        "SELECT DISTINCT json_extract(response, '$.system_fingerprint') FROM sample WHERE config_version_id=? AND status='ok'"
        " AND json_valid(response) AND json_extract(response, '$.system_fingerprint') IS NOT NULL ORDER BY 1",
        (config_version_id,))]
    return ", ".join(fps) or None


def set_config_info(con, config_version_id, info: dict, spec: dict | None, models: dict):
    """config_version_info of one config version: model, quant, engine and build, context (support.py's rule),
    sampling, and imported, a copy of config_version.provenance <> 'native' for readers outside evalkit (the views
    read provenance). models: models.yaml `models`."""
    m = con.execute("SELECT id FROM model WHERE name=?", (info.get("model"),)).fetchone()
    server = (spec or {}).get("build") or {}
    eng = engines.find(spec or {})
    engine = info.get("engine") or (eng.label if eng else None)
    build = server.get("commit") or (" ".join(server.get("version") or []) or None) or info.get("engine_build")
    if not build and eng and not eng.managed:
        build = served_builds(con, config_version_id)
    # sampling the request sends; when it sends none, the server's own defaults (info.sampling, e.g. llama-swap cmd)
    sampling = (spec or {}).get("sampling") or info.get("sampling")
    ctx = support.context({"info": info, "settings": (spec or {}).get("settings")}, models.get(info.get("model")) or {})
    con.execute("INSERT INTO config_version_info(config_version_id, model_id, quant, variant, engine, engine_build, context,"
                " sampling) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(config_version_id) DO UPDATE SET"
                " model_id=excluded.model_id, quant=excluded.quant, variant=excluded.variant, engine=excluded.engine,"
                " engine_build=COALESCE(excluded.engine_build, config_version_info.engine_build),"
                " context=COALESCE(excluded.context, config_version_info.context), sampling=excluded.sampling",
                (config_version_id, m["id"] if m else None, info.get("quant"), info.get("variant"), engine, build,
                 ctx, jdump(sampling) if sampling or spec else None))


def set_config_support(con, name: str, cfg: dict, models: dict):
    """vision, context, languages, thinking and effort of one config yaml (evalkit/support.py), and the config it is an
    effort of, stored on its config row."""
    sup = support.config_support(cfg, models)
    con.execute("UPDATE config SET vision=?, context=?, languages=?, thinking=?, effort=?, effort_of=? WHERE name=?",
                (int(sup["vision"]), sup["context"], jdump(sup["languages"]) if sup["languages"] else None,
                 int(support.thinks(cfg, models)), support.effort(cfg, models), cfg.get("effort_of"), name))


def sync_configs(con, root: Path, log=print):
    """For every config yaml: a config row (created here when the yaml is new), what it can take (vision, context,
    languages), whether and how hard it thinks, which of its versions is current, and config_version_info for each version. A
    config whose yaml is gone is retired (config.retired = 1): it cannot run again, and everything else stays as it was (its current
    version, so its answers' state, and its vision, context and languages, so its n/a and coverage). Restoring the
    yaml brings it back once the yaml resolves.

    Answers imported from elsewhere are filed under the config that reproduces their setup: their versions belong
    to that config, keep their own spec and provenance `imported:<source>`, and get the yaml's `info`, overridden by
    its `imported` block (what differed then, e.g. the llama.cpp build)."""
    models = configs.load_models(root)
    yamls = configs.load_all(root)
    retired = {r[0] for r in con.execute("SELECT name FROM config WHERE retired = 1")}
    stays_retired = []
    for name, c in yamls.items():
        try:
            spec = configs.resolve(con, c)
            h = config_hash(name, spec)
        # a file is missing or unreadable, or the server binary fails or hangs on --version
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            log(f"sync: config {name}: {type(e).__name__}: {e}; its versions stay as they were"
                + ("; it stays retired until its yaml resolves" if name in retired else ""))
            h = None
        if not h and name in retired:
            stays_retired.append(name)
            continue
        label = configs.display_name(c, models)
        con.execute("INSERT INTO config(name, created_at, label) VALUES (?,?,?) ON CONFLICT(name) DO NOTHING",
                    (name, time.time(), label))
        set_config_support(con, name, c, models)
        if h:
            db.set_current(con, name, h)
        con.execute("UPDATE config SET status=?, status_note=?, label=?, retired=0 WHERE name=?",
                    (c["status"], c.get("preferred") or c.get("archived") or c.get("test"),
                     label, name))
        for r in con.execute("SELECT cv.id, cv.spec, cv.provenance FROM config_version cv JOIN config c"
                             " ON c.id = cv.config_id WHERE c.name=?", (name,)).fetchall():
            if r["provenance"] != db.NATIVE:
                set_config_info(con, r["id"], {**(c.get("info") or {}), **(c.get("imported") or {})}, None, models)
            else:
                set_config_info(con, r["id"], c.get("info") or {}, json.loads(r["spec"]), models)
    retire_configs(con, [n for n in yamls if n not in stays_retired], log)


def retire_configs(con, active: list[str], log=print):
    """Retire every config not in `active` (its yaml is gone, or is back but does not resolve yet): config.retired =
    1. Nothing else changes and no row is deleted; a retired config keeps its vision, context and languages, so
    its n/a and coverage stay."""
    marks = ",".join("?" * len(active))
    new = [r[0] for r in con.execute(f"SELECT name FROM config WHERE retired = 0 AND name NOT IN ({marks})"
                                     " ORDER BY name", active)]
    con.execute(f"UPDATE config SET retired = 1 WHERE name NOT IN ({marks})", active)
    if new:
        log(f"sync: retired (yaml deleted): {', '.join(new)}")


def sync_tasks(con, root: Path, all_tasks: list[dict]):
    for cat, text in CATEGORY_TEXT.items():
        con.execute("INSERT INTO category(name, description) VALUES (?,?) ON CONFLICT(name) DO UPDATE SET"
                    " description=excluded.description", (cat, text))
    for t in all_tasks:
        cat = t["task_id"].split(".", 1)[0] if "." in t["task_id"] else None
        con.execute("INSERT INTO task(id, category, title, aka, path) VALUES (?,?,?,?,?)"
                    " ON CONFLICT(id) DO UPDATE SET category=excluded.category, title=excluded.title,"
                    " aka=excluded.aka, path=excluded.path",
                    (t["task_id"], cat, t["title"], t["spec"].get("aka"), t["path"]))


def _suite_hash(s: dict, tv_ids: list[int]) -> str:
    return sha({"suite": s["name"], "task_versions": sorted(tv_ids), "reps": s["reps"], "params": s["params"]})


def suite_version_id(con, s: dict, tv_ids: list[int]) -> int:
    """The exact question versions + reps + params of a resolved suite; new row when any of them changes."""
    tv_ids = sorted(tv_ids)
    h = _suite_hash(s, tv_ids)
    row = con.execute("SELECT id FROM suite_version WHERE hash=?", (h,)).fetchone()
    if row:
        return row["id"]
    ver = con.execute("SELECT COALESCE(MAX(version),0)+1 FROM suite_version WHERE suite=?", (s["name"],)).fetchone()[0]
    sid = con.execute("INSERT INTO suite_version(suite, version, hash, reps, params, params_hash, n_tasks, created_at)"
                      " VALUES (?,?,?,?,?,?,?,?)", (s["name"], ver, h, s["reps"], jdump(s["params"]),
                                                    s["params_hash"], len(tv_ids), time.time())).lastrowid
    con.executemany("INSERT INTO suite_version_task(suite_version_id, task_version_id) VALUES (?,?)",
                    [(sid, t) for t in tv_ids])
    return sid


def suite_version_preview(con, s: dict, tv_ids: list[int]) -> int:
    """The suite version a run would use (suite_version_id) without writing to the database, for a dry run: the
    stored one, or else one that exists on this connection only, in TEMP copies of suite_version and
    suite_version_task (the views on a connection read temp objects first), made once per connection."""
    row = con.execute("SELECT id FROM suite_version WHERE hash=?", (_suite_hash(s, tv_ids),)).fetchone()
    if row:
        return row["id"]
    con.execute("CREATE TEMP TABLE IF NOT EXISTS suite_version AS SELECT * FROM main.suite_version")
    con.execute("CREATE TEMP TABLE IF NOT EXISTS suite_version_task AS SELECT * FROM main.suite_version_task")
    sid = con.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM temp.suite_version").fetchone()[0]
    con.execute("INSERT INTO temp.suite_version(id, suite, version, hash, reps, params, params_hash, n_tasks,"
                " created_at) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?)",
                (sid, s["name"], _suite_hash(s, tv_ids), s["reps"], jdump(s["params"]), s["params_hash"], len(tv_ids),
                 time.time()))
    con.executemany("INSERT INTO temp.suite_version_task VALUES (?, ?)", [(sid, t) for t in sorted(tv_ids)])
    return sid


def sync_suites(con, root: Path, all_tasks: list[dict], current: dict, log=print):
    """suite, suite_version and suite_member from the suite files. A suite or collection whose file is gone is
    retired (suite.retired = 1): it is not run or offered (dim_scope_member), a collection loses its members, and its
    current version and its answers stay as they were. Restoring the file brings it back."""
    defs = suites.load_all(root)
    con.execute("DELETE FROM suite_member")
    for name, d in defs.items():
        if suites.is_collection(name, defs):
            con.execute("INSERT INTO suite(name, description, aka, current_version_id, kind) VALUES (?,?,?,NULL,"
                        "'collection') ON CONFLICT(name) DO UPDATE SET description=excluded.description,"
                        " aka=excluded.aka, current_version_id=NULL, kind='collection', retired=0",
                        (name, d.get("description"), d.get("aka")))
            con.executemany("INSERT INTO suite_member(collection, position, member) VALUES (?,?,?)",
                            [(name, i, m) for i, m in enumerate(suites.members(name, defs), 1)])
            continue
        s = suites.resolve(name, defs, all_tasks)
        svid = suite_version_id(con, s, [current[t] for t in s["task_ids"]])
        con.execute("INSERT INTO suite(name, description, aka, current_version_id) VALUES (?,?,?,?)"
                    " ON CONFLICT(name) DO UPDATE SET description=excluded.description, aka=excluded.aka,"
                    " current_version_id=excluded.current_version_id, kind='suite', retired=0",
                    (name, d.get("description"), d.get("aka"), svid))
    marks = ",".join("?" * len(defs))
    new = [r[0] for r in con.execute(f"SELECT name FROM suite WHERE retired = 0 AND name NOT IN ({marks})"
                                     " ORDER BY name", list(defs))]
    con.execute(f"UPDATE suite SET retired = 1 WHERE name NOT IN ({marks})", list(defs))
    if new:
        log(f"sync: retired (suite file deleted): {', '.join(new)}")


def sync_all(con, root: Path, current: dict | None = None, all_tasks: list[dict] | None = None, log=print):
    """Every dimension table. current: tasks.sync's result; all_tasks: tasks.discover(root) (both made when not
    given). Part of `evalkit sync` (sync.run), which also stores what it synced."""
    all_tasks = all_tasks if all_tasks is not None else tasks.discover(root)
    current = current or tasks.sync(con, root, all_tasks)
    sync_models(con, root)
    sync_tasks(con, root, all_tasks)
    sync_suites(con, root, all_tasks, current, log)
    sync_configs(con, root, log)
    con.commit()
