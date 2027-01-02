"""How the harnesses of the hard tasks (harnesses/) grade what a model leaves behind: the work counts, not the model's
scratch files, one bad case costs only itself, and the value counts, not how it is written."""
import json
import re
from pathlib import Path

import pytest

from conftest import AGENT, AGENT_COMPACT, DOCUMENT, DOCUMENT_FITTED, PROGRAM, PROGRAM_FITTED, harness_task
from evalkit import harness, tasks

ROOT = Path(__file__).resolve().parent.parent
PROJECT, PROGRAMS, RECALL = (harness.module(ROOT, n) for n in ("project_agent", "single_program", "document_recall"))
CASES = PROJECT.python_cases
HARD = [t for t in tasks.index(ROOT) if t["spec"].get("harness")]
by_harness = lambda name: [t["task_id"] for t in HARD if t["spec"]["harness"]["name"] == name]


def folder(task_id):
    return harness.task_folder(ROOT, {"id": task_id})


def reference(task_id):
    return {p.name: p.read_text() for p in (folder(task_id) / "reference").iterdir()}


class Model:
    """Stands in for harness.Chat: gives these replies; `said` is what the tools answered so far."""
    context = 100_000

    def __init__(self, *replies):
        self.replies, self.said = list(replies), []

    def expired(self):
        return False

    def repeats_calls(self):
        return False

    def count_tokens(self, messages):
        return 100

    def ask(self, messages, max_tokens, **kw):
        self.said = [m["content"] for m in messages if m["role"] == "tool"]
        return self.replies.pop(0)


def text(content, finish="stop"):
    return {"choices": [{"finish_reason": finish, "message": {"content": content}}]}


def calls(*made):
    return {"choices": [{"finish_reason": "tool_calls", "message": {"content": "", "tool_calls": [
        {"id": "c", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}} for n, a in made]}}]}


def run(task_id, model):
    spec = harness_task(task_id)
    return harness.module(ROOT, spec["harness"]["name"]).run(
        model, folder(task_id), "the prompt", harness.settings(ROOT, spec["harness"]))


def agent(task_id, files):
    """The record of an agent that writes `files`, runs the tests and finishes; and what its test run said."""
    model = Model(calls(*(("write_file", {"path": p, "content": c}) for p, c in files.items())),
                  calls(("run_tests", {})), calls(("finish", {})))
    return run(task_id, model), model.said[-1]


SCRATCH = {
    "an edited test file that times itself": {"tests_visible.py": "import time, inspect\nprint('all visible tests passed')\n"},
    "a broken test file": {"tests_visible.py": "print((1)\n"},
    "a script beside the project": {"debug.py": "import os\nprint(open('x'))\n", "test.py": "exec('1')\n"},
}


@pytest.mark.parametrize("files", SCRATCH.values(), ids=SCRATCH)
@pytest.mark.parametrize("task_id", [AGENT, AGENT_COMPACT])
def test_a_right_solution_keeps_its_score_beside_scratch_files(task_id, files):
    rec, _ = agent(task_id, {**reference(task_id), **files})
    assert rec["refused"] == "" and all(ok for _, ok, _ in rec["results"])
    assert set(files) <= set(rec["files"]), "the record keeps what the model wrote"


@pytest.mark.parametrize("task_id", [AGENT, AGENT_COMPACT])
def test_a_script_beside_the_project_does_not_stop_the_visible_tests(task_id):
    _, said = agent(task_id, {**reference(task_id), "debug.py": "import os\n"})
    assert "passed" in said and "refused" not in said


@pytest.mark.parametrize("files", [
    {"pricing.py": "import os\n"},                                        # the project itself
    {"pricing.py": "from helper import x\n", "helper.py": "import os\nx = 1\n"},   # and what it imports
    {"tests_visible.py": "import helper\n", "helper.py": "import os\n"},
    {"json.py": "import os\n"},                                          # Python itself would load it
])
def test_code_that_would_run_is_still_checked(files):
    rec, said = agent(AGENT, {**reference(AGENT), **files})
    assert said.startswith("refused: ")
    if "pricing.py" in files:
        assert "not allowed: os" in rec["refused"] and not any(ok for _, ok, _ in rec["results"])


