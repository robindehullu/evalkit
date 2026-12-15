"""Suites: the tasks they run, listed by id, and how they run them. Collections combine suites.

suites/<name>.yaml
  description: ...
  tasks:                               # task ids; every one must exist
  - math.chinese_remainder
  - coding.iso8601_duration_parser
  reps: 2
  grade: false                         # optional: answers are not graded (speed probes)
  params:                              # generation params (part of the answer key, keep stable within a family)
    max_tokens: 8192
    reasoning_effort: low              # passed as chat_template_kwargs.reasoning_effort
    seed: 42
    sampling: {}                       # overrides of the config's sampling (temperature, top_p, ...)

A task is one question and exists once; any number of suites can list it, each with its own settings. Only
generation params (and `grade: false`) are in the answer key. reps is not: a 3-rep suite reuses reps 1-2 of a 2-rep
suite with the same params.

Collections combine suites without changing them:

suites/<name>.yaml
  description: ...
  collection: [core-skills-text, quality-all, hard-coding]   # suites or other collections

Each member runs with its own reps and params, so its answers are shared with every other suite or collection
that contains it.
"""
from pathlib import Path

import yaml

from .db import sha

DEFAULT_PARAMS = {"max_tokens": 8192, "seed": 42, "reasoning_effort": None, "sampling": {}}
SUITE_KEYS = {"name", "description", "aka", "tasks", "reps", "params", "grade"}
COLLECTION_KEYS = {"name", "description", "aka", "collection"}


def load_all(root: Path) -> dict:
    out = {}
    for f in sorted((root / "suites").glob("*.yaml")):
        s = yaml.safe_load(f.read_text())
        s.setdefault("name", f.stem)
        out[s["name"]] = s
    return out


def is_collection(name: str, suites: dict) -> bool:
    if name not in suites:
        raise KeyError(f"unknown suite {name}; known: {', '.join(suites)}")
    return "collection" in suites[name]


def members(name: str, suites: dict, _stack=()) -> list[str]:
    """The plain suites a suite or collection consists of, flattened, in order, without duplicates."""
    if name in _stack:
        raise ValueError(f"collection cycle: {' -> '.join(_stack + (name,))}")
    if not is_collection(name, suites):
        return [name]
    out = []
    for m in suites[name]["collection"]:
        out += [x for x in members(m, suites, _stack + (name,)) if x not in out]
    return out


def parts(name: str, suites: dict, tasks: list[dict]) -> list[dict]:
    """Resolved plain suites of a suite (itself) or a collection (its members)."""
    return [resolve(m, suites, tasks) for m in members(name, suites)]


def resolve(name: str, suites: dict, tasks: list[dict]) -> dict:
    if is_collection(name, suites):
        raise ValueError(f"{name} is a collection; use suites.parts() (members: {', '.join(members(name, suites))})")
    s = suites[name]
    extra = set(s) - SUITE_KEYS
    if extra:
        raise ValueError(f"suite {name}: unknown keys {sorted(extra)}; a suite lists its task ids under tasks:"
                         " (select, include and exclude are gone)")
    listed = list(s.get("tasks") or [])
    twice = sorted({t for t in listed if listed.count(t) > 1})
    if twice:
        raise ValueError(f"suite {name}: listed more than once: {', '.join(twice)}")
    known = {t["task_id"] for t in tasks}
    unknown = [t for t in listed if t not in known]
    if unknown:
        raise ValueError(f"suite {name}: unknown task ids {', '.join(unknown)}")
    params = {**DEFAULT_PARAMS, **(s.get("params") or {})}
    if s.get("grade", True) is False:   # only when off, so the params (and answers) of graded suites stay as they were
        params["grade"] = False
    return {"name": name, "task_ids": sorted(listed), "reps": int(s.get("reps", 1)), "params": params,
            "params_hash": sha(params)[:16], "description": s.get("description")}
