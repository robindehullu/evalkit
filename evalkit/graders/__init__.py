"""Grader registry. A task's `grader:` is one spec or a list of specs: {type: exact|numeric|regex|contains|
python_tests|judge|human, ...options}. Each grader returns (score 0..1 | None, passed bool | None, details dict).

grader_version = hash of the grader module's source + the grader spec (+ judge settings), so a fixed grader or an
edited rubric produces a new version and `evalkit grade` fills in new grade rows; old ones are kept.
"""
import inspect
import json
import time

from .. import db
from . import deterministic, pycode, checkfn, cases

REGISTRY = {
    "exact": deterministic.exact, "numeric": deterministic.numeric, "regex": deterministic.regex,
    "contains": deterministic.contains, "python_tests": pycode.python_tests, "check": checkfn.check,
    "harness_cases": cases.harness_cases,
}
# What each grader is, and when its grade counts as passed. The views (evalkit/views.py) read these: they are the only
# definition of a grader's kind (dim_grader) and of `passed` (fact_answer, fact_grade).
KIND = {**{name: "automatic" for name in REGISTRY}, "judge": "judge", "human": "human",
        "original_grade": "imported",   # the grade an imported answer came with
        "none": None}                   # not graded (speed probes)
PASS_RULE = {**{name: "full_score" for name in REGISTRY},   # every test, pattern, case or check met
             "judge": "verdict",           # its pass bar (the rubric's items), not the score
             "original_grade": "verdict",  # as the import recorded it
             "human": "half_score"}
PASS_SQL = {"full_score": "{score} >= 1", "half_score": "{score} >= 0.5", "verdict": "{passed}"}
_SRC = {name: db.sha(inspect.getsource(inspect.getmodule(fn)))[:12] for name, fn in REGISTRY.items()}


def specs_of(tv, s) -> list[dict]:
    """The graders of answer s (a sample row) to task version tv: none when its suite does not grade (speed)."""
    if json.loads(s["params"] or "{}").get("grade", True) is False:
        return []
    g = json.loads(tv["spec"])["grader"]
    return g if isinstance(g, list) else [g]


def version_of(gspec: dict, judge_opts=None) -> str:
    t = gspec["type"]
    if t == "judge":
        from . import judge
        return judge.version(gspec, judge_opts or {})
    if t in ("human", "none", "original_grade"):
        return t
    return f"{_SRC[t]}-{db.sha(gspec)[:8]}"


def _insert(con, sid, gtype, ver, score, passed, details, **extra):
    con.execute(
        "INSERT OR IGNORE INTO grade(sample_id, grader, grader_version, score, passed, details, judge_model, judge_raw,"
        " input_tokens, output_tokens, cost_usd, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (sid, gtype, ver, score, None if passed is None else int(passed), db.jdump(details),
         extra.get("judge_model"), extra.get("judge_raw"), extra.get("input_tokens"), extra.get("output_tokens"),
         extra.get("cost_usd"), time.time()))
    con.commit()


def _load(con, sid):
    s = con.execute("SELECT * FROM sample WHERE id=?", (sid,)).fetchone()
    tv = con.execute("SELECT * FROM task_version WHERE id=?", (s["task_version_id"],)).fetchone()
    return s, tv


def grade_sample(con, sid, include_judge=False, force=False, only=None) -> str | None:
    """Run the task's deterministic graders on one sample (judge graders go through grade_many). Only a valid
    answer is graded (views.valid_answers)."""
    from .. import views
    if not views.valid_answers(con, [sid]):
        return None
    s, tv = _load(con, sid)
    out = []
    golden = json.loads(tv["golden"]) if tv["golden"] else None
    for gspec in specs_of(tv, s):
        t = gspec["type"]
        if t in ("judge", "human", "none", "original_grade") or (only and t != only):
            continue
        ver = version_of(gspec)
        if force:
            ver += f"+r{int(time.time())}"
        elif con.execute("SELECT 1 FROM grade WHERE sample_id=? AND grader=? AND grader_version=?",
                         (sid, t, ver)).fetchone():
            continue
        score, passed, details = REGISTRY[t](s, tv, gspec, golden)
        _insert(con, sid, t, ver, score, passed, details)
        out.append(f"{t}:{'?' if score is None else round(score, 2)}")
    return " ".join(out) or None


def pending(con, sample_ids, grader_type, judge_opts=None):
    """Valid answers among sample_ids (views.valid_answers) that lack a grade of grader_type at its current version."""
    from .. import views
    todo = []
    for sid in views.valid_answers(con, sample_ids):
        s, tv = _load(con, sid)
        for gspec in specs_of(tv, s):
            if gspec["type"] != grader_type:
                continue
            ver = version_of(gspec, judge_opts)
            if not con.execute("SELECT 1 FROM grade WHERE sample_id=? AND grader=? AND grader_version=?",
                               (sid, grader_type, ver)).fetchone():
                todo.append((sid, gspec, ver))
    return todo


def grade_many(con, sample_ids, judge=False, batch=False, judge_opts=None, force=False, only=None):
    n = 0
    for sid in sample_ids:
        if grade_sample(con, sid, force=force, only=only):
            n += 1
    print(f"deterministic grades written: {n} samples")
    if judge and only in (None, "judge"):
        from . import judge as J
        todo = pending(con, sample_ids, "judge", judge_opts)
        if force:  # a fresh judgement even if this version was already judged
            todo = [(sid, g, f"{v}+r{int(time.time())}") for sid, g, v in pending_all(con, sample_ids, judge_opts)]
        if not todo:
            print("judge: nothing to grade")
            return
        J.run(con, todo, judge_opts or {}, batch=batch, insert=_insert, load=_load)


def pending_all(con, sample_ids, judge_opts=None):
    """Every judge grader of the valid answers among sample_ids (views.valid_answers), judged before or not."""
    from .. import views
    out = []
    for sid in views.valid_answers(con, sample_ids):
        s, tv = _load(con, sid)
        out += [(sid, g, version_of(g, judge_opts)) for g in specs_of(tv, s) if g["type"] == "judge"]
    return out


def store_human(con, sid, score, note=None):
    _insert(con, sid, "human", "human", score, score >= 0.5, {"note": note})
