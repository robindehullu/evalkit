"""Grader registry. A task's `grader:` is one spec or a list of specs: {type: exact|numeric|regex|contains|
python_tests|check|harness_cases|judge|human|none, ...options}. Each grader returns (score 0..1 | None,
passed bool | None, details dict). A grader that reads the task's answer key is given it by name (TASK_KEYS):
`expected` for exact and numeric, `reference` for the judges.

A grade's version is `<grader>@<hash8>`: the hash of the grader's own code (version.code: its function, the helpers
and constants it reaches) and of its spec, so a fixed grader or an edited spec makes a new version and `evalkit grade`
adds new grade rows; the old ones are kept. The two judges hash their own prompt and settings (judge.version,
cc_judge.version). `human` and `original_grade` grades cannot be made again from the stored answer and keep the
version they were given. A correction of a grade is a row in grade_override (override), never a new version.
"""
import getpass
import json
import time

from .. import db
from . import deterministic, pycode, checkfn, cases, judge, cc_judge
from .version import code

REGISTRY = {
    "exact": deterministic.exact, "numeric": deterministic.numeric, "regex": deterministic.regex,
    "contains": deterministic.contains, "python_tests": pycode.python_tests, "check": checkfn.check,
    "harness_cases": cases.harness_cases,
}
# The grader names a spec type's grades are stored under, in tiers: a grade under an earlier tier counts before any
# under a later one, and within a tier the newest counts. A spec type not listed is stored under its own name.
# `judge` is graded by the API judge (judge_api) or a Claude Code session (judge_cc); grades from before that split
# are stored as `judge` and count until the answer is judged again.
GRADES_AS = {"judge": ((judge.NAME, cc_judge.NAME), ("judge",))}
# What each grader (spec type or grader name) is, and when its grade counts as passed. The views (evalkit/views.py)
# read these: they are the only definition of a grader's kind (dim_grader) and of `passed` (fact_answer, fact_grade).
JUDGES = (judge.NAME, cc_judge.NAME)
KIND = {**{name: "automatic" for name in REGISTRY}, **{name: "judge" for name in ("judge", *JUDGES)},
        "human": "human",
        "original_grade": "imported",   # the grade an imported answer came with
        "none": None}                   # not graded (speed probes)
PASS_RULE = {**{name: "full_score" for name in REGISTRY},   # every test, pattern, case or check met
             **{name: "verdict" for name in ("judge", *JUDGES)},   # the rubric's pass bar, not the score
             "original_grade": "verdict",  # as the import recorded it
             "human": "half_score"}
PASS_SQL = {"full_score": "{score} >= 1", "half_score": "{score} >= 0.5", "verdict": "{passed}"}
# The task.yaml key a grader type is given (by that name) and whether a task it grades must have it: `expected`, what
# an automatic grader compares an answer against, and `reference`, the prose the judge is shown when the task has one.
# The other types read neither. specs.check_task holds every task.yaml to this; task_version stores both as JSON.
TASK_KEYS = {"exact": ("expected", True), "numeric": ("expected", True), "judge": ("reference", False)}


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


UNVERSIONED = ("human", "original_grade")   # a person's or an import's grade: nothing makes it again from the answer


def version_of(grader: str, gspec: dict, opts: dict | None = None) -> str:
    """The current version of grader (a grader name) for one spec. opts: judge_api {model, effort, concurrency};
    judge_cc {model, root}. A human or imported grade has no code to hash: its version is its name."""
    if grader == judge.NAME:
        return judge.version(gspec, opts or {})
    if grader == cc_judge.NAME:
        return cc_judge.version(gspec, opts["model"], opts["root"])
    if grader in UNVERSIONED:
        return grader
    if grader not in REGISTRY:
        raise KeyError(f"no grader named {grader!r}")
    return f"{grader}@{db.sha([code(REGISTRY[grader]), gspec])[:8]}"


def _insert(con, sid, grader, ver, score, passed, details, **extra):
    """Store a grade. When the grade it replaces (the latest by this grader for this answer) had a correction and gave
    the same result as this one, the correction is carried to this grade (carried_from); otherwise it stays on the
    old grade and stops counting, and stranded_corrections lists it."""
    before = con.execute("SELECT id FROM grade WHERE sample_id=? AND grader=? ORDER BY created_at DESC, id DESC"
                         " LIMIT 1", (sid, grader)).fetchone()
    cur = con.execute(
        "INSERT OR IGNORE INTO grade(sample_id, grader, grader_version, score, passed, details, judge_model, judge_raw,"
        " input_tokens, output_tokens, cost_usd, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (sid, grader, ver, score, None if passed is None else int(passed), db.jdump(details),
         extra.get("judge_model"), extra.get("judge_raw"), extra.get("input_tokens"), extra.get("output_tokens"),
         extra.get("cost_usd"), time.time()))
    if cur.rowcount and before:
        _carry(con, before[0], cur.lastrowid)
    con.commit()


