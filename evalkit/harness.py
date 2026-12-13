"""Tasks run by an external harness: the multi-turn agentic and large single-shot tasks of the November head-to-head
(harnesses/h2h/: h2h2.py = hard-coding-32k, h2h3.py = hard-coding-64k), run unchanged except for the patches noted
in harnesses/h2h/PATCHES.md.

task.yaml:
  harness: {module: h2h3, task: a_sql, files: [harnesses/h2h/*.py]}
  grader: {type: harness_cases}

The harness talks to the model itself (tool loop, workspace, hidden tests) and returns a record with per-case
results; the runner stores the record in sample.extra and the harness_cases grader scores it.
Suite params: seed (rep 1), seed_step (added per rep; the harness used 100), harness_overrides (module settings,
e.g. {MAX_TOKENS: 64000}).
"""
import importlib
import sys
from pathlib import Path

_MODS = {}


def _module(root: Path, name: str):
    d = str(root / "harnesses" / "h2h")
    if d not in sys.path:
        sys.path.insert(0, d)
    if name not in _MODS:
        _MODS[name] = importlib.import_module(name)
    return _MODS[name]


def run(root: Path, srv, spec: dict, tspec: dict, params: dict, rep: int) -> tuple[dict, dict]:
    h = tspec["harness"]
    mod = _module(root, h["module"])
    managed = srv.ep["type"] != "openai"
    model = srv.ep.get("model") or spec["name"]
    seed = params.get("seed", 0) + (rep - 1) * params.get("seed_step", 1)
    settings = dict(params.get("harness_overrides", {}))
    if h["module"] == "h2h2":
        settings["URL"] = srv.url
    else:
        settings["BASE"] = srv.base
        settings["TOKEN_PREFIX"] = "" if managed else f"/upstream/{model}"
        mod.R2.URL = srv.url
    old = {k: getattr(mod, k) for k in settings}
    try:
        for k, v in settings.items():
            setattr(mod, k, v)
        task = {t["id"]: t for t in mod.all_tasks()}[h["task"]]
        rec = mod.do_task(model, task, seed)
    finally:
        for k, v in old.items():
            setattr(mod, k, v)
    request = {"harness": h["module"], "task": h["task"], "model": model, "seed": seed,
               "settings": {k: v for k, v in settings.items() if k not in ("URL", "BASE")}}
    return request, rec
