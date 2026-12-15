"""Text reports. The same numbers come from the v_sample view, which a frontend can read too."""
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean

from . import graders
from .db import stale_sql
from .support import Support


def primary_grades(con, sample_ids):
    """One grade per sample: the first grader in the task's spec that has a grade (latest version)."""
    out = {}
    for sid in sample_ids:
        s = con.execute("SELECT * FROM sample WHERE id=?", (sid,)).fetchone()
        tv = con.execute("SELECT * FROM task_version WHERE id=?", (s["task_version_id"],)).fetchone()
        rows = {r["grader"]: r for r in con.execute("SELECT * FROM v_grade_latest WHERE sample_id=?", (sid,))}
        for g in graders.specs_of(tv, s):
            if g["type"] in rows:
                out[sid] = rows[g["type"]]
                break
    return out


def samples_for(con, suite: dict, config_names=None, all_versions=False):
    q = ("SELECT s.*, tv.task_id, tv.labels, tv.is_current, c.name AS config, " + stale_sql() + " AS stale FROM sample s "
         "JOIN task_version tv ON tv.id=s.task_version_id JOIN config_version cv ON cv.id=s.config_version_id "
         "JOIN config c ON c.id=cv.config_id LEFT JOIN config_version_info ci ON ci.config_version_id=cv.id "
         "WHERE s.status='ok' AND s.params_hash=? AND tv.task_id IN (%s) AND s.rep<=?" % ",".join("?" * len(suite["task_ids"])))
    rows = con.execute(q, [suite["params_hash"], *suite["task_ids"], suite["reps"]]).fetchall()
    rows = [r for r in rows if all_versions or r["is_current"]]
    if config_names:
        rows = [r for r in rows if r["config"] in config_names]
    # a config holds answers from several versions (imported rows, older setups): keep the newest
    # answer per question version and rep, the same rule as fact_answer.is_newest
    newest = {}
    for r in rows:
        k = (r["config"], r["task_version_id"], r["rep"])
        if k not in newest or ((r["started_at"] or 0), r["id"]) > ((newest[k]["started_at"] or 0), newest[k]["id"]):
            newest[k] = r
    return list(newest.values())


def fmt(x, nd=2):
    return "-" if x is None else (f"{x:.{nd}f}" if isinstance(x, float) else str(x))


def report(con, suite, config_names=None, by=None, all_versions=False, title=None):
    """suite: one resolved suite, or a list of them (a collection's parts; answers are pooled, each once)."""
    ps = suite if isinstance(suite, list) else [suite]
    rows, seen = [], set()
    for p in ps:
        for r in samples_for(con, p, config_names, all_versions):
            if r["id"] not in seen:
                seen.add(r["id"])
                rows.append({**dict(r), "suite": p["name"]})
    if not rows:
        print("no samples for this suite/params yet")
        return
    grades = primary_grades(con, [r["id"] for r in rows])
    # questions a config cannot take (no vision, prompt larger than its context) are n/a: never in its score
    sup = Support(con, Path(__file__).resolve().parents[1])
    na = defaultdict(set)
    for c in {r["config"] for r in rows}:
        for t in {t for p in ps for t in p["task_ids"]}:
            if why := sup.why_not(c, t):
                na[(c, why)].add(t)
    rows = [r for r in rows if not sup.why_not(r["config"], r["task_id"])]
    groups = defaultdict(list)
    for r in rows:
        keys = [None]
        if by == "label":
            keys = json.loads(r["labels"]) or ["(none)"]
        elif by == "task":
            keys = [r["task_id"]]
        elif by == "suite":
            keys = [r["suite"]]
        elif by == "category":
            keys = [r["task_id"].split(".", 1)[0]]
        for k in keys:
            groups[(r["config"], k)].append(r)
    n_tasks = len({t for p in ps for t in p["task_ids"]})
    hdr = ["config", by or "", "samples", "graded", "stale", "score", "pass%", "gen tok/s", "tokens", "draft acc%", "VRAM MiB"]
    lines = [hdr]
    for (cfg, k), rs in sorted(groups.items(), key=lambda x: (x[0][0], str(x[0][1]))):
        gs = [grades[r["id"]] for r in rs if r["id"] in grades and grades[r["id"]]["score"] is not None]
        acc = [r["draft_accepted"] / r["draft_n"] for r in rs if r["draft_n"]]
        lines.append([cfg, k or "", f"{len(rs)}", f"{len(gs)}",
                      # still counted until a rerun replaces them: answer format not enforced, or an older
                      # version of the config (db.stale_sql)
                      str(sum(1 for r in rs if r["stale"]) or ""),
                      fmt(mean(g["score"] for g in gs) if gs else None),
                      fmt(100 * mean(g["passed"] or 0 for g in gs) if gs else None, 0),
                      fmt(mean(r["gen_tps"] for r in rs if r["gen_tps"]) if any(r["gen_tps"] for r in rs) else None, 1),
                      fmt(round(mean(r["gen_tokens"] or 0 for r in rs))),
                      fmt(100 * mean(acc) if acc else None, 0),
                      fmt(max((r["vram_peak_mib"] or 0) for r in rs) or None)])
    widths = [max(len(str(l[i])) for l in lines) for i in range(len(hdr))]
    if len(ps) == 1 and not title:
        print(f"suite {ps[0]['name']}: {n_tasks} tasks x {ps[0]['reps']} reps, params {ps[0]['params_hash']}")
    else:
        print(f"collection {title}: {n_tasks} tasks from " + ", ".join(f"{p['name']} ({len(p['task_ids'])}x{p['reps']})" for p in ps))
    for i, l in enumerate(lines):
        print("  ".join(str(c).ljust(w) for c, w in zip(l, widths)).rstrip())
        if i == 0:
            print("  ".join("-" * w for w in widths))
    for (c, why), ts in sorted(na.items()):
        print(f"n/a, not in its score: {c}: {len(ts)} question{'s' if len(ts) > 1 else ''} ({why})")
