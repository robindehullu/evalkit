"""Grader registry. A task's `grader:` is one spec or a list of specs: {type: exact|regex|python_tests|check|
harness_cases|judge, ...options}. Each grader returns (score 0..1 | None, passed bool | None, details dict). A
grader that reads the task's answer key is given it by name (TASK_KEYS): `expected` for exact, `reference` for
the judge.

A grade's version is `<grader>@<hash8>`: the hash of the grader's own code (version.code: its function, the helpers
and constants it reaches) and of its spec, so a fixed grader or an edited spec makes a new version and `evalkit grade`
adds new grade rows; the old ones are kept. The judge hashes its own prompt and settings (cc_judge.version).
`original_grade` grades cannot be made again from the stored answer and keep the version they were given. A
correction of a grade is a row in grade_override (override), never a new version.
"""
import getpass
import json
import time

from .. import db
from . import deterministic, pycode, checkfn, cases, cc_judge, value
from .version import code

REGISTRY = {
    "exact": deterministic.exact, "regex": deterministic.regex,
    "python_tests": pycode.python_tests, "check": checkfn.check,
    "harness_cases": cases.harness_cases, "value": value.value,
}
# The grader names a spec type's grades are stored under. Within a spec type the newest grade counts. A spec type
# not listed is stored under its own name. `judge` is graded by a Claude Code session (judge_cc); grades from
# before that split are stored as `judge` and count until a newer judgement replaces them.
GRADES_AS = {"judge": ((cc_judge.NAME, "judge"),)}
# What each grader (spec type or grader name) is, and when its grade counts as passed. The views (evalkit/views.py)
# read these: they are the only definition of a grader's kind (dim_grader) and of `passed` (fact_answer, fact_grade).
JUDGES = (cc_judge.NAME,)
KIND = {**{name: "automatic" for name in REGISTRY}, **{name: "judge" for name in ("judge", *JUDGES)},
        "original_grade": "imported"}   # the grade an imported answer came with
PASS_RULE = {**{name: "full_score" for name in REGISTRY},   # every test, pattern, case or check met
             **{name: "verdict" for name in ("judge", *JUDGES)},   # the rubric's pass bar, not the score
             "original_grade": "verdict"}  # as the import recorded it
PASS_SQL = {"full_score": "{score} >= 1", "verdict": "{passed}"}
# The task.yaml key a grader type is given (by that name) and whether a task it grades must have it: `expected`, what
# an automatic grader compares an answer against, and `reference`, the prose the judge is shown when the task has one.
# The other types read neither. specs.check_task holds every task.yaml to this; task_version stores both as JSON.
TASK_KEYS = {"exact": ("expected", True), "value": ("expected", True), "judge": ("reference", False)}


def task_inputs(tv, spec_type: str) -> dict:
    """The keyword arguments a grader type gets from task version tv besides (sample, tv, gspec): {} when it reads no
    answer key (TASK_KEYS)."""
    if spec_type not in TASK_KEYS:
        return {}
    key = TASK_KEYS[spec_type][0]
    return {key: None if tv[key] is None else json.loads(tv[key])}


def names_of(spec_type: str) -> list[str]:
    """Every grader name a spec type's grades are stored under, by precedence (GRADES_AS)."""
    return [n for tier in GRADES_AS.get(spec_type, ((spec_type,),)) for n in tier]


def spec_type_of(grader: str) -> str:
    """The spec type a grader name grades (GRADES_AS); a name not listed grades its own type."""
    return next((t for t in GRADES_AS if grader in names_of(t)), grader)


def specs_of(tv, s) -> list[dict]:
    """The graders of answer s (a sample row) to task version tv: none when its suite does not grade (speed)."""
    if json.loads(s["params"] or "{}").get("grade", True) is False:
        return []
    g = json.loads(tv["spec"])["grader"]
    return g if isinstance(g, list) else [g]


UNVERSIONED = ("original_grade",)   # an import's grade: nothing makes it again from the answer


