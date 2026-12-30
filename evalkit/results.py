"""The Results tab: suites and their questions with the numbers of one config, and its answers to one question with
the reasons for their grades.

It decides nothing of its own: which answers count, their grade and what is n/a come from the views
(evalkit/views.py), what waits for a score from combined.unscored and graders.judge_waiting, and what a grade's
details say from graders/explain.py. A question is always looked up within a suite, because two suites can ask it with
different settings, and those are different answers. Reads only."""
import json
import mimetypes

from . import combined, graders, tasks
from .graders.explain import explain

NUMBERS = ("answers", "graded", "score", "pass", "task_duration_s", "tps", "tokens", "out_of_date", "imported_answers")
MEASURED = ("sample_id", "rep", "run_id", "state", "counts", "grading", "score", "passed", "grader", "started_at", "duration_s",
            "gen_tokens", "gen_tps", "prompt_tokens", "gpu_energy_j", "finish_reason", "ended_by", "config_version", "imported",
            "outdated_config", "outdated_limit", "outdated_task", "error_kind", "error_detail", "superseded_note", "invalid_note", "na")


class Unknown(LookupError):
    """A suite, question, config or answer the database does not have."""


def _rows(con, sql, args=()):
    return [dict(r) for r in con.execute(sql, args)]


def _config(con, config):
    if not con.execute("SELECT 1 FROM dim_config WHERE config = ?", (config,)).fetchone():
        raise Unknown(f"no config {config}")


def configs(con) -> list[dict]:
    """The configs with a place on a leaderboard (test configs have none), by model variant."""
    return _rows(con, "SELECT config, config_label AS label, model, config_status AS status, retired FROM dim_config"
                      " WHERE config IN (SELECT config FROM leaderboard_variant) ORDER BY config_label, config")


def tree(con, root, config=None) -> dict:
    """Every suite and collection, and each suite's questions by id. With a config: its numbers for each
    of them (`numbers`, None where it has no answer that counts), how many answers it can give (`expected`, 0: it can
    take none) and, per question, why it cannot take it (`na`)."""
    scopes = [{**s, "tasks": []} for s in combined.listed_suites(con)]
    by_name = {s["name"]: s for s in scopes}
    for r in con.execute("SELECT sl.scope, sl.task_id, t.title, t.category, MAX(sl.rep) AS reps, sl.grades"
                         " FROM scope_slot sl JOIN task t ON t.id = sl.task_id WHERE sl.kind = 'suite'"
                         " GROUP BY sl.scope, sl.task_id ORDER BY sl.scope, sl.task_id"):
        by_name[r["scope"]]["graded_suite"] = bool(r["grades"])
        by_name[r["scope"]]["tasks"].append({k: r[k] for k in ("task_id", "title", "category", "reps")})
    out = {"config": config, "configs": configs(con), "scopes": scopes}
    if config is None:
        return out
    _config(con, config)
    cols = ", ".join(f'"{c}"' for c in NUMBERS)
    numbers = {r["scope"]: r for r in _rows(con, f"SELECT scope, {cols} FROM leaderboard WHERE config = ?", (config,))}
    per_task = {(r["scope"], r["key"]): r for r in
                _rows(con, f"SELECT scope, key, {cols} FROM leaderboard_task WHERE config = ?", (config,))}
    expected = dict(con.execute("SELECT scope, expected FROM scope_expected WHERE config = ?", (config,)).fetchall())
    na = dict(con.execute("SELECT task_id, na FROM config_task_na WHERE config = ?", (config,)).fetchall())
    waiting = combined.unscored(con, root, list(by_name)).get(config, {})
    for s in scopes:
        s.update(numbers=numbers.get(s["name"]), expected=expected.get(s["name"], 0),
                 unscored=waiting.get(s["name"]))
        for t in s["tasks"]:
            t.update(numbers=per_task.get((s["name"], t["task_id"])), na=na.get(t["task_id"]))
    return out


def question(tv) -> dict:
    """What a question version (a task_version row) asks, and its answer key."""
    spec, files = json.loads(tv["spec"]), json.loads(tv["files"] or "{}")
    image = None
    if spec.get("image"):
        stored = files[spec["image"]]
        image = f"data:{mimetypes.guess_type(spec['image'])[0]};base64,{stored.removeprefix('base64:')}"
    key = {k: None if tv[k] is None else json.loads(tv[k]) for k in ("expected", "reference")}
    old = json.loads(tv["golden"]) if tv["golden"] is not None and key == {"expected": None, "reference": None} else None
    return {"version": tv["version"], "is_current": bool(tv["is_current"]), "turns": tasks.turns(spec),
            "system": tv["system"], "prompt": tv["prompt"], "image": image, "harness": "harness" in spec,
            **key, "answer_key": old}   # answer_key: versions from before schema 8 did not say which of the two it was


