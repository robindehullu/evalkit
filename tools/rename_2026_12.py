"""One-off: apply the 2026-12-13 rename (tools/names_2026_12.py) to task folders, suites, configs and the database.
Run from the repo root on the desktop: .venv/bin/python tools/rename_2026_12.py [--apply]. Without --apply: dry run."""
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from evalkit import db, suites, tasks  # noqa: E402
from names_2026_12 import CONFIGS, GRADERS, SET_LABEL, SUITES, TASKS  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
APPLY = "--apply" in sys.argv
OLD_LABELS = {"round1", "perf", "reasoning", "coding", "writing", "knowledge", "honesty", "instructions", "vision"}


def sh(*a):
    print("  $", " ".join(a))
    if APPLY:
        subprocess.run(a, check=True, cwd=ROOT)


def set_label(old):
    return next((v for k, v in SET_LABEL.items() if old.startswith(k)), "quality")


def main():
    before = {n: (s["task_ids"], s["params_hash"]) for n, s in
              ((n, suites.resolve(n, suites.load_all(ROOT), tasks.discover(ROOT))) for n in SUITES)}
    # tasks
    for f in sorted((ROOT / "tasks").rglob("task.yaml")):
        spec = yaml.safe_load(f.read_text())
        old = spec["id"]
        if old not in TASKS:
            continue
        new, title = TASKS[old]
        cat, subj = new.split(".", 1)
        extra = sorted(set(spec.get("labels", [])) - OLD_LABELS)
        spec.update(id=new, title=title, aka=old, labels=sorted({cat, set_label(old), *extra}))
        dest = ROOT / "tasks" / cat / subj
        print(f"task {old} -> {new}  ({f.parent.relative_to(ROOT)} -> {dest.relative_to(ROOT)})")
        if APPLY:
            f.write_text(yaml.safe_dump(spec, sort_keys=False, allow_unicode=True, width=110))
            dest.parent.mkdir(parents=True, exist_ok=True)
        sh("git", "mv", str(f.parent.relative_to(ROOT)), str(dest.relative_to(ROOT)))
    # suites
    sel = {
        "pipeline-check": {"select": {"ids": [TASKS["r_div"][0], TASKS["c_iso_duration"][0], TASKS["w_fridge"][0]]}},
        "quality-easy": {"include": ["pipeline-check"], "select": {"difficulty": ["easy"], "labels_any": ["quality"]}},
        "quality-all": {"include": ["quality-easy"], "select": {"labels_any": ["quality"]}},
        "speed-memory": {"select": {"labels_any": ["speed"]}},
        "core-skills": {"select": {"labels_any": ["core-skills"]}},
        "core-skills-text": {"include": ["core-skills"], "exclude": {"labels_any": ["vision"]}},
    }
    for old, (new, desc) in SUITES.items():
        s = yaml.safe_load((ROOT / "suites" / f"{old}.yaml").read_text())
        s = {"description": desc, "aka": old, **sel[new], "reps": s["reps"], "params": s["params"]}
        print(f"suite {old} -> {new}")
        if APPLY:
            (ROOT / "suites" / f"{old}.yaml").write_text(yaml.safe_dump(s, sort_keys=False, width=110))
        sh("git", "mv", f"suites/{old}.yaml", f"suites/{new}.yaml")
    # configs
    for old, (new, _) in CONFIGS.items():
        if (ROOT / "configs" / f"{old}.yaml").exists():
            print(f"config {old} -> {new}")
            sh("git", "mv", f"configs/{old}.yaml", f"configs/{new}.yaml")
    if not APPLY:
        print("dry run; pass --apply")
        return
    # database: names only; samples, grades and versions are untouched
    con = db.connect(ROOT / "data" / "evalkit.sqlite")
    for old, (new, _) in CONFIGS.items():
        con.execute("UPDATE config SET name=? WHERE name=?", (new, old))
    for old, (new, _) in SUITES.items():
        con.execute("UPDATE run SET suite=? WHERE suite=?", (new, old))
    for old, new in GRADERS.items():
        con.execute("UPDATE grade SET grader=? WHERE grader=?", (new, old))
    con.commit()
    tasks.sync(con, ROOT)   # same content under new ids: moves every version and its samples along
    after = {n: (s["task_ids"], s["params_hash"]) for n, s in
             ((n, suites.resolve(n, suites.load_all(ROOT), tasks.discover(ROOT))) for n in SUITES.values() for n in [n[0]])}
    for old, (new, _) in SUITES.items():
        ids_old, ph_old = before[old]
        ids_new, ph_new = after[new]
        same = sorted(TASKS[t][0] for t in ids_old) == sorted(ids_new) and ph_old == ph_new
        print(f"suite {new}: {len(ids_new)} tasks, params {ph_new}", "same as before" if same else "CHANGED")
    left = con.execute("SELECT DISTINCT task_id FROM task_version WHERE task_id NOT LIKE '%.%'").fetchall()
    print("task ids not renamed in the database:", [r[0] for r in left] or "none")


main()
