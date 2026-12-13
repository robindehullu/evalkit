#!/usr/bin/env python3
"""Round 1 grader self-test: reference solutions pass and a stub fails every coding task; each instruction
check accepts h2h's known-good example and rejects a bad one. Run after editing tasks/round1."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evalkit import db  # noqa: E402
from evalkit.graders import checkfn, pycode  # noqa: E402

con = db.connect(ROOT / "data" / "evalkit.sqlite")
bad = 0
for tv in con.execute("SELECT * FROM task_version WHERE is_current=1 AND task_id LIKE 'r1_%' ORDER BY task_id"):
    g = json.loads(tv["spec"])["grader"]
    files = json.loads(tv["files"])
    if g["type"] == "python_tests":
        ok = pycode.python_tests({"content": "```python\n" + files["reference.py"] + "```"}, tv, g, None)[1]
        stub = pycode.python_tests({"content": "```python\ndef _x(): pass\n```"}, tv, g, None)[1]
        print(f"{tv['task_id']:16} reference {ok}  stub {stub}")
        bad += (not ok) + stub
GOOD = {"r1_i_cap": "Athens\nBerlin\nLisbon\nParis\nVienna", "r1_i_json": '{"name":"a","age":3,"tags":["x","y","z"]}',
        "r1_i_ocean": "The sea is wide. It moves all day. It rises with the tide.", "r1_i_acro": "Waves\nAre\nVery\nEndless",
        "r1_i_twelve": " ".join("w" for _ in range(12)), "r1_i_dns": "dns maps names to addresses."}
for t, txt in GOOD.items():
    tv = con.execute("SELECT * FROM task_version WHERE is_current=1 AND task_id=?", (t,)).fetchone()
    g = json.loads(tv["spec"])["grader"]
    a = checkfn.check({"content": txt}, tv, g, None)[1]
    b = checkfn.check({"content": "Nope, NO"}, tv, g, None)[1]
    print(f"{t:16} good {a}  bad {b}")
    bad += (not a) + b
print("SELFTEST", "OK" if not bad else f"FAILED {bad}")
sys.exit(bool(bad))