def version_of(grader: str, gspec: dict, opts: dict | None = None) -> str:
    """The current version of grader (a grader name) for one spec. opts: judge_cc {model, root}. An imported grade
    has no code to hash: its version is its name."""
    if grader == cc_judge.NAME:
        return cc_judge.version(gspec, opts["model"], opts["root"])
    if grader in UNVERSIONED:
        return grader
    if grader not in REGISTRY:
        raise KeyError(f"no grader named {grader!r}")
    return f"{grader}@{db.sha([code(REGISTRY[grader]), gspec])[:8]}"


def _insert(con, sid, grader, ver, score, passed, details, **extra):
    """Store a grade."""
    con.execute(
        "INSERT OR IGNORE INTO grade(sample_id, grader, grader_version, score, passed, details, judge_model, judge_raw,"
        " input_tokens, output_tokens, cost_usd, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (sid, grader, ver, score, None if passed is None else int(passed), db.jdump(details),
         extra.get("judge_model"), extra.get("judge_raw"), extra.get("input_tokens"), extra.get("output_tokens"),
         extra.get("cost_usd"), time.time()))
    con.commit()


def _load(con, sid):
    s = con.execute("SELECT * FROM sample WHERE id=?", (sid,)).fetchone()
    tv = con.execute("SELECT * FROM task_version WHERE id=?", (s["task_version_id"],)).fetchone()
    return s, tv


def _grade_id(con, sid, grader, ver):
    r = con.execute("SELECT id FROM grade WHERE sample_id=? AND grader=? AND grader_version=?",
                    (sid, grader, ver)).fetchone()
    return r[0] if r else None


def grade_sample(con, sid) -> str | None:
    """Run the task's automatic graders on one answer, each that has no grade at its current version (the judge goes
    through `evalkit judge`). Only a valid answer is graded (views.valid_answers)."""
    from .. import views
    if not views.valid_answers(con, [sid]):
        return None
    s, tv = _load(con, sid)
    out = []
    for gspec in specs_of(tv, s):
        t = gspec["type"]
        if KIND.get(t) != "automatic":
            continue
        ver = version_of(t, gspec)
        if _grade_id(con, sid, t, ver):
            continue
        score, passed, details = REGISTRY[t](s, tv, gspec, **task_inputs(tv, t))
        _insert(con, sid, t, ver, score, passed, details)
        out.append(f"{t}:{'?' if score is None else round(score, 2)}")
    return " ".join(out) or None


def pending(con, sample_ids, grader, opts=None):
    """[(sid, gspec, version, state)]: the valid answers among sample_ids (views.valid_answers) whose task has a spec
    that `grader` (a grader name) grades, without a grade by `grader` at its current version. state: 'new' = no grade
    of that spec under any of its names (GRADES_AS), 'out_of_date' = graded only by other versions or names."""
    from .. import views
    spec_type, todo = spec_type_of(grader), []
    names = names_of(spec_type)
    for sid in views.valid_answers(con, sample_ids):
        s, tv = _load(con, sid)
        for gspec in specs_of(tv, s):
            if gspec["type"] != spec_type:
                continue
            ver = version_of(grader, gspec, opts)
            if not _grade_id(con, sid, grader, ver):
                other = con.execute("SELECT 1 FROM grade WHERE sample_id=? AND grader IN"
                                    " (SELECT value FROM json_each(?))", (sid, json.dumps(names))).fetchone()
                todo.append((sid, gspec, ver, "out_of_date" if other else "new"))
    return todo


def grade_many(con, sample_ids):
    n = 0
    for sid in sample_ids:
        if grade_sample(con, sid):
            n += 1
    print(f"automatic grades written: {n} answers")


# ---------- corrections: grade_override ----------

