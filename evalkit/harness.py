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
Structured output (evalkit/structured.py): the long-document recall tasks get the answer-line grammar added to the
harness's tool-free requests, for every config that enforces it; the harness files themselves stay unchanged.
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
    old = {k: getattr(mod, k) for k in [*settings, "post"]}
    extra = {}
    try:
        for k, v in settings.items():
            setattr(mod, k, v)
        task = {t["id"]: t for t in mod.all_tasks()}[h["task"]]
        extra = _structured(mod, spec, task)
        if extra:   # the harness builds its own requests: add the grammar where it posts (tool-free requests only)
            mod.post = _with_fields(old["post"], extra)
        rec = mod.do_task(model, task, seed)
    finally:
        for k, v in old.items():
            setattr(mod, k, v)
    request = {"harness": h["module"], "task": h["task"], "model": model, "seed": seed,
               "settings": {k: v for k, v in settings.items() if k not in ("URL", "BASE")}}
    if extra:
        request["request_extra"] = extra
    return request, rec


def _recall_source(mod):
    """The module holding a harness's long-document recall task: h2h2 itself, or h2h3's tasks3_misc."""
    src = mod if hasattr(mod, "LONG_KEY") else getattr(mod, "MI", None)
    return src if src is not None and hasattr(src, "LONG_KEY") else None


def answer_key(root: Path, tspec: dict) -> dict:
    """{ANSWERn: expected value} of a harness task ({} for tasks without answer lines)."""
    h = tspec["harness"]
    mod = _module(root, h["module"])
    task = {t["id"]: t for t in mod.all_tasks()}[h["task"]]
    src = _recall_source(mod)
    if task.get("cat") != "long" or src is None:
        return {}
    return {f"ANSWER{k}": v for k, v in src.LONG_KEY.items()}


def _structured(mod, spec: dict, task: dict) -> dict:
    """Answer-line grammar for the long-document recall tasks (the only harness tasks with ANSWERn lines)."""
    src = _recall_source(mod)
    if task.get("cat") != "long" or src is None:
        return {}
    from . import structured
    key = {f"ANSWER{k}": v for k, v in src.LONG_KEY.items()}
    return structured.fields(spec, structured.shape(src.long_doc(), key))


def _with_fields(post, extra: dict):
    def wrapped(*args, **kw):
        args = [({**a, **extra} if isinstance(a, dict) and "messages" in a and not a.get("tools") else a) for a in args]
        return post(*args, **kw)
    return wrapped
