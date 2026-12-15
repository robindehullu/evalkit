"""The repo's own tasks and suites follow the rules (reads files only, never the database)."""
from pathlib import Path

from evalkit import lint, suites, tasks

ROOT = Path(__file__).resolve().parent.parent


def test_lint_passes():
    assert lint.check(ROOT) == []


def test_every_question_exists_once():
    seen = {}
    for t in tasks.discover(ROOT):
        key = (t["prompt"].strip(), t["system"])
        assert key not in seen, f"{t['task_id']} asks the same as {seen[key]}"
        seen[key] = t["task_id"]


def test_every_suite_resolves():
    all_tasks, defs = tasks.discover(ROOT), suites.load_all(ROOT)
    for name in defs:
        suites.parts(name, defs, all_tasks)
