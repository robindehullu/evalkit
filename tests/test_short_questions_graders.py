"""The short-questions graders on known answers: each coding task's reference solution passes its tests and an empty stub
fails them; each instruction check accepts a known-good reply and rejects a bad one. Reads the task folders only."""
import json
from pathlib import Path

import pytest

from evalkit import suites, tasks
from evalkit.db import jdump
from evalkit.graders import checkfn, pycode

ROOT = Path(__file__).resolve().parent.parent

GOOD = {
    "instructions.five_capitals_alphabetical": "Athens\nBerlin\nLisbon\nParis\nVienna",
    "instructions.json_exact_keys": '{"name":"a","age":3,"tags":["x","y","z"]}',
    "instructions.ocean_three_sentences_no_z": "The sea is wide. It moves all day. It rises with the tide.",
    "instructions.acrostic_poem_wave": "Waves\nAre\nVery\nEndless",
    "instructions.coffee_in_twelve_words": " ".join("w" for _ in range(12)),
    "instructions.dns_lowercase_no_commas": "dns maps names to addresses.",
}


def short_questions():
    all_tasks = tasks.discover(ROOT)
    ids = {tid for s in suites.parts("short-questions", suites.load_all(ROOT), all_tasks) for tid in s["task_ids"]}
    return {t["task_id"]: {"task_id": t["task_id"], "spec": jdump(t["spec"]), "files": jdump(t["files"])}
            for t in all_tasks if t["task_id"] in ids}


CORE = short_questions()
CODING = sorted(t for t, tv in CORE.items() if json.loads(tv["spec"])["grader"]["type"] == "python_tests")


def passed(result):
    return bool(result[1])


@pytest.mark.parametrize("task_id", CODING)
def test_the_reference_solution_passes_and_an_empty_stub_fails(task_id):
    tv = CORE[task_id]
    g, files = json.loads(tv["spec"])["grader"], json.loads(tv["files"])
    reference = pycode.python_tests({"content": "```python\n" + files["reference.py"] + "```"}, tv, g)
    stub = pycode.python_tests({"content": "```python\ndef _x(): pass\n```"}, tv, g)
    assert passed(reference), "the reference solution fails its own tests"
    assert not passed(stub), "an empty stub passes the tests"


def test_there_are_coding_tasks_to_check():
    assert CODING


@pytest.mark.parametrize("task_id", sorted(GOOD))
def test_an_instruction_check_accepts_a_good_reply_and_rejects_a_bad_one(task_id):
    tv = CORE[task_id]
    g = json.loads(tv["spec"])["grader"]
    assert passed(checkfn.check({"content": GOOD[task_id]}, tv, g))
    assert not passed(checkfn.check({"content": "Nope, NO"}, tv, g))


def test_a_bug_in_a_tasks_check_py_crashes():
    tv = {"task_id": "instructions.broken", "spec": jdump({"grader": {"type": "check"}}),
          "files": jdump({"check.py": "def check(text):\n    raise RuntimeError('bug in the check')\n"})}
    with pytest.raises(RuntimeError, match="bug in the check"):
        checkfn.check({"content": "anything"}, tv, {"type": "check"})