def _grades(con, a, tv) -> list[dict]:
    """The latest grade of each grader of answer a, the one it is scored by first, with their reasons."""
    specs = json.loads(tv["spec"])["grader"]
    specs = specs if isinstance(specs, list) else [specs]
    extra = con.execute("SELECT extra FROM sample WHERE id = ?", (a["sample_id"],)).fetchone()[0]
    record = json.loads(extra or "{}").get("harness_record")
    out = []
    for g in _rows(con, "SELECT grader, grader_version, judge_model, score, passed, details, created_at, override_reason"
                        " FROM fact_grade WHERE sample_id = ? AND is_latest ORDER BY created_at DESC, grade_id DESC",
                   (a["sample_id"],)):
        spec = next((s for s in specs if s["type"] == graders.spec_type_of(g["grader"])), None)
        details = json.loads(g.pop("details") or "null")
        out.append({**g, "primary": g["grader"] == a["grader"], "kind": graders.KIND[g["grader"]],
                    "why": explain(g["grader"], details, spec, record)})
    return sorted(out, key=lambda g: not g["primary"])


def _full(con, root, a, tv) -> dict:
    """Answer a (a fact_answer row) with its text, its grades and whether it waits for the judge ('new', or
    'out_of_date': judged only by an older version of the judge)."""
    waits = graders.judge_waiting(con, root, [a["sample_id"]])
    return {**{k: a[k] for k in MEASURED}, "content": a["content"], "reasoning": a["reasoning"],
            "judge": waits[0][3] if waits else None, "grades": _grades(con, a, tv)}


def _version(con, task_version_id):
    return con.execute("SELECT * FROM task_version WHERE id = ?", (task_version_id,)).fetchone()


def _models(con, suite, task_id) -> list[dict]:
    """Every config's numbers on one question of a suite."""
    numbers = {r["config"]: r for r in _rows(con, 'SELECT config, answers, graded, score, "pass", out_of_date FROM'
                                                  " leaderboard_task WHERE scope = ? AND key = ?", (suite, task_id))}
    na = dict(con.execute("SELECT config, na FROM config_task_na WHERE task_id = ?", (task_id,)).fetchall())
    return [{**c, "numbers": numbers.get(c["config"]), "na": na.get(c["config"])} for c in configs(con)]


def task(con, root, suite, task_id, config=None) -> dict:
    """One question of a suite: what it asks now, every config's numbers on it and, with a config, its `reps`: for each
    rep the suite asks, `shows` = answer (the one that counts, in full), na (it cannot take the question), failed (its
    newest failed request) or not_run. `earlier`: its other answers to the question, without their text."""
    slots = _rows(con, "SELECT rep, task_version_id, grades FROM scope_slot WHERE scope = ? AND kind = 'suite'"
                       " AND task_id = ? ORDER BY rep", (suite, task_id))
    if not slots:
        raise Unknown(f"no question {task_id} in a suite {suite}")
    tv = _version(con, slots[0]["task_version_id"])
    about = con.execute("SELECT title, category FROM task WHERE id = ?", (task_id,)).fetchone()
    out = {"suite": suite, "task_id": task_id, "title": about["title"], "category": about["category"],
           "graded_suite": bool(slots[0]["grades"]), "question": question(tv), "models": _models(con, suite, task_id),
           "config": config, "reps": [], "earlier": []}
    if config is None:
        return out
    _config(con, config)
    answers = _rows(con, "SELECT * FROM scope_answer WHERE scope = ? AND task_id = ? AND config = ?"
                         " ORDER BY COALESCE(started_at, 0) DESC, sample_id DESC", (suite, task_id, config))
    na = con.execute("SELECT na FROM config_task_na WHERE config = ? AND task_id = ?", (config, task_id)).fetchone()
    shown = set()
    for slot in slots:
        mine = [a for a in answers if a["rep"] == slot["rep"]]
        a = next((a for a in mine if a["counts"]), None)
        entry = {"rep": slot["rep"], "shows": "answer" if a else "na" if na else "not_run", "na": na and na["na"]}
        if a is None and not na:
            a = next((a for a in mine if a["state"] == "error" and not a["outdated_task"]), None)
            if a:
                entry["shows"] = "failed"
        if a:
            shown.add(a["sample_id"])
            entry["answer"] = _full(con, root, a, tv)
        out["reps"].append(entry)
    out["earlier"] = [{k: a[k] for k in MEASURED} for a in answers if a["sample_id"] not in shown]
    return out


def answer(con, root, sample_id) -> dict:
    """One answer in full, whatever its state, with the question version it answered."""
    a = con.execute("SELECT * FROM fact_answer WHERE sample_id = ?", (sample_id,)).fetchone()
    if a is None:
        raise Unknown(f"no answer {sample_id}")
    tv = _version(con, a["task_version_id"])
    return {"task_id": a["task_id"], "config": a["config"], "question": question(tv), **_full(con, root, a, tv)}
