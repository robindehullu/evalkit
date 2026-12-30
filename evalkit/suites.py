"""Suites: the tasks they run, listed by id, and how they run them. Collections combine suites.

suites/<name>.yaml
  description: ...
  tasks:                               # task ids; every one must exist
  - math.chinese_remainder
  - coding.iso8601_duration_parser
  reps: 2
  grade: false                         # optional: answers are not graded (speed probes)
  params:                              # generation params (part of the answer key, keep stable within a family)
    reasoning_effort: low              # passed as chat_template_kwargs.reasoning_effort
    seed: 42
    sampling: {}                       # overrides of the config's sampling (temperature, top_p, ...)
    max_tokens: 512                    # only when a short reply is part of the question (speed probes): without it a
                                       # reply may fill the config's context

A task is one question and exists once; any number of suites can list it, each with its own settings. Only
generation params (and `grade: false`) are in the answer key. reps is not: a 3-rep suite reuses reps 1-2 of a 2-rep
suite with the same params.

Collections combine suites without changing them:

suites/<name>.yaml
  description: ...
  collection: [short-questions, written-explanations, hard-tasks]   # suites or other collections

Each member runs with its own reps and params, so its answers are shared with every other suite or collection
that contains it.

The schema of both files is SUITE and COLLECTION in evalkit/specs.py; load_all checks every file against it.
"""
from pathlib import Path

import yaml

from . import specs
from .db import sha

DEFAULT_PARAMS = {"seed": 42, "reasoning_effort": None, "sampling": {}}


def params_key(params: dict) -> str:
    """The params' part of the answer key (sample.params_hash)."""
    return sha(params)[:16]


def load_all(root: Path, check=True) -> dict:
    """Every suite and collection by name. check: every file against its schema (specs.check_suite); SpecError lists
    the problems of all files."""
    out, errs = {}, []
    for f in sorted((root / "suites").glob("*.yaml")):
        s = yaml.safe_load(f.read_text())
        if check:
            errs += specs.check_suite(s, str(f.relative_to(root)))
        if isinstance(s, dict):
            s.setdefault("name", f.stem)
            out[s["name"]] = (s, f.relative_to(root))
    if check:   # a collection that lists a suite whose file is gone (or was never written)
        errs += [f"{where}: collection member {m!r} has no suite file (suites/{m}.yaml)"
                 for s, where in out.values() if isinstance(s.get("collection"), list)
                 for m in s["collection"] if m not in out]
    specs.raise_if(errs)
    out = {name: s for name, (s, _) in out.items()}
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
            "params_hash": params_key(params), "description": s.get("description")}
