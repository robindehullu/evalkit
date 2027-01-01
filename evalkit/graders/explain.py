"""Why an answer got its grade: a stored grade's details, read into one form for people.

Each grader writes its own details, and older grades keep the form they were written in. `explain` is the one place
that knows those forms; the pages draw what it returns. It reads stored grades only: it grades nothing, and nothing
here is part of a grader's version.
"""
import re

from .cc_judge import rubric_items

RESULTS = ("met", "partial", "not_met")   # a row's `result`
MET = {True: "met", "partial": "partial", False: "not_met"}


def rubric_texts(rubric: str) -> dict[int, str]:
    """{number: text} of a rubric's numbered items; an item runs until the next one or the pass bar."""
    body = re.split(r"(?m)^\s*Pass bar:", rubric or "")[0]
    parts = re.split(r"(?m)^\s*(\d+)\.", body)[1:]
    return {int(n): " ".join(text.split()) for n, text in zip(parts[::2], parts[1::2])}


def _row(what, result, note="", in_pass_bar=None):
    return {"what": what, "result": result, "note": note or "", "in_pass_bar": in_pass_bar}


def _judge(d, gspec, record):
    texts, (_, bar) = rubric_texts(gspec.get("rubric")), rubric_items(gspec.get("rubric"))
    rows = []
    for c in d.get("criteria", []):
        if "item" in c:
            n = int(c["item"])
            rows.append(_row(f"{n}. {texts[n]}" if n in texts else f"Rubric item {n}", MET[c["met"]], c.get("note"),
                             n in bar))
        else:   # judgements from before the rubric's items were numbered name the criterion themselves
            rows.append(_row(c["criterion"], MET[c["met"]], c.get("note")))
    facts = [["changed when judged again", d["correction"]]] if d.get("correction") else []
    return {"rows": rows, "facts": facts, "summary": d.get("summary") or "", "minor": d.get("minor") or []}


def _tests(d, gspec, record):
    return {"rows": [_row(name, MET[bool(ok)], note) for name, ok, note in d.get("tests", [])],
            "facts": [["the tests could not start", d["import_error"]]] if "import_error" in d else []}


def _cases(d, gspec, record):
    """The record of the run (sample.extra) has every case with its message; the grade names at most 30 failed ones."""
    cases = record.get("results") or [[name, False, ""] for name in d.get("failed", [])]
    facts = [[name, d[key]] for key, name in (("stop", "stopped because"), ("turns", "turns"), ("refused", "refused"))
             if d.get(key) is not None]
    if "total" in d:
        facts.insert(0, ["cases passed", f"{d['passed']} of {d['total']}"])
    return {"rows": [_row(name, MET[bool(ok)], note) for name, ok, note in cases], "facts": facts}


def _exact(d, gspec, record):
    key = next((k for k in ("expected", "golden") if k in d), None)   # `golden` until schema 8
    facts = [["read from the answer", d["answer"]]] if "answer" in d else []
    if key:
        facts.append(["expected", d[key]])
    if d.get("format") == "boxed":
        facts.append(["read from", "\\boxed{…}, as the answer has no ANSWER line"])
    return {"facts": facts}


def _regex(d, gspec, record):
    return {"rows": [_row(f"matches {pattern}", MET[bool(hit)]) for pattern, hit in d.get("hits", {}).items()]}


def _check(d, gspec, record):
    if "result" not in d:
        return {}
    r = d["result"]
    if isinstance(r, bool):
        return {"rows": [_row("the task's own check", MET[r])]}
    return {"facts": [["result of the task's own check", r]]}


def _original(d, gspec, record):
    facts = [["graded in", d["source"]]] if d.get("source") else []
    if "total" in d:
        facts.insert(0, ["cases passed", f"{d['passed']} of {d['total']}"])
    return {"facts": facts}


READ = {"judge": _judge, "judge_cc": _judge, "python_tests": _tests, "harness_cases": _cases, "exact": _exact,
        "value": _exact, "regex": _regex, "check": _check, "original_grade": _original}


def explain(grader: str, details: dict | None, gspec: dict | None = None, record: dict | None = None) -> dict:
    """{rows: [{what, result (RESULTS), note, in_pass_bar}], facts: [[name, value]], summary, minor}.
    details: the grade's, with its correction applied (None: a correction that gave none); gspec: the task's spec of
    this grader; record: the answer's harness_record. in_pass_bar: None where the grader has no pass bar. A grader name
    without a reader is a KeyError."""
    read = READ[grader]
    d = details or {}
    out = {"rows": [], "facts": [], "summary": "", "minor": [], **(read(d, gspec or {}, record or {}) if d else {})}
    if "error" in d:
        out["facts"] = [["problem", d["error"]], *out["facts"]]
    return out