def effective(con, grade_id) -> tuple:
    """(score, passed, details) of a grade with its latest correction applied (views.LATEST_OVERRIDE)."""
    from .. import views
    r = con.execute(f"SELECT CASE WHEN o.id IS NULL THEN g.score ELSE o.score END,"
                    f" CASE WHEN o.id IS NULL THEN g.passed ELSE o.passed END,"
                    f" CASE WHEN o.id IS NULL THEN g.details ELSE o.details END"
                    f" FROM grade g LEFT JOIN grade_override o ON o.id = {views.LATEST_OVERRIDE.format(grade='g')}"
                    f" WHERE g.id = ?", (grade_id,)).fetchone()
    return r[0], r[1], json.loads(r[2]) if r[2] else None


def raw(con, grade_id) -> tuple:
    """(score, passed, details) of a grade as stored, without corrections."""
    r = con.execute("SELECT score, passed, details FROM grade WHERE id = ?", (grade_id,)).fetchone()
    return r[0], r[1], json.loads(r[2]) if r[2] else None


def corrected(con, grade_id) -> bool:
    return con.execute("SELECT 1 FROM grade_override WHERE grade_id = ?", (grade_id,)).fetchone() is not None


class OverrideError(ValueError):
    """A correction that cannot be recorded: no grade to correct, no reason, a verdict without passed."""


def add_override(con, grade_id, score, passed, details, reason, made_by) -> int:
    """Record a correction of one grade: the grade stays as it was, and the views read the correction's score, passed
    and details instead (the latest correction of a grade counts)."""
    if not (reason or "").strip():
        raise OverrideError("a correction needs a reason")
    if not (made_by or "").strip():
        raise OverrideError("a correction needs to say who made it")
    if score is not None and not 0 <= score <= 1:
        raise OverrideError(f"score must be between 0 and 1, got {score}")
    g = con.execute("SELECT grader FROM grade WHERE id = ?", (grade_id,)).fetchone()
    if g is None:
        raise OverrideError(f"no grade {grade_id}")
    if PASS_RULE.get(g[0]) == "verdict" and passed is None and score is not None:
        raise OverrideError(f"a {g[0]} grade passes by its verdict: say whether the corrected grade passed")
    cur = con.execute("INSERT INTO grade_override(grade_id, score, passed, details, reason, made_by, created_at)"
                      " VALUES (?,?,?,?,?,?,?)",
                      (grade_id, score, None if passed is None else int(passed),
                       None if details is None else db.jdump(details), reason.strip(), made_by.strip(), time.time()))
    con.commit()
    return cur.lastrowid


def override(con, sid, score, passed, reason, made_by=None, grader=None) -> int:
    """`evalkit override`: correct the grade an answer is scored by (or its latest grade by `grader`)."""
    if grader is None:
        r = con.execute("SELECT grader FROM v_primary_grade WHERE sample_id = ?", (sid,)).fetchone()
        if r is None:
            raise OverrideError(f"answer {sid} has no grade to correct")
        grader = r[0]
    r = con.execute("SELECT id FROM v_grade_latest WHERE sample_id = ? AND grader = ?", (sid, grader)).fetchone()
    if r is None:
        raise OverrideError(f"answer {sid} has no {grader} grade to correct")
    return add_override(con, r[0], score, passed, None, reason, made_by or getpass.getuser())


def judge_waiting(con, root, sample_ids=None, model=None):
    """The one rule for which answers wait for the judge (`evalkit judge status` and `export`; the dashboard's count
    should read it too): the valid answers whose task is judged and that have no judge_cc judgement at its current
    version, [(sid, gspec, version, state)], state 'new' (never judged) or 'out_of_date' (judged only by an older
    version or name). The version is a hash of code and of judging/RULES.md, so SQL cannot tell it: fact_answer's
    grading = 'awaiting_judge' means only "no judgement at all"."""
    from .. import views
    ids = views.valid_answers(con) if sample_ids is None else sample_ids
    return pending(con, ids, cc_judge.NAME, {"model": model or cc_judge.DEFAULT_MODEL, "root": root})
