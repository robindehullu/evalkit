"""One reply with a whole program in a code block; hidden tests grade it.

Task folder: prompt.md (the whole prompt), cases.py (the hidden tests, harnesses/shared/python_cases.py; they import the
program as `solution`) and reference.py (a right solution, for the expected values and evalkit's own tests)."""
import re
import tempfile
from pathlib import Path

from ..shared import python_cases, single_reply


def run(chat, folder: Path, prompt: str, settings: dict) -> dict:
    """The harness record: results per hidden test, and the program (the whole reply when it has no code block)."""
    tests = python_cases.load(folder)
    text, st = single_reply.ask(chat, prompt, settings)
    blocks = re.findall(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
    if not blocks:
        return single_reply.record(st, [[name, False, "no code block"] for name, _ in tests["cases"]], text)
    results, st["refused"] = grade(blocks[-1], tests, settings["forbid_imports"])
    return single_reply.record(st, results, blocks[-1])


def grade(program: str, tests: dict, forbid=()) -> tuple[list, str]:
    with tempfile.TemporaryDirectory(prefix="program") as d:
        Path(d, "solution.py").write_text(program)
        return python_cases.grade(d, tests, forbid)
