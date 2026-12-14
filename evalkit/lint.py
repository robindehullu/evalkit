"""evalkit lint: check names against NAMING.md."""
import re
from pathlib import Path

import yaml

from . import configs, suites, tasks

CATEGORIES = {"math", "reasoning", "coding", "instructions", "honesty", "vision", "writing", "knowledge", "speed",
              "agent", "hard_coding", "long_context"}
TASK_ID = re.compile(r"^([a-z_]+)\.([a-z0-9]+(?:_[a-z0-9.]+)*)$")
NAME = re.compile(r"^[a-z0-9]+(?:[-.][a-z0-9]+)*$")
HISTORY = re.compile(r"(^|[-_.])(round\d*|r\d+|legacy|new|old|final|tmp|test\d+|h2h\d*)($|[-_.])")


def check(root: Path) -> list[str]:
    errs = []
    for t in tasks.discover(root):
        tid, where = t["task_id"], t["path"]
        m = TASK_ID.match(tid)
        if not m:
            errs.append(f"task {tid}: id must be <category>.<subject> in lowercase ({where})")
            continue
        cat, subj = m.groups()
        if cat not in CATEGORIES:
            errs.append(f"task {tid}: unknown category {cat} (add it to CATEGORIES in evalkit/lint.py)")
        if where != f"tasks/{cat}/{subj}":
            errs.append(f"task {tid}: folder should be tasks/{cat}/{subj}, is {where}")
        if HISTORY.search(subj):
            errs.append(f"task {tid}: subject names history, not content")
        if not t["title"] or HISTORY.search(t["title"].lower().replace(" ", "-")):
            errs.append(f"task {tid}: needs a descriptive title")
        if cat not in t["labels"]:
            errs.append(f"task {tid}: labels should include its category {cat}")
    defs = suites.load_all(root)
    for name, s in defs.items():
        if "collection" in s:
            bad = [m for m in s["collection"] if m not in defs]
            if bad:
                errs.append(f"collection {name}: unknown members {bad}")
            elif set(s) - {"collection", "description", "aka", "name"}:
                errs.append(f"collection {name}: only collection, description and aka are allowed "
                            f"(members keep their own reps and params)")
            else:
                try:
                    suites.members(name, defs)
                except ValueError as e:
                    errs.append(str(e))
        if not NAME.match(name) or HISTORY.search(name):
            errs.append(f"suite {name}: lowercase words joined by '-', naming the content")
        if not s.get("description"):
            errs.append(f"suite {name}: needs a description")
    preferred = {}
    for name, c in configs.load_all(root).items():
        if c["status"] == "archived" and not isinstance(c.get("archived"), str):
            errs.append(f"config {name}: archived, needs an `archived:` note (why, and which config replaced it)")
        if c["status"] == "preferred":
            if not isinstance(c.get("preferred"), str):
                errs.append(f"config {name}: `preferred:` is a note (why, and the evidence), not a flag")
            v = ((c.get("info") or {}).get("model"), (c.get("info") or {}).get("quant"))
            if v in preferred:
                errs.append(f"config {name}: {preferred[v]} is already the preferred config of {v[0]} {v[1]}")
            preferred[v] = name
        if not NAME.match(name) or HISTORY.search(name):
            errs.append(f"config {name}: lowercase words joined by '-', naming model, size, quant, variant")
        if not c.get("description"):
            errs.append(f"config {name}: needs a description")
    return errs
