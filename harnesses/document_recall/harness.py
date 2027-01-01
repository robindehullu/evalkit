"""One reply to questions about a long document, in ANSWERn lines that are compared with the right values.

Task folder: prompt.md (the document and the questions) and answers.yaml ({n: what ANSWERn must say})."""
import re
from pathlib import Path

import yaml

from ..shared import single_reply


def answer_key(folder: Path) -> dict:
    """{ANSWERn: the right value}: also what evalkit makes the answer grammar from (harness.answer_key)."""
    return {f"ANSWER{n}": value for n, value in yaml.safe_load((folder / "answers.yaml").read_text()).items()}


def run(chat, folder: Path, prompt: str, settings: dict) -> dict:
    text, st = single_reply.ask(chat, prompt, settings)
    return single_reply.record(st, grade(text, answer_key(folder)), text)


def plain(value: str) -> str:
    """A value without what may stand around it: units and other words of the question, markdown, punctuation."""
    value = re.sub(r"\b(the|depot|units?|region|town|of|item|clauses?)\b", " ", value.lower())
    return re.sub(r"[^a-z0-9-]", "", value)


def grade(text: str, key: dict) -> list:
    """[question n, right, what the last ANSWERn line says] for every answer of the key."""
    out = []
    for label, value in key.items():
        said = re.findall(rf"{label}:\s*(.+)", text)
        got = said[-1].strip() if said else None
        out.append([f"question {label.removeprefix('ANSWER')}", bool(got) and plain(got) == plain(value), str(got)[:60]])
    return out
