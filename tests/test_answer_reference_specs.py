"""task.yaml's answer key goes with the graders that read it (graders.TASK_KEYS): `expected` (or `expected_script`)
with exact and numeric, which need it, and `reference` with the judge. `golden` is gone."""
import pytest

from evalkit import graders, specs

JUDGE = {"type": "judge", "rubric": "1. Right.\nPass bar: item 1 met."}


def task(grader, **kw):
    return {"id": "math.a", "prompt": "A?", "grader": grader, **kw}


@pytest.mark.parametrize("spec", [
    task({"type": "exact"}, expected=4),
    task({"type": "exact"}, expected=["4", "four"]),
    task({"type": "numeric", "tol_abs": 0.5}, expected=4.2),
    task({"type": "exact"}, expected_script="expected.py"),
    task(JUDGE, reference="A good answer says four."),
    task(JUDGE),                                                     # a judge without a reference judges by the rubric
    task([{"type": "exact"}, JUDGE], expected=4, reference="Four, because 2 + 2."),
    task({"type": "regex", "pattern": "4"}),
])
def test_the_key_its_graders_read_passes(spec):
    assert specs.check_task(spec) == []


@pytest.mark.parametrize("spec, says", [
    (task({"type": "exact"}), "the exact grader needs `expected`"),
    (task({"type": "numeric"}), "the numeric grader needs `expected`"),
    (task({"type": "regex", "pattern": "4"}, expected=4), "`expected` is read only by the exact and numeric graders"),
    (task({"type": "python_tests"}, expected_script="e.py"), "`expected` is read only by"),
    (task({"type": "exact"}, expected=4, reference="Four."), "`reference` is read only by the judge grader"),
    (task(JUDGE, expected=4), "`expected` is read only by"),
    (task({"type": "exact"}, expected=4, expected_script="e.py"), "give only one of `expected`, `expected_script`"),
    (task(JUDGE, reference=42), "reference: must be text"),
])
def test_a_key_without_its_grader_or_a_grader_without_its_key_fails(spec, says):
    errs = specs.check_task(spec)
    assert any(says in e for e in errs), errs


@pytest.mark.parametrize("key", ["golden", "golden_script"])
def test_golden_is_gone(key):
    errs = specs.check_task(task({"type": "exact"}, expected=4, **{key: 4}))
    assert errs == ["task: `golden` is gone: write what exact or numeric compares against as `expected` (or"
                    " `expected_script`), and the prose the judge is shown as `reference`"]


def test_the_judge_has_no_reference_option_any_more():
    """The judge is shown the task's reference when it has one; the option that could hide it is gone."""
    assert any("unknown key `reference`" in e for e in specs.check_grader({**JUDGE, "reference": False}))


def test_every_grader_that_reads_a_key_is_a_grader_type():
    assert set(graders.TASK_KEYS) <= set(specs.GRADERS)
    assert {k for k, _ in graders.TASK_KEYS.values()} == {"expected", "reference"}
