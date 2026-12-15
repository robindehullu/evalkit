#!/usr/bin/env python3
"""Compare evalkit's primary grades with the original November grades on the same answers (disagreements listed).

Reads the database read-only through the views (`answer_state`, `v_primary_grade`), so it never migrates it."""
import os
import sqlite3
from pathlib import Path

ROOT = Path(os.environ.get("EVALKIT_ROOT") or Path(__file__).resolve().parent.parent)
con = sqlite3.connect(f"file:{ROOT / 'data' / 'evalkit.sqlite'}?mode=ro", uri=True)
con.row_factory = sqlite3.Row
rows = con.execute("""
    SELECT a.sample_id id, a.task_id, a.config cfg, a.rep, legacy.passed legacy,
           p.passed, p.grader, g.details
    FROM answer_state a
    JOIN grade legacy ON legacy.sample_id = a.sample_id AND legacy.grader = 'original_grade'
    LEFT JOIN v_primary_grade p ON p.sample_id = a.sample_id
    LEFT JOIN v_grade_latest g ON g.sample_id = a.sample_id AND g.grader = p.grader
    WHERE a.valid""").fetchall()
agree = dis = missing = 0
for r in rows:
    if r["passed"] is None or r["legacy"] is None:
        missing += 1
    elif bool(r["passed"]) == bool(r["legacy"]):
        agree += 1
    else:
        dis += 1
        print(f"DIFF #{r['id']} {r['task_id']:16} {r['cfg']:28} rep{r['rep']} legacy={bool(r['legacy'])} "
              f"evalkit={bool(r['passed'])} ({r['grader']}) {(r['details'] or '')[:110]}")
print(f"agree {agree}, disagree {dis}, not comparable {missing} (no grade yet on one side)")
