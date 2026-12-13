#!/usr/bin/env python3
"""Mark ok samples invalid whose stored request lacks the config's sampling keys (runner bug 2026-12-13,
fixed in the same commit as this script). Prints what it changes; --apply to write."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evalkit import db  # noqa: E402

con = db.connect(ROOT / "data" / "evalkit.sqlite")
hit = []
for s in con.execute("SELECT s.id, s.request, c.spec, c.name FROM sample s JOIN config c ON c.id=s.config_id "
                     "WHERE s.status='ok'"):
    want = json.loads(s["spec"]).get("sampling") or {}
    req = json.loads(s["request"])
    if want and any(k not in req for k in want):
        hit.append((s["id"], s["name"]))
print(f"{len(hit)} samples lack their config's sampling:", sorted({n for _, n in hit}))
if "--apply" in sys.argv:
    con.executemany("UPDATE sample SET status='invalid', error=? WHERE id=?",
                    [("request lacked the config's sampling params (runner bug, fixed 2026-12-13)", i) for i, _ in hit])
    con.commit()
    print("marked invalid")
