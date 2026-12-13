"""Judge through a Claude Code session instead of the API (no key needed).

  evalkit judge export [-s SUITE] [-c CONFIG] [--limit N]   -> data/judge/<batch>/items.md + key.json + grades.jsonl
  (Claude grades the items in the session, writing one JSON object per line to grades.jsonl)
  evalkit judge import data/judge/<batch> --model claude-opus-5-5

Blind: items are shuffled across models and carry no config name; key.json maps item -> sample (the grader
should not open it). Uses the same SYSTEM, TEMPLATE, SCHEMA and rubric as the API judge, so grades are
comparable; the grader_version starts with "cc-" and records the model, judge_model is "claude-code:<model>".
"""
import json
import random
import time
from pathlib import Path

from .. import db
from . import judge as J


def version(gspec: dict, model: str) -> str:
    return "cc-" + db.sha([J.SYSTEM, J.TEMPLATE, J.SCHEMA, gspec, "claude-code", model])[:12]


def pending(con, sample_ids, load, specs_of, model):
    todo = []
    for sid in sample_ids:
        s, tv = load(con, sid)
        if s["status"] != "ok":
            continue
        for gspec in specs_of(tv):
            if gspec["type"] != "judge":
                continue
            # any judge grade (API or Claude Code, any model) counts as graded unless the caller forces
            if not con.execute("SELECT 1 FROM grade WHERE sample_id=? AND grader='judge'", (sid,)).fetchone():
                todo.append((sid, gspec, version(gspec, model)))
    return todo


def export(con, todo, load, outroot: Path, model: str, limit=None) -> Path:
    todo = list(todo)
    random.Random(time.time_ns()).shuffle(todo)
    if limit:
        todo = todo[:limit]
    d = outroot / time.strftime("%Y%m%d-%H%M%S")
    d.mkdir(parents=True)
    key, parts = {}, []
    for n, (sid, gspec, ver) in enumerate(todo, 1):
        s, tv = load(con, sid)
        key[n] = {"sample_id": sid, "grader_version": ver, "gspec": gspec}
        parts.append(f"\n\n# Item {n}\n\n" + J.build(s, tv, gspec)["messages"][0]["content"])
    head = (f"# Judge batch {d.name}: {len(todo)} items\n\n"
            f"Judge model: {model} via Claude Code. Instructions for the judge:\n\n> {J.SYSTEM}\n\n"
            "Write one JSON object per item to grades.jsonl in this folder:\n"
            '`{"item": N, "criteria": [{"criterion": "...", "met": true, "note": "..."}], "score": 0.0-1.0, '
            '"passed": true, "summary": "..."}`\n\nDo not open key.json.\n')
    (d / "items.md").write_text(head + "".join(parts) + "\n")
    (d / "key.json").write_text(json.dumps(key, indent=1))
    (d / "grades.jsonl").touch()
    return d


def import_(con, d: Path, model: str, insert) -> tuple[int, list[str]]:
    key = json.loads((d / "key.json").read_text())
    n, errs = 0, []
    for i, line in enumerate((d / "grades.jsonl").read_text().splitlines(), 1):
        if not line.strip():
            continue
        try:
            g = json.loads(line)
            k = key[str(g["item"])]
            score = min(1.0, max(0.0, float(g["score"])))
            assert isinstance(g["passed"], bool) and isinstance(g["criteria"], list) and isinstance(g["summary"], str)
        except Exception as e:
            errs.append(f"line {i}: {type(e).__name__}: {e}")
            continue
        insert(con, k["sample_id"], "judge", k["grader_version"], score, g["passed"],
               {"criteria": g["criteria"], "summary": g["summary"], "via": "claude-code", "batch": d.name,
                "item": g["item"]},
               judge_model=f"claude-code:{model}", judge_raw=line)
        n += 1
    con.commit()
    return n, errs
