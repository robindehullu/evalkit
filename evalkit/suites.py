"""Suites: a task selection + generation params. Suites can include other suites.

suites/<name>.yaml
  name: quick
  description: ...
  include: [smoke]                     # all tasks of these suites
  select:                              # plus tasks matching ALL given filters
    labels_any: [reasoning, coding]
    labels_all: []
    difficulty: [easy, medium]
    ids: [r_div]
  exclude: {ids: [], labels_any: []}
  reps: 2
  params:                              # generation params (part of the sample key, keep stable within a family)
    max_tokens: 8192
    reasoning_effort: low              # passed as chat_template_kwargs.reasoning_effort
    seed: 42
    sampling: {}                       # overrides of the config's sampling (temperature, top_p, ...)

Only generation params are in the sample key. reps is not: a 3-rep suite reuses reps 1-2 of a 2-rep suite.
"""
from pathlib import Path

import yaml

from .db import sha

DEFAULT_PARAMS = {"max_tokens": 8192, "seed": 42, "reasoning_effort": None, "sampling": {}}


def load_all(root: Path) -> dict:
    out = {}
    for f in sorted((root / "suites").glob("*.yaml")):
        s = yaml.safe_load(f.read_text())
        s.setdefault("name", f.stem)
        out[s["name"]] = s
    return out


def _match(t: dict, flt: dict) -> bool:
    if not flt:
        return False
    labels = set(t["labels"])
    if flt.get("ids") and t["task_id"] not in flt["ids"]:
        return False
    if flt.get("labels_any") and not labels & set(flt["labels_any"]):
        return False
    if flt.get("labels_all") and not set(flt["labels_all"]) <= labels:
        return False
    if flt.get("difficulty") and t.get("difficulty") not in flt["difficulty"]:
        return False
    return True


def resolve(name: str, suites: dict, tasks: list[dict], _stack=()) -> dict:
    if name not in suites:
        raise KeyError(f"unknown suite {name}; known: {', '.join(suites)}")
    if name in _stack:
        raise ValueError(f"suite include cycle: {' -> '.join(_stack + (name,))}")
    s = suites[name]
    ids = set()
    for inc in s.get("include", []):
        ids |= set(resolve(inc, suites, tasks, _stack + (name,))["task_ids"])
    ids |= {t["task_id"] for t in tasks if _match(t, s.get("select"))}
    ex = s.get("exclude") or {}
    ids -= {t["task_id"] for t in tasks if ex and (_match(t, ex) or t["task_id"] in ex.get("ids", []))}
    params = {**DEFAULT_PARAMS, **(s.get("params") or {})}
    return {"name": name, "task_ids": sorted(ids), "reps": int(s.get("reps", 1)), "params": params,
            "params_hash": sha(params)[:16], "description": s.get("description")}
