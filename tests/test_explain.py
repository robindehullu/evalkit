"""graders/explain.py: every form of grade details in the database, read into one."""
import pytest

from evalkit import graders
from evalkit.graders.explain import READ, explain, rubric_texts

RUBRIC = "Intro.\n1. Names the moon\n   and the sun.\n2. No errors.\nPass bar: item 2 met.\n"


def results(e):
    return [(r["what"], r["result"], r["note"]) for r in e["rows"]]


def test_every_grader_name_can_be_explained():
    assert set(READ) == set(graders.KIND)
    with pytest.raises(KeyError):
        explain("nope", {"x": 1})


def test_rubric_items_run_over_lines_and_stop_at_the_pass_bar():
    assert rubric_texts(RUBRIC) == {1: "Names the moon and the sun.", 2: "No errors."}
    assert rubric_texts(None) == {}


def test_a_judgement_shows_the_rubric_beside_its_notes():
    e = explain("judge_cc", {"criteria": [{"item": 1, "met": "partial", "note": "no sun"},
                                          {"item": 2, "met": True, "note": ""}, {"item": 9, "met": False}],
                             "minor": ["a typo"], "summary": "Fine."}, {"rubric": RUBRIC})
    assert results(e) == [("1. Names the moon and the sun.", "partial", "no sun"), ("2. No errors.", "met", ""),
                          ("Rubric item 9", "not_met", "")]
    assert [r["in_pass_bar"] for r in e["rows"]] == [False, True, False]
    assert e["minor"] == ["a typo"] and e["summary"] == "Fine."


def test_an_older_judgement_names_its_criteria():
    e = explain("judge", {"criteria": [{"criterion": "Says so", "met": False, "note": "n"}], "correction": "again"},
                {"rubric": RUBRIC})
    assert results(e) == [("Says so", "not_met", "n")] and e["rows"][0]["in_pass_bar"] is None
    assert e["facts"] == [["changed when judged again", "again"]]


def test_python_tests():
    e = explain("python_tests", {"tests": [["test_a", True, None], ["test_b", False, "ValueError: x"]]})
    assert results(e) == [("test_a", "met", ""), ("test_b", "not_met", "ValueError: x")]
    assert explain("python_tests", {"error": "no python code block"})["facts"] == [["problem", "no python code block"]]
    assert explain("python_tests", {"import_error": "E"})["facts"] == [["the tests could not start", "E"]]


def test_harness_cases_take_their_messages_from_the_record():
    d = {"failed": ["b"], "passed": 1, "total": 2, "stop": "turn limit", "turns": 80, "refused": None}
    e = explain("harness_cases", d, record={"results": [["a", True, ""], ["b", False, "wrong"]]})
    assert results(e) == [("a", "met", ""), ("b", "not_met", "wrong")]
    assert e["facts"] == [["cases passed", "1 of 2"], ["stopped because", "turn limit"], ["turns", 80]]
    assert results(explain("harness_cases", d)) == [("b", "not_met", "")]   # without a record: the names it kept


@pytest.mark.parametrize("key", ["expected", "golden"])
def test_exact_shows_both_sides(key):
    assert explain("exact", {"answer": "5", key: 4, "format": "answer_line"})["facts"] == [
        ["read from the answer", "5"], ["expected", 4]]


def test_an_expected_value_of_none_or_zero_is_still_shown():
    assert ["expected", 0] in explain("exact", {"answer": "5", "expected": 0})["facts"]


def test_regex_check_and_imported_grades():
    assert results(explain("regex", {"hits": {"a|b": True}})) == [("matches a|b", "met", "")]
    assert explain("check", {"result": False})["rows"][0]["result"] == "not_met"
    assert explain("check", {"result": 0.5})["facts"] == [["result of the task's own check", 0.5]]
    assert explain("original_grade", {"passed": 0, "total": 33, "source": "r3"})["facts"] == [
        ["cases passed", "0 of 33"], ["graded in", "r3"]]


def test_a_correction_without_details_explains_nothing():
    assert explain("exact", None) == {"rows": [], "facts": [], "summary": "", "minor": []}
