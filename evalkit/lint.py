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
    for name, s in suites.load_all(root).items():
        if not NAME.match(name) or HISTORY.search(name):
            errs.append(f"suite {name}: lowercase words joined by '-', naming the content")
        if not s.get("description"):
            errs.append(f"suite {name}: needs a description")
    for name, c in configs.load_all(root).items():
        if not NAME.match(name) or HISTORY.search(name):
            errs.append(f"config {name}: lowercase words joined by '-', naming model, size, quant, variant")
        if not c.get("description"):
            errs.append(f"config {name}: needs a description")
    return errs
