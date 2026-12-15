#!/usr/bin/env python3
"""Round 1 grader self-test: reference solutions pass and a stub fails every coding task; each instruction
check accepts h2h's known-good example and rejects a bad one. Run after editing core-skills tasks.
Reads the task folders, not the database."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evalkit import suites, tasks  # noqa: E402
from evalkit.db import jdump  # noqa: E402
from evalkit.graders import checkfn, pycode  # noqa: E402

defs, all_tasks = suites.load_all(ROOT), tasks.discover(ROOT)
core = {tid for s in suites.parts("core-skills", defs, all_tasks) for tid in s["task_ids"]}
TV = {t["task_id"]: {"task_id": t["task_id"], "spec": jdump(t["spec"]), "files": jdump(t["files"])}
      for t in all_tasks if t["task_id"] in core}
bad = 0
for tv in (TV[t] for t in sorted(TV)):
    g = json.loads(tv["spec"])["grader"]
    files = json.loads(tv["files"])
    if g["type"] == "python_tests":
        ok = pycode.python_tests({"content": "```python\n" + files["reference.py"] + "```"}, tv, g, None)[1]
        stub = pycode.python_tests({"content": "```python\ndef _x(): pass\n```"}, tv, g, None)[1]
        print(f"{tv['task_id']:16} reference {ok}  stub {stub}")
        bad += (not ok) + stub
GOOD = {"instructions.five_capitals_alphabetical": "Athens\nBerlin\nLisbon\nParis\nVienna", "instructions.json_exact_keys": '{"name":"a","age":3,"tags":["x","y","z"]}',
        "instructions.ocean_three_sentences_no_z": "The sea is wide. It moves all day. It rises with the tide.", "instructions.acrostic_poem_wave": "Waves\nAre\nVery\nEndless",
        "instructions.coffee_in_twelve_words": " ".join("w" for _ in range(12)), "instructions.dns_lowercase_no_commas": "dns maps names to addresses."}
for t, txt in GOOD.items():
    tv = TV[t]
    g = json.loads(tv["spec"])["grader"]
    a = checkfn.check({"content": txt}, tv, g, None)[1]
    b = checkfn.check({"content": "Nope, NO"}, tv, g, None)[1]
    print(f"{t:16} good {a}  bad {b}")
    bad += (not a) + b
print("SELFTEST", "OK" if not bad else f"FAILED {bad}")
sys.exit(bool(bad))
