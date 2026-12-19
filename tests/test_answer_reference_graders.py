"""Graders get the answer key by name: exact and numeric get `expected`, the judges show `reference`, the others get
neither. What the judges show is what they showed when both were one `golden`."""
import json

import pytest

from evalkit import graders, migrations
from evalkit.graders import cc_judge, deterministic, judge

from test_ledger_fixture import synced

RUBRIC = {"type": "judge", "rubric": "1. Says why.\nPass bar: item 1 met."}


def test_exact_and_numeric_compare_with_expected():
    tv = {"spec": json.dumps({"answer_format": "answer_line"}), "expected": json.dumps(["12", "twelve"])}
    s = {"content": "So.\nANSWER: Twelve"}
    assert deterministic.exact(s, tv, {"type": "exact"}, **graders.task_inputs(tv, "exact"))[:2] == (1.0, True)
    score, passed, details = deterministic.exact({"content": "ANSWER: 13"}, tv, {"type": "exact"}, expected=["12"])
    assert (score, passed, details["expected"]) == (0.0, False, ["12"])
    tv = {**tv, "expected": "4.5"}
    assert deterministic.numeric({"content": "ANSWER: 4.4"}, tv, {"type": "numeric", "tol_abs": 0.2},
                                 **graders.task_inputs(tv, "numeric"))[:2] == (1.0, True)


def test_exact_compares_the_whole_normalised_value_as_a_number():
    tv = {"spec": json.dumps({"answer_format": "answer_line"})}
    g = {"type": "exact"}
    assert deterministic.exact({"content": "ANSWER: 42.0"}, tv, g, expected=42)[:2] == (1.0, True)
    assert deterministic.exact({"content": "ANSWER: 42 or 43"}, tv, g, expected=42)[:2] == (0.0, False)
    assert deterministic.exact({"content": "ANSWER: not 42, it is 17"}, tv, g, expected=42)[:2] == (0.0, False)
    hedged = "ANSWER: 1035** " + "✅ " * 20
    assert deterministic.exact({"content": hedged}, tv, g, expected=1035)[:2] == (0.0, False)


@pytest.mark.parametrize("spec_type", ["regex", "contains", "check", "python_tests", "harness_cases"])
def test_the_other_automatic_graders_get_no_answer_key(spec_type):
    assert graders.task_inputs({"expected": "4", "reference": None}, spec_type) == {}


# item_head as the code before the split rendered it for golden = "Paris\nand more", and for no golden
SHOWN_WITH = ("<task>\nQ?\n</task>\n<reference_answer>\nParis\nand more\n</reference_answer>\n<rubric>\n1. Says why.\n"
              "Pass bar: item 1 met.\n</rubric>")
SHOWN_WITHOUT = "<task>\nQ?\n</task>\n<rubric>\n1. Says why.\nPass bar: item 1 met.\n</rubric>"


def test_the_judges_show_what_they_showed_before():
    s = {"reasoning": "hmm", "content": "x"}
    tv = {"reference": json.dumps("Paris\nand more"), "system": None, "prompt": "Q?"}
    assert cc_judge.item_head(s, tv, RUBRIC) == SHOWN_WITH
    assert cc_judge.item_head(s, {**tv, "reference": None}, RUBRIC) == SHOWN_WITHOUT
    assert judge.build(s, tv, RUBRIC)["messages"][0]["content"].startswith(SHOWN_WITH)


def test_the_judge_never_shows_expected():
    s = {"reasoning": None, "content": "x"}
    tv = {"reference": None, "expected": json.dumps("Paris"), "system": None, "prompt": "Q?"}
    assert "reference_answer" not in cc_judge.item_head(s, tv, RUBRIC)


def test_grading_the_fixture_history_reads_expected(tmp_path):
    root, path = synced(tmp_path)
    con = migrations.migrated(path)
    con.execute("DELETE FROM grade WHERE sample_id IN (5, 7)")   # a temporary database: grade them afresh
    con.commit()
    graders.grade_sample(con, 5)   # math.add, ANSWER: 4
    graders.grade_sample(con, 7)   # math.add, ANSWER: 5
    got = {r[0]: (r[1], r[2], json.loads(r[3])["expected"]) for r in con.execute(
        "SELECT sample_id, score, passed, details FROM grade WHERE sample_id IN (5, 7) AND grader = 'exact'")}
    assert got == {5: (1.0, 1, 4), 7: (0.0, 0, 4)}
