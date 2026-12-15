"""Suites list their tasks by id; how they run (reps, params, grading) belongs to the suite."""
import pytest
import yaml

from evalkit import specs, suites
from evalkit.db import sha

TASKS = [{"task_id": t, "labels": []} for t in ("math.a", "math.b", "coding.c")]


def test_a_suite_runs_exactly_the_tasks_it_lists():
    s = suites.resolve("x", {"x": {"tasks": ["math.b", "coding.c"], "reps": 2, "params": {"max_tokens": 100}}}, TASKS)
    assert s["task_ids"] == ["coding.c", "math.b"]
    assert s["reps"] == 2
    assert s["params"]["max_tokens"] == 100


def test_an_unknown_task_id_is_an_error():
    with pytest.raises(ValueError, match="math.nope"):
        suites.resolve("x", {"x": {"tasks": ["math.a", "math.nope"]}}, TASKS)


def test_a_task_listed_twice_is_an_error():
    with pytest.raises(ValueError, match="math.a"):
        suites.resolve("x", {"x": {"tasks": ["math.a", "math.a"]}}, TASKS)


@pytest.mark.parametrize("old", [{"select": {"labels_any": ["math"]}}, {"include": ["y"]}, {"exclude": {"ids": []}}])
def test_label_selection_and_include_are_refused(tmp_path, old):
    """load_all checks every suite file against its schema (specs.SUITE): suites.py does not repeat it."""
    (tmp_path / "suites").mkdir()
    (tmp_path / "suites" / "x.yaml").write_text(yaml.safe_dump({"description": "x", "tasks": ["math.a"], **old}))
    with pytest.raises(specs.SpecError, match="tasks:"):
        suites.load_all(tmp_path)
    assert "x" in suites.load_all(tmp_path, check=False)   # lint reads them unchecked and lists the problems


def test_graded_suite_params_are_unchanged_so_earlier_answers_keep_counting():
    s = suites.resolve("x", {"x": {"tasks": ["math.a"], "params": {"max_tokens": 100}}}, TASKS)
    assert "grade" not in s["params"]
    assert s["params_hash"] == sha({**suites.DEFAULT_PARAMS, "max_tokens": 100})[:16]


def test_an_ungraded_suite_keeps_its_answers_apart_from_graded_ones():
    graded = suites.resolve("x", {"x": {"tasks": ["math.a"]}}, TASKS)
    ungraded = suites.resolve("x", {"x": {"tasks": ["math.a"], "grade": False}}, TASKS)
    assert ungraded["params"]["grade"] is False
    assert ungraded["params_hash"] != graded["params_hash"]


def test_collections_flatten_in_order():
    defs = {"a": {"tasks": ["math.a"]}, "b": {"tasks": ["math.b"]}, "ab": {"collection": ["a", "b"]},
            "all": {"collection": ["ab", "a"]}}
    assert suites.members("all", defs) == ["a", "b"]
