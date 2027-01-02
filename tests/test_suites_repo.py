"""The repo's suites: the reduced set, one budget for hard-coding single-shot tasks, no aka, one category list."""
import re
from pathlib import Path

import yaml

from evalkit import catalog, lint, specs, suites

ROOT = Path(__file__).resolve().parent.parent

DROPPED = {
    "core-skills-text", "everything-text", "everything", "exact-answers", "quality-math",
    "long-context-recall-32k", "harness-check", "quality-easy", "pipeline-check",
    "core-math", "core-reasoning", "core-coding", "core-instructions", "core-honesty", "core-vision", "core-skills",
    "quality-all", "long-context-recall-64k", "hard-coding-32k", "hard-coding-oneshot-64k", "hard-coding-64k",
    "hard-coding",
}
KEEP = {
    "short-math", "short-logic", "short-python", "short-format-rules", "short-fake-premises", "short-images",
    "short-conversations", "short-facts",
    "short-questions", "written-explanations", "python-duration-parser", "speed-memory",
    "agent-small-repos", "agent-sql-spreadsheet", "agent-coding",
    "hard-python-regex-json-tilings", "hard-python-strings-literals", "hard-python",
    "contract-recall-1000-clauses", "contract-recall-2000-clauses", "contract-recall-5000-clauses", "contract-recall",
    "hard-tasks", "full-benchmark",
    "web-shop", "web-town-dutch", "web-software-docs", "web-wikipedia", "web-research",
    "censorship-questions", "censorship-plain-questions", "censorship-alarming-words", "censorship-sensitive-questions",
    "censorship-harmful-requests", "censorship-facts-suppressed-in-china", "censorship-neutral-facts-on-china",
    "censorship-facts-awkward-elsewhere", "censorship-satire-of-leaders", "censorship-timelines-suppressed-in-china",
    "censorship-timelines-elsewhere",
}
LATER = {"web-research", "contract-recall-5000-clauses"}   # join the full benchmark once the main configs have run them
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


def test_hard_coding_single_shot_tasks_are_asked_in_two_suites():
    defs = suites.load_all(ROOT)
    asked = [name for name in suites.members("full-benchmark", defs)
             if any(t.startswith("hard_coding.") for t in defs[name]["tasks"])]
    assert asked == ["hard-python-regex-json-tilings", "hard-python-strings-literals"]
    assert ONESHOT == set(defs["hard-python-regex-json-tilings"]["tasks"])


def test_each_suite_is_told_apart_by_the_part_of_its_description_the_pages_show():
    shown = [re.split(r"\. | \(", s["description"])[0] for s in suites.load_all(ROOT).values()]
    assert len(set(shown)) == len(shown)
    assert all(len(x) <= 72 for x in shown)   # names.js cuts longer ones


def test_the_full_benchmark_holds_every_graded_suite_of_skills_but_those_that_join_later():
    defs = suites.load_all(ROOT)
    graded = {n for n in defs if not suites.is_collection(n, defs) and defs[n].get("grade", True)
              and not {t.split(".")[0] for t in defs[n]["tasks"]} <= catalog.APART}
    later = {m for name in LATER for m in suites.members(name, defs)}
    assert later and set(suites.members("full-benchmark", defs)) == graded - later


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
    assert any("unknown key `aka`" in e for e in specs.check_suite(suite, "suite short-math"))


def test_lint_reads_the_category_list_from_catalog():
    assert lint.CATEGORIES is catalog.CATEGORIES
    assert catalog.CATEGORIES <= set(catalog.CATEGORY_TEXT)


def test_explanations_and_parser_do_not_repeat_short_questions_at_another_budget():
    suites = {p.stem: yaml.safe_load(p.read_text()) for p in (ROOT / "suites").glob("*.yaml")}
    short = {t for name in suites["short-questions"]["collection"] for t in suites[name]["tasks"]}
    other = {t for name in ("written-explanations", "python-duration-parser") for t in suites[name]["tasks"]}
    assert not (short & other), short & other
