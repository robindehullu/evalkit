#!/usr/bin/env python3
"""Compare evalkit's grades with the original round-1 grades on the same answers (per task, disagreements listed)."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evalkit import db, report  # noqa: E402

con = db.connect(ROOT / "data" / "evalkit.sqlite")
rows = con.execute("""SELECT s.id, tv.task_id, c.name cfg, s.rep, g.passed legacy FROM sample s
    JOIN task_version tv ON tv.id=s.task_version_id
    JOIN config_version cv ON cv.id = s.config_version_id JOIN config c ON c.id = cv.config_id
    JOIN grade g ON g.sample_id=s.id AND g.grader='original_grade' WHERE s.status='ok'""").fetchall()
prim = report.primary_grades(con, [r["id"] for r in rows])
agree = dis = missing = 0
for r in rows:
    p = prim.get(r["id"])
    if p is None or p["passed"] is None or r["legacy"] is None:
        missing += 1
        continue
    if bool(p["passed"]) == bool(r["legacy"]):
        agree += 1
    else:
        dis += 1
        print(f"DIFF #{r['id']} {r['task_id']:16} {r['cfg']:28} rep{r['rep']} legacy={bool(r['legacy'])} "
              f"evalkit={bool(p['passed'])} ({p['grader']}) {(p['details'] or '')[:110]}")
print(f"agree {agree}, disagree {dis}, not comparable {missing} (no grade yet on one side)")
