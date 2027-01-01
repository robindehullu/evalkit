"""An agent works on a small Python project with tools; hidden tests grade the files it leaves.

Task folder: prompt.md (the request), project/ (the files it starts with, tests_visible.py among them), cases.py (the
hidden tests, harnesses/shared/python_cases.py) and reference/ (the files of a right solution, for evalkit's own tests).
The model is not told that there is a turn limit, on purpose: a real agent is not told either."""
import os
import re
import sys
import tempfile
import time
from pathlib import Path

from evalkit.graders.pyrules import LIMITS

from ..shared import agent_loop, python_cases
from ..shared.agent_loop import tool

SYSTEM = (
    "You are a software engineer working in a small Python project. Use the tools to inspect files, edit them and run"
    " the tests. The tests in tests_visible.py are only a partial check: more thorough hidden tests will be run"
    " afterwards, so handle the requirements completely. Project code may use only the project's own modules and "
    + LIMITS + ". Call finish when you are done.")
COMPACT_SYSTEM = SYSTEM + " " + agent_loop.COMPACT_NOTE + "re-read files when you need them."

TOOLS = [
    tool("list_files", "List the files in the project."),
    tool("read_file", "Read a project file.", ["path"], path="string"),
    tool("write_file", "Create or replace a project file with the given full content.", ["path", "content"],
         path="string", content="string"),
    tool("run_tests", "Run tests_visible.py and return its output."),
    tool("finish", "Call when the work is complete.", summary="string"),
]


class Project:
    """The scratch folder and the tools that work on it; st counts what they did."""

    def __init__(self, folder: str, st: dict):
        self.folder, self.st = folder, st

    def call(self, name: str, args: dict) -> str:
        if name == "list_files":
            return "\n".join(sorted(f for f in os.listdir(self.folder) if not f.startswith((".", "_"))))
        if name == "read_file":
            return self._read(args)
        if name == "write_file":
            return self._write(args)
        if name == "run_tests":
            return self._test()
        return self._error(f"unknown tool {name}")

    def _error(self, text: str) -> str:
        self.st["tool_errors"] += 1
        return f"error: {text}"

    def _path(self, args: dict) -> Path | None:
        path = args.get("path", "")   # a model may send any JSON
        if not isinstance(path, str) or not re.fullmatch(r"[A-Za-z0-9_]+\.(py|md|txt)", path):
            return None
        return Path(self.folder, path)

    def _read(self, args: dict) -> str:
        path = self._path(args)
        if path is None:
            return self._error("path must be a plain file name in the project directory")
        if not path.exists():
            return self._error("no such file")
        return path.read_text()[:20000]

    def _write(self, args: dict) -> str:
        path = self._path(args)
        if path is None:
            return self._error("path must be a plain file name in the project directory")
        if not isinstance(args.get("content"), str):
            return self._error("content is required")
        path.write_text(args["content"])
        self.st["writes"] += 1
        return f"wrote {len(args['content'])} characters to {path.name}"

    def _test(self) -> str:
        self.st["test_runs"] += 1
        # only what this run loads: the tests, what they import, and any file Python would take for one of its own modules
        loads = python_cases.loaded(self.folder, {"tests_visible"} | sys.stdlib_module_names)
        why = python_cases.refused(self.folder, files=loads)
        if why:
            return "refused: " + why
        out, err = python_cases.python("tests_visible.py", self.folder, timeout=40)
        return (out + err)[-3000:] or "no output"


def run(chat, folder: Path, prompt: str, settings: dict) -> dict:
    """The harness record: results per hidden test, the files as the model left them, and what the work took."""
    tests = python_cases.load(folder)
    st = {**agent_loop.start(), "writes": 0, "test_runs": 0}
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="project") as d:
        for f in (folder / "project").iterdir():
            Path(d, f.name).write_text(f.read_text())
        messages = [{"role": "system", "content": COMPACT_SYSTEM if settings["compact"] else SYSTEM},
                    {"role": "user", "content": prompt}]
        agent_loop.run(chat, messages, TOOLS, Project(d, st).call, settings, st)
        files = {f: Path(d, f).read_text() for f in os.listdir(d) if not f.startswith("_") and f.endswith((".py", ".md"))}
        results, refused = grade(d, tests)
    return {"results": results, "files": files, "refused": refused, "wall": round(time.time() - t0, 1), **st}


def grade(d, tests: dict) -> tuple[list, str]:
    """(results, why it was refused or "") of the project in `d`: only the code the hidden tests load counts."""
    python_cases.keep_graded(d, tests)
    return python_cases.grade(d, tests)
