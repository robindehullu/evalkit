"""`expected` and `reference` replaced task.yaml's `golden` without making a new version of any task: the version hash
reads them as the key they replaced (tasks.HASHED_AS)."""
from pathlib import Path

import yaml

from evalkit import tasks

ROOT = Path(__file__).resolve().parent.parent

# content_hash of these specs as the code before the split computed it, with the answer key written as `golden`
# (`golden_script` for the script).
BEFORE = {
    "exact": "c307eefd0335457c3af2687b3380be59d225c66202a1c84c140e0987152df79e",
    "script": "c01a6ae66f1e072f256780aafc5bc0019d9fa72c6035152654302f185d7b20ae",
    "judge": "e325cf7ef3ac64288ee130c9bc3ca22ab41ab56b2a3c01c6ba73dcb3ce2b5413",
}
EXACT = {"id": "math.q", "prompt": "How many?", "answer_format": "answer_line", "grader": {"type": "exact"}}
JUDGE = {"id": "writing.q", "prompt": "Explain.", "grader": {"type": "judge", "rubric": "1. Why."}}


def h(spec, **files):
    return tasks.content_hash({"task.yaml": yaml.safe_dump(spec), **files})


def test_the_new_keys_hash_as_golden_did():
    assert h({**EXACT, "expected": 12}) == BEFORE["exact"]
    assert h({**JUDGE, "reference": "A good answer says why."}) == BEFORE["judge"]


def test_the_answer_key_is_still_part_of_the_version():
    assert h({**EXACT, "expected": 13}) != h({**EXACT, "expected": 12})
    assert h({**JUDGE, "reference": "Another text."}) != BEFORE["judge"]


def test_the_language_of_a_task_is_not_part_of_the_version():
    assert h({**JUDGE, "reference": "A good answer says why.", "language": "nl"}) == BEFORE["judge"]


def test_a_task_with_both_keys_keeps_them_apart():
    both = {**EXACT, "grader": [{"type": "exact"}, {"type": "judge", "rubric": "1. Why."}], "expected": 12}
    assert h({**both, "reference": "Twelve, because."}) != h(both)
    assert h({**both, "reference": "Twelve, because."}) != h({**both, "reference": "Another text."})


def test_every_task_in_the_repo_hashes_as_its_golden_form_did():
    """Each task.yaml with `expected` or `reference` written back as `golden` hashes the same: the rewrite of tasks/
    made no new task version."""
    renamed = 0
    for t in tasks.discover(ROOT):
        spec = yaml.safe_load((t["folder"] / "task.yaml").read_text())
        keys = [k for k in ("expected", "reference") if k in spec]
        if not keys:
            continue
        assert len(keys) == 1, t["task_id"]
        old = {("golden" if k in keys else k): v for k, v in spec.items()}
        files = {**t["files"], "task.yaml": yaml.safe_dump(old, sort_keys=False)}
        assert tasks.content_hash(files) == t["hash"], t["task_id"]
        renamed += 1
    assert renamed >= 21   # those there were then; later tasks never had another form
