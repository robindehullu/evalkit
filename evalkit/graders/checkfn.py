"""check grader: the task folder holds a Python file defining check(text) -> bool (or a float score 0..1).

  grader: {type: check, file: check.py, field: content}

The check file is task-author code (trusted), loaded from the stored task version, not from disk.
"""
import json

from .deterministic import answer_of


def check(sample, tv, gspec, golden):
    src = json.loads(tv["files"]).get(gspec.get("file", "check.py"))
    if src is None:
        return 0.0, False, {"error": f"check file {gspec.get('file', 'check.py')} missing in task version"}
    ns = {"__name__": "evalkit_check"}
    exec(compile(src, f"<{tv['task_id']}/check>", "exec"), ns)
    text = answer_of(sample, tv, gspec) if gspec.get("field") == "answer" else (sample["content"] or "")
    try:
        r = ns["check"](text or "")
    except Exception as e:
        return 0.0, False, {"error": f"{type(e).__name__}: {e}"}
    score = float(r)
    return score, score >= 1.0, {"result": r}
