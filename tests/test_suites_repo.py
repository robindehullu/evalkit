"""The repo's suites: the reduced set, one budget for hard-coding single-shot tasks, no aka, one category list."""
from pathlib import Path

import yaml

from evalkit import catalog, lint, specs, suites

ROOT = Path(__file__).resolve().parent.parent

DROPPED = {
    "core-skills-text", "everything-text", "exact-answers", "quality-math",
    "long-context-recall-32k", "harness-check", "quality-easy", "pipeline-check",
}
KEEP = {
    "core-math", "core-reasoning", "core-coding", "core-instructions", "core-honesty", "core-vision",
    "core-skills", "quality-all", "speed-memory", "long-context-recall-64k",
    "hard-coding-32k", "hard-coding-oneshot-64k", "hard-coding-64k", "hard-coding", "everything",
}
ONESHOT = {
    "hard_coding.domino_tilings_huge_n",
    "hard_coding.regex_engine_without_re",
    "hard_coding.strict_json_parser_without_json",
}


def _suite_names():
    return {p.stem for p in (ROOT / "suites").glob("*.yaml")}


def test_list_suites_is_the_reduced_set():
    names = _suite_names()
    assert names == KEEP
    assert not (names & DROPPED)


def test_hard_coding_single_shot_tasks_are_asked_at_64k_only():
    defs = suites.load_all(ROOT)
    at_32k = set(defs["hard-coding-32k"]["tasks"])
    at_64k = set(defs["hard-coding-oneshot-64k"]["tasks"])
    assert not (at_32k & ONESHOT)
    assert ONESHOT <= at_64k
    assert all(not t.startswith("hard_coding.") for t in at_32k)


def test_queue_tests_have_their_own_suite():
    path = ROOT / "tests" / "suites" / "queue-check.yaml"
    spec = yaml.safe_load(path.read_text())
    assert spec["tasks"] and spec["reps"] == 1
    assert "pipeline-check" not in _suite_names()


def test_tasks_and_suites_carry_no_aka():
    for p in list((ROOT / "tasks").rglob("task.yaml")) + list((ROOT / "suites").glob("*.yaml")):
        spec = yaml.safe_load(p.read_text())
        assert "aka" not in spec, p


def test_aka_is_an_unknown_key():
    task = {"id": "math.a", "title": "A", "labels": ["math"], "prompt": "A?",
            "grader": {"type": "exact"}, "expected": 1, "aka": "old"}
    suite = {"description": "d", "tasks": ["math.a"], "aka": "old"}
    assert any("unknown key `aka`" in e for e in specs.check_task(task, "task math.a"))
    assert any("unknown key `aka`" in e for e in specs.check_suite(suite, "suite core-math"))


def test_lint_reads_the_category_list_from_catalog():
    assert lint.CATEGORIES is catalog.CATEGORIES
    assert catalog.CATEGORIES <= set(catalog.CATEGORY_TEXT)


def test_quality_all_does_not_repeat_core_math_questions_at_another_budget():
    suites = {p.stem: yaml.safe_load(p.read_text()) for p in (ROOT / "suites").glob("*.yaml")}
    core = set(suites["core-math"]["tasks"])
    quality = set(suites["quality-all"]["tasks"])
    assert not (core & quality), core & quality