def _carry(con, old_id, new_id):
    from .. import views
    o = con.execute("SELECT o.* FROM grade g JOIN grade_override o ON o.id = " + views.LATEST_OVERRIDE.format(grade="g")
                    + " WHERE g.id = ?", (old_id,)).fetchone()
    if o is None or not _same(raw(con, old_id), raw(con, new_id)):
        return
    con.execute("INSERT INTO grade_override(grade_id, score, passed, details, reason, made_by, created_at, carried_from)"
                " VALUES (?,?,?,?,?,?,?,?)", (new_id, o["score"], o["passed"], o["details"], o["reason"], o["made_by"],
                                              time.time(), o["id"]))


def _load(con, sid):
    s = con.execute("SELECT * FROM sample WHERE id=?", (sid,)).fetchone()
    tv = con.execute("SELECT * FROM task_version WHERE id=?", (s["task_version_id"],)).fetchone()
    return s, tv


def _grade_id(con, sid, grader, ver):
    r = con.execute("SELECT id FROM grade WHERE sample_id=? AND grader=? AND grader_version=?",
                    (sid, grader, ver)).fetchone()
    return r[0] if r else None


def grade_sample(con, sid) -> str | None:
    """Run the task's automatic graders on one answer, each that has no grade at its current version (the judges go
    through grade_many). Only a valid answer is graded (views.valid_answers)."""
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


def pending(con, sample_ids, grader, opts=None, graded=False):
    """[(sid, gspec, version, state)]: the valid answers among sample_ids (views.valid_answers) whose task has a spec
    that `grader` (a grader name) grades, without a grade by `grader` at its current version. state: 'new' = no grade
    of that spec under any of its names (GRADES_AS), 'out_of_date' = graded only by other versions or names.
    graded: list instead the answers that do have that grade, state 'graded' (for regrade)."""
    from .. import views
    spec_type, todo = spec_type_of(grader), []
    names = names_of(spec_type)
    for sid in views.valid_answers(con, sample_ids):
        s, tv = _load(con, sid)
        for gspec in specs_of(tv, s):
            if gspec["type"] != spec_type:
                continue
            ver = version_of(grader, gspec, opts)
            have = _grade_id(con, sid, grader, ver)
            if graded:
                if have:
                    todo.append((sid, gspec, ver, "graded"))
            elif not have:
                other = con.execute("SELECT 1 FROM grade WHERE sample_id=? AND grader IN"
                                    " (SELECT value FROM json_each(?))", (sid, json.dumps(names))).fetchone()
                todo.append((sid, gspec, ver, "out_of_date" if other else "new"))
    return todo


def _record_grade(con, sid, ver, score, passed, details, extra, grader=judge.NAME):
    _insert(con, sid, grader, ver, score, passed, details, **extra)


def grade_many(con, sample_ids, judge=False, batch=False, judge_opts=None):
    n = 0
    for sid in sample_ids:
        if grade_sample(con, sid):
            n += 1
    print(f"automatic grades written: {n} answers")
    if judge:
        from . import judge as J   # the argument `judge` hides the module
        todo = pending(con, sample_ids, J.NAME, judge_opts)
        if not todo:
            print("judge: nothing to grade")
            return
        J.run(con, todo, judge_opts or {}, batch=batch, record=_record_grade, load=_load)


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


def _same(a: tuple, b: tuple) -> bool:
    """Two (score, passed, details) results are the same grade."""
    return a[0] == b[0] and (None if a[1] is None else bool(a[1])) == (None if b[1] is None else bool(b[1])) \
        and json.loads(db.jdump(a[2])) == json.loads(db.jdump(b[2]))


