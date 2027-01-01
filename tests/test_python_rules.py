"""One set of rules for the Python a model writes (evalkit/graders/pyrules.py): short in the prompt, the same for the short
and the hard tasks, and nothing is refused that the prompt does not mention."""
import re
import sys
from pathlib import Path

import pytest

from evalkit import harness, tasks
from evalkit.graders import pycode, pyrules

ROOT = Path(__file__).resolve().parent.parent
AGENT = harness.module(ROOT, "project_agent")
TASKS = {t["task_id"]: t for t in tasks.discover(ROOT)}
CODING = [k for k, t in TASKS.items() if t["spec"].get("answer_format") == "python_block"]

HARMLESS = {
    "a class": "class A:\n    def __init__(self): self.n = 1\n    def __eq__(self, o): return self.__class__ is o.__class__ and self.__dict__ == o.__dict__",
    "a call of a parent's method": "class A(dict):\n    def __getitem__(self, k): return super().__getitem__(k)",
    "a variable named open": "def f(s):\n    open = 0\n    for c in s: open += c == '('\n    return open",
    "a constant named open": "open, close = '()'\ndef f(c): return c == open",
    "a parameter named input": "def f(input): return input.strip()",
    "its own compile": "def compile(p): return list(p)\ndef match(p, s): return compile(p) == list(s)",
    "a method named compile": "class R:\n    def compile(self): return 1\nX = R().compile()",
    "a pattern": "import re\nP = re.compile('a')",
    "getattr with a name it works out": "class P:\n    def go(self, k): return getattr(self, 'on_' + k)()\n    def on_a(self): return 1",
    "a lock": "import threading\nL = threading.Lock()",
    "the recursion limit": "import sys\nsys.setrecursionlimit(10000)",
    "globals": "X = globals().get('Y')",
}
REFUSED = {
    "os": "import os", "subprocess": "from subprocess import run", "a socket": "import socket", "a file": "X = open('x').read()",
    "a file through io": "import io\nX = io.open('x')", "open from io": "from io import open", "pathlib": "import pathlib",
    "a package": "import numpy", "eval": "X = eval('1')", "exec": "exec('x = 1')", "compile": "X = compile('1', '', 'eval')",
    "eval under another name": "e = eval\nX = e('1')", "an import by name": "X = __import__('os')", "importlib": "import importlib",
    "open where only another function names a variable so": "def f():\n    open = 1\n    return open\ndef g(): return open('x')",
    "a way round through the classes": "X = ().__class__.__base__.__subclasses__()",
    "the same, spelled out for getattr": "X = getattr(len, '__globals__')",
    "code that does not parse": "def f(:",
}


@pytest.mark.parametrize("code", HARMLESS.values(), ids=HARMLESS)
def test_code_the_rules_do_not_mention_is_accepted(code):
    assert pyrules.check(code) is None


@pytest.mark.parametrize("module", ["argparse", "ast", "base64", "calendar", "codecs", "copyreg", "csv", "doctest", "graphlib", "hashlib",
                                    "inspect", "io", "queue", "secrets", "shlex", "statistics", "struct", "sys", "threading", "time",
                                    "traceback", "types", "unicodedata", "unittest", "urllib.parse", "warnings", "weakref"])
def test_a_harmless_module_is_accepted(module):
    assert pyrules.check(f"import {module}") is None and pyrules.check(f"from {module} import x") is None


@pytest.mark.parametrize("module", ["asyncio", "ctypes", "http", "importlib", "multiprocessing", "os", "pathlib", "shutil", "signal",
                                    "socket", "sqlite3", "subprocess", "tempfile", "urllib", "urllib.request"])
def test_a_module_for_files_the_network_or_the_system_is_refused(module):
    assert module in pyrules.check(f"import {module}")


@pytest.mark.parametrize("code", REFUSED.values(), ids=REFUSED)
def test_what_the_rules_forbid_is_refused(code):
    assert pyrules.check(code)


def test_every_allowed_module_exists():
    assert {m.split(".")[0] for m in pyrules.ALLOW} <= sys.stdlib_module_names


def test_a_task_can_allow_files_and_forbid_a_module():
    assert pyrules.check("import os\nX = open('x')", ["os"], ["open"]) is None
    assert pyrules.check("import csv", forbid=["csv"]) and pyrules.check("from csv import reader", forbid=["csv"])


# ---------- what the model is told ----------

@pytest.mark.parametrize("text", [pyrules.rules(), pyrules.rules(files=True)], ids=["no files", "files"])
def test_the_rules_are_one_short_sentence(text):
    """A long list of names costs thinking: with one, a model spent 9% of its reasoning on it."""
    assert len(text) < 200 and text.count(".") == 2   # the point in 3.12 and the one at the end
    assert "underscore" not in text and "getattr" not in text
    assert {"eval", "exec", "compile", "network"} <= set(re.findall(r"\w+", text))
    assert f"Python {sys.version_info.major}.{sys.version_info.minor} " in text, "the tests run on another Python"


@pytest.mark.parametrize("task_id", CODING)
def test_a_coding_prompt_ends_with_the_rules(task_id):
    g = TASKS[task_id]["spec"]["grader"]
    files = "open" in g.get("allow_names", ())
    assert pyrules.rules(files=files) in TASKS[task_id]["prompt"]
    assert ("files" in pyrules.rules(files=files)) != files


@pytest.mark.parametrize("task_id", CODING)
def test_a_module_the_question_forbids_is_refused(task_id):
    t = TASKS[task_id]
    named = set(re.findall(r"without using the (\w+) module|Do not use the (\w+) module", t["prompt"]))
    assert {a or b for a, b in named} == set(t["spec"]["grader"].get("forbid_imports", ()))


def test_the_csv_module_is_refused_where_the_question_forbids_it():
    t = TASKS["coding.csv_line_parser"]
    import json
    got = pycode.python_tests({"content": "```python\nimport csv\ndef parse_csv_line(s): return next(csv.reader([s]), [''])\n```"},
                              {"files": json.dumps(t["files"])}, t["spec"]["grader"])
    assert got[0] == 0 and "csv" in got[2]["error"]


HARD = [k for k, t in TASKS.items() if (t["spec"].get("harness") or {}).get("name") == "single_program"]


@pytest.mark.parametrize("task_id", HARD)
def test_a_hard_program_is_told_the_rules(task_id):
    assert TASKS[task_id]["prompt"].rstrip().endswith(f"{pyrules.rules()} {pyrules.ONE_BLOCK}")


@pytest.mark.parametrize("text", [AGENT.SYSTEM, AGENT.COMPACT_SYSTEM, pyrules.rules()], ids=["agent", "compact agent", "program"])
def test_the_hard_tasks_say_the_same(text):
    assert pyrules.LIMITS in text and "underscore" not in text and "getattr" not in text


@pytest.mark.parametrize("code", [*HARMLESS.values(), *REFUSED.values()], ids=[*HARMLESS, *REFUSED])
def test_the_hard_tasks_accept_the_same_code(tmp_path, code):
    (tmp_path / "solution.py").write_text(code)
    assert (AGENT.python_cases.refused(tmp_path) is None) == (pyrules.check(code) is None)


def test_the_hard_tasks_versions_hold_the_rules():
    """The harness refuses code while it runs, so its rules are part of what the task is."""
    for t in TASKS.values():
        if t["spec"].get("harness", {}).get("name") in ("project_agent", "single_program"):
            assert "harness:evalkit/graders/pyrules.py" in t["files"], t["task_id"]