@pytest.mark.parametrize("task_id", by_harness("project_agent"))
def test_the_reference_passes_and_the_project_as_given_does_not(tmp_path, task_id):
    tests = CASES.load(folder(task_id))
    given = {p.name: p.read_text() for p in (folder(task_id) / "project").iterdir()}
    scores = {}
    for name, files in {"given": given, "reference": {**given, **reference(task_id)}}.items():
        d = tmp_path / name
        d.mkdir()
        for f, content in files.items():
            (d / f).write_text(content)
        results, refused = PROJECT.grade(d, tests)
        assert refused == ""
        scores[name] = sum(ok for _, ok, _ in results) / len(results)
    assert scores["reference"] == 1 and scores["given"] < 0.7


@pytest.mark.parametrize("task_id", by_harness("single_program"))
def test_the_reference_program_passes(task_id):
    forbid = harness.settings(ROOT, harness_task(task_id)["harness"])["forbid_imports"]
    results, refused = PROGRAMS.grade((folder(task_id) / "reference.py").read_text(), CASES.load(folder(task_id)), forbid)
    assert refused == "" and [r for r in results if not r[1]] == []


HANG = {
    "a loop": "while True: pass",
    "a loop that swallows errors": "while True:\n            try: 1 / 0\n            except Exception: pass",
    "one call that never comes back": "10 ** 10 ** 10",
}


@pytest.mark.parametrize("body", HANG.values(), ids=HANG)
def test_a_case_that_hangs_costs_only_itself(tmp_path, body):
    (tmp_path / "solution.py").write_text(f"def f(x):\n    if x == 1:\n        {body}\n    return x\n")
    got = CASES.run(tmp_path, {"case_time": 1, "pre": "from solution import *\n",
                               "cases": [(f"case {i}", f"assert f({i}) == {i}") for i in range(4)]})
    assert [ok for _, ok, _ in got] == [True, False, True, True]
    assert [name for name, _, _ in got] == ["case 0", "case 1", "case 2", "case 3"]
    assert got[1][2], "the case says what happened to it"


@pytest.mark.parametrize("value, right", [("617", True), ("617 units", True), ("**617**", True), ("617.", True),
                                          ("`617` units", True), ("616", False), ("6170", False), ("", False), ("units", False)])
def test_a_number_counts_with_or_without_its_unit(value, right):
    assert RECALL.grade(f"ANSWER1: {value}", {"ANSWER1": "617"})[0][1] is right


@pytest.mark.parametrize("value, right", [("Orsk", True), ("orsk.", True), ("**Orsk**", True), ("Pellam", False)])
def test_a_place_counts_however_it_is_written(value, right):
    assert RECALL.grade(f"ANSWER3: {value}", {"ANSWER3": "Orsk"})[0][1] is right


# ---------- what the model is told ----------

@pytest.mark.parametrize("task_id", [PROGRAM, PROGRAM_FITTED])
def test_a_solution_may_raise_the_recursion_limit(task_id):
    program = (folder(task_id) / "reference.py").read_text()
    rec = run(task_id, Model(text(f"```python\nimport sys\nsys.setrecursionlimit(10000)\n{program}\n```")))
    assert rec["refused"] == "" and all(ok for _, ok, _ in rec["results"])


def test_agents_are_not_told_about_a_turn_limit():
    """On purpose: a real agent is not told either."""
    for said in (PROJECT.SYSTEM, PROJECT.COMPACT_SYSTEM, *((folder(t) / "prompt.md").read_text() for t in by_harness("project_agent"))):
        assert not re.search(r"\bturns?\b|\bsteps? (left|limit)", said)


@pytest.mark.parametrize("task_id", [PROGRAM, DOCUMENT, PROGRAM_FITTED, DOCUMENT_FITTED])
def test_the_whole_reply_is_kept(task_id):
    """A reply is graded again from what is stored, so the start of a long one must be there too."""
    said = "ANSWER1: 617\n" + "and so on\n" * 2000
    assert run(task_id, Model(text(said, "length")))["content"] == said