def regrade(con, sample_ids, grader, reason, made_by, judge_opts=None) -> tuple[int, int, int, int]:
    """Run `grader` again on answers it already graded at its current version. A result equal to the grade as stored,
    or to its latest correction, changes nothing. A result that differs is recorded as a correction with `reason`,
    unless the grade already has a correction: a regrade never writes over one, it counts it as a conflict (and prints
    it) for a person to settle with `evalkit override`. Answers without that grade get one, as `evalkit grade` would.
    An automatic grader or the API judge only: a Claude Code judgement is corrected with `evalkit judge import --fix`,
    a human or imported grade with `evalkit override`.
    Returns (new grades, corrections, unchanged, conflicts)."""
    if grader != judge.NAME and KIND.get(grader) != "automatic":
        how = "`evalkit judge import --fix`" if grader == cc_judge.NAME else "`evalkit override`"
        raise OverrideError(f"regrade runs an automatic grader or {judge.NAME}, not {grader}: correct a {grader} grade"
                            f" with {how}")
    if not (reason or "").strip():
        raise OverrideError("regrade needs a reason (--reason)")
    n = {"new": 0, "fixed": 0, "same": 0, "conflict": 0}

    def record(con, sid, ver, score, passed, details, extra):
        gid = _grade_id(con, sid, grader, ver)
        if gid is None:
            _insert(con, sid, grader, ver, score, passed, details, **extra)
            n["new"] += 1
        elif _same((score, passed, details), raw(con, gid)) or _same((score, passed, details), effective(con, gid)):
            n["same"] += 1
        elif corrected(con, gid):
            print(f"answer {sid}: {grader} now gives {score}, but its grade has a correction; left as it is")
            n["conflict"] += 1
        else:
            if extra:   # the judge's usage, without its raw reply
                details = {**details, "usage": {k: v for k, v in extra.items() if k != "judge_raw"}}
            add_override(con, gid, score, passed, details, reason, made_by)
            n["fixed"] += 1

    todo = pending(con, sample_ids, grader, judge_opts) + pending(con, sample_ids, grader, judge_opts, graded=True)
    if grader == judge.NAME:
        if todo:
            judge.run(con, todo, judge_opts or {}, batch=False, record=record, load=_load)
    else:
        for sid, gspec, ver, _ in todo:
            s, tv = _load(con, sid)
            record(con, sid, ver, *REGISTRY[grader](s, tv, gspec, **task_inputs(tv, grader)), {})
    return n["new"], n["fixed"], n["same"], n["conflict"]


def judge_waiting(con, root, sample_ids=None, model=None):
    """The one rule for which answers wait for the judge (`evalkit judge status` and `export`; the dashboard's count
    should read it too): the valid answers whose task is judged and that have no judge_cc judgement at its current
    version, [(sid, gspec, version, state)], state 'new' (never judged) or 'out_of_date' (judged only by an older
    version or name). The version is a hash of code and of judging/RULES.md, so SQL cannot tell it: fact_answer's
    grading = 'awaiting_judge' means only "no judgement at all"."""
    from .. import views
    ids = views.valid_answers(con) if sample_ids is None else sample_ids
    return pending(con, ids, cc_judge.NAME, {"model": model or cc_judge.DEFAULT_MODEL, "root": root})


def stranded_corrections(con) -> list:
    """Corrections that no longer count because their grade was replaced (a new version, or a judgement under a newer
    grader name) and were not carried to the new grade (_insert carries one only when the result is the same): the
    latest correction of each such grade, with the grade that counts now (now_grade_id, now_grader, now_version), for a
    person to carry forward with `evalkit override`."""
    from .. import views
    rows = con.execute(
        "SELECT o.id, o.reason, o.made_by, o.score, o.passed, o.created_at, g.id AS grade_id, g.sample_id, g.grader,"
        " g.grader_version, (l.id IS NOT NULL) AS latest"
        " FROM grade g JOIN grade_override o ON o.id = " + views.LATEST_OVERRIDE.format(grade="g") +
        " LEFT JOIN v_grade_latest l ON l.id = g.id"
        " WHERE NOT EXISTS (SELECT 1 FROM grade_override c WHERE c.carried_from = o.id)"
        " ORDER BY g.sample_id, o.id").fetchall()
    out = []
    for r in rows:
        tiers = GRADES_AS.get(spec_type_of(r["grader"]), ((r["grader"],),))
        mine = next(i for i, t in enumerate(tiers) if r["grader"] in t)
        earlier = [n for t in tiers[:mine] for n in t]
        same = [n for n in tiers[mine] if n != r["grader"] or not r["latest"]]
        # what counts instead: a grade under an earlier tier, or a newer one under this tier (this name included when
        # this grade is no longer its latest)
        now = con.execute("SELECT id, grader, grader_version FROM v_grade_latest l WHERE sample_id = ?"
                          " AND (grader IN (SELECT value FROM json_each(?))"
                          "      OR (grader IN (SELECT value FROM json_each(?)) AND (created_at, id) > (?, ?)))"
                          " ORDER BY created_at DESC, id DESC LIMIT 1",
                          (r["sample_id"], json.dumps(earlier), json.dumps(same), *con.execute(
                              "SELECT created_at, id FROM grade WHERE id = ?", (r["grade_id"],)).fetchone())).fetchone()
        if now:
            out.append({**dict(r), "now_grade_id": now[0], "now_grader": now[1], "now_version": now[2]})
    return out


def store_human(con, sid, score, note=None):
    _insert(con, sid, "human", "human", score, score >= 0.5, {"note": note})
