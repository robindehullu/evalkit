"""One-off (2026-12-13): give runs made before suite versions existed their suite_version_id.
The question versions are those the run's answers used; tasks without answers in the run get the version that
was current when the run started (or the first version, for imported runs older than the task port).
Run: .venv/bin/python tools/backfill_suite_versions.py"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
from evalkit import catalog, db  # noqa: E402
from names_2026_12 import TASKS  # noqa: E402

con = db.connect(ROOT / "data" / "evalkit.sqlite")
catalog.sync_all(con, ROOT)
runs = con.execute("SELECT * FROM run WHERE suite_version_id IS NULL ORDER BY id").fetchall()
for r in runs:
    spec = json.loads(r["suite_spec"])
    used = {row["task_id"]: row["tvid"] for row in con.execute(
        "SELECT tv.task_id, MAX(tv.id) tvid FROM sample s JOIN task_version tv ON tv.id=s.task_version_id"
        " WHERE s.run_id=? GROUP BY tv.task_id", (r["id"],))}
    tvs = []
    for old in spec["task_ids"]:
        tid = TASKS.get(old, (old,))[0]
        if tid in used:
            tvs.append(used[tid])
            continue
        row = (con.execute("SELECT id FROM task_version WHERE task_id=? AND created_at<=? ORDER BY id DESC LIMIT 1",
                           (tid, r["started_at"])).fetchone()
               or con.execute("SELECT id FROM task_version WHERE task_id=? ORDER BY id LIMIT 1", (tid,)).fetchone())
        if row is None:
            print(f"run {r['id']}: task {old} not found; skipped")
            continue
        tvs.append(row["id"])
    s = {"name": r["suite"], "reps": spec["reps"], "params": spec["params"], "params_hash": spec["params_hash"]}
    svid = catalog.suite_version_id(con, s, tvs)
    con.execute("UPDATE suite_version SET note=COALESCE(note, 'backfilled from run suite_spec') WHERE id=?"
                " AND created_at > ?", (svid, r["started_at"]))
    con.execute("UPDATE run SET suite_version_id=? WHERE id=?", (svid, r["id"]))
con.commit()
print(f"{len(runs)} runs linked to suite versions;",
      con.execute("SELECT COUNT(*) FROM suite_version").fetchone()[0], "suite versions")
