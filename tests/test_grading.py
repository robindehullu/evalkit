"""Answers of an ungraded suite (speed) get no grades and wait for no judge."""
import json

from evalkit import graders

TV = {"spec": json.dumps({"grader": [{"type": "exact"}, {"type": "judge", "rubric": "r"}]})}


def test_answers_of_a_graded_suite_use_the_task_graders():
    assert [g["type"] for g in graders.specs_of(TV, {"params": json.dumps({"max_tokens": 10})})] == ["exact", "judge"]


def test_answers_of_an_ungraded_suite_have_no_graders():
    assert graders.specs_of(TV, {"params": json.dumps({"max_tokens": 10, "grade": False})}) == []
