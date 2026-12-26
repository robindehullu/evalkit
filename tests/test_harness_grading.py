"""How the hard-task harnesses (harnesses/h2h) grade what a model leaves behind: the work counts, not the model's scratch
files, one bad case costs only itself, and the value counts, not how it is written."""
import re
import sys
from pathlib import Path

import pytest

from evalkit import harness, tasks

ROOT = Path(__file__).resolve().parent.parent
H2 = harness._module(ROOT, "h2h2")
H3 = harness._module(ROOT, "h2h3")
MODULES = {"h2h2": H2, "h2h3": H3}
AGENTS = [(m, t["id"]) for m, mod in MODULES.items() for t in mod.all_tasks() if t["cat"] == "agent"]


def task(module, task_id):
    return next(t for t in MODULES[module].all_tasks() if t["id"] == task_id)


def call(name, **args):
    import json
    return {"id": "c", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def agent(monkeypatch, module, t, files):
    """The record of an agent that writes `files`, runs the tests and finishes; and what its test run said."""
    mod, seen = MODULES[module], []
    replies = [[call("write_file", path=p, content=c) for p, c in files.items()], [call("run_tests")], [call("finish")]]

    def chat(msgs):
        seen[:] = [m["content"] for m in msgs if m["role"] == "tool"]
        return {"choices": [{"finish_reason": "tool_calls", "message": {"content": "", "tool_calls": replies.pop(0)}}]}

    if module == "h2h2":
        monkeypatch.setattr(mod, "post", lambda body, timeout=0: chat(body["messages"]))
    else:
        monkeypatch.setattr(mod, "count_tokens", lambda model, msgs: 100)
        monkeypatch.setattr(mod, "chat", lambda model, msgs, *a, **kw: chat(msgs))
    return mod.agent_run("m", t, 1), seen[-1]


SCRATCH = {
    "an edited test file that times itself": {"tests_visible.py": "import time, inspect\nprint('all visible tests passed')\n"},
    "a broken test file": {"tests_visible.py": "print((1)\n"},
    "a script beside the project": {"debug.py": "import os\nprint(open('x'))\n", "test.py": "exec('1')\n"},
}


@pytest.mark.parametrize("files", SCRATCH.values(), ids=SCRATCH)
@pytest.mark.parametrize("module, task_id", [("h2h2", "a_inventory"), ("h2h3", "a_sheet")])
def test_a_right_solution_keeps_its_score_beside_scratch_files(monkeypatch, module, task_id, files):
    t = task(module, task_id)
    rec, _ = agent(monkeypatch, module, t, {**t["fix"], **files})
    assert rec["refused"] == "" and all(ok for _, ok, _ in rec["results"])
    assert set(files) <= set(rec["files"]), "the record keeps what the model wrote"


@pytest.mark.parametrize("module, task_id", [("h2h2", "a_inventory"), ("h2h3", "a_sheet")])
def test_a_script_beside_the_project_does_not_stop_the_visible_tests(monkeypatch, module, task_id):
    t = task(module, task_id)
    _, said = agent(monkeypatch, module, t, {**t["fix"], "debug.py": "import os\n"})
    assert "passed" in said and "refused" not in said


@pytest.mark.parametrize("files", [
    {"pricing.py": "import os\n"},                                        # the project itself
    {"pricing.py": "from helper import x\n", "helper.py": "import os\nx = 1\n"},   # and what it imports
    {"tests_visible.py": "import helper\n", "helper.py": "import os\n"},
    {"json.py": "import os\n"},                                          # Python itself would load it
])
def test_code_that_would_run_is_still_checked(monkeypatch, files):
    t = task("h2h2", "a_inventory")
    rec, said = agent(monkeypatch, "h2h2", t, {**t["fix"], **files})
    assert said.startswith("refused: ")
    if "pricing.py" in files:
        assert "import os is not allowed" in rec["refused"] and not any(ok for _, ok, _ in rec["results"])


HANG = {
    "a loop": "while True: pass",
    "a loop that swallows errors": "while True:\n            try: 1 / 0\n            except Exception: pass",
    "one call that never comes back": "10 ** 10 ** 10",
}


@pytest.mark.parametrize("module", MODULES)
@pytest.mark.parametrize("body", HANG.values(), ids=HANG)
def test_a_case_that_hangs_costs_only_itself(tmp_path, module, body):
    (tmp_path / "solution.py").write_text(f"def f(x):\n    if x == 1:\n        {body}\n    return x\n")
    t = {"id": "t", "case_time": 1, "pre": "from solution import *\n",
         "cases": [(f"case {i}", f"assert f({i}) == {i}") for i in range(4)]}
    got = MODULES[module].hidden(str(tmp_path), t)
    assert [ok for _, ok, _ in got] == [True, False, True, True]
    assert [name for name, _, _ in got] == ["case 0", "case 1", "case 2", "case 3"]
    assert got[1][2], "the case says what happened to it"


@pytest.mark.parametrize("value, right", [("617", True), ("617 units", True), ("**617**", True), ("617.", True),
                                          ("`617` units", True), ("616", False), ("6170", False), ("", False), ("units", False)])
@pytest.mark.parametrize("module", ["h2h2", "tasks3_misc"])
def test_a_number_counts_with_or_without_its_unit(module, value, right):
    src = {"h2h2": H2, "tasks3_misc": H3.MI}[module]
    n = next(k for k, v in src.LONG_KEY.items() if v.isdigit())
    got = src.grade_long(f"ANSWER{n}: {value.replace('617', src.LONG_KEY[n]).replace('616', '1')}")
    assert next(ok for name, ok, _ in got if name == f"question {n}") is right


@pytest.mark.parametrize("value, right", [("Orsk", True), ("orsk.", True), ("**Orsk**", True), ("Pellam", False)])
def test_a_place_counts_however_it_is_written(value, right):
    assert H2.grade_long(f"ANSWER3: {value}")[2][1] is right


# ---------- what the model is told ----------

HARD = [t for t in tasks.discover(ROOT) if t["spec"].get("harness")]


@pytest.mark.parametrize("t", HARD, ids=lambda t: t["task_id"])
def test_the_prompt_file_is_the_prompt_the_harness_sends(t):
    h = t["spec"]["harness"]
    sent = task(h["module"], h["task"])
    text = sent.get("prompt") or (H2 if h["module"] == "h2h2" else H3.MI).long_doc()
    assert t["prompt"].strip() == text.strip()


@pytest.mark.parametrize("text", [H2.AGENT_SYS, H3.AGENT_SYS, H2.CODE_SUF], ids=["h2h2 agent", "h2h3 agent", "single"])
def test_the_model_is_told_what_is_refused(text):
    words = set(re.findall(r"\w+", text))
    assert H2.BANNED_NAMES <= words and H2.BANNED_ATTRS <= words
    assert H2.ALLOWED - {"__future__"} <= words


@pytest.mark.parametrize("module", MODULES)
def test_a_solution_may_raise_the_recursion_limit(monkeypatch, module):
    """Both harnesses give the same rules, so both take the same code."""
    mod = MODULES[module]
    t = next(t for t in mod.all_tasks() if t["cat"] == "single" and "ref" in t and not t.get("ban"))
    text = f"```python\nimport sys\nsys.setrecursionlimit(10000)\n{t['ref']}\n```"
    monkeypatch.setattr(mod, "post", lambda *a, **kw: {"choices": [{"finish_reason": "stop", "message": {"content": text}}]})
    rec = mod.do_task("m", t, 1)
    assert rec["refused"] == "" and all(ok for _, ok, _ in rec["results"])


def test_agents_are_not_told_about_a_turn_limit():
    """On purpose: a real agent is not told either."""
    for text in (H2.AGENT_SYS, H3.AGENT_SYS, *(t["prompt"] for m in MODULES.values() for t in m.all_tasks() if t["cat"] == "agent")):
        assert not re.search(r"\bturns?\b|\bsteps? (left|limit)", text)


@pytest.mark.parametrize("module, cat", [("h2h2", "single"), ("h2h2", "long"), ("h2h3", "single"), ("h2h3", "long")])
def test_the_whole_reply_is_kept(monkeypatch, module, cat):
    """A reply is graded again from what is stored, so the start of a long one must be there too."""
    mod, text = MODULES[module], "ANSWER1: 617\n" + "and so on\n" * 2000
    reply = {"choices": [{"finish_reason": "length", "message": {"content": text}}]}
    monkeypatch.setattr(mod, "post", lambda *a, **kw: reply)
    t = next(t for t in mod.all_tasks() if t["cat"] == cat)
    assert mod.do_task("m", t, 1)["content"] == text
