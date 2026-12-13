"""Task folders -> versioned rows in task_version.

A task is a folder containing task.yaml (and any extra files: golden.py, tests.py, fixtures).
The version hash covers every file in the folder, so editing a test, the golden script or the
prompt all create a new version. Naming metadata (id, title, labels, difficulty, description, aka) is left out
of the hash: renaming or relabelling a task keeps its version and all its results (see NAMING.md).
"""
import json
import subprocess
import sys
import time
from pathlib import Path

import yaml

from .db import jdump, sha

ANSWER_SUFFIX = ("\n\nThink it through, then end your reply with a final line in exactly this form:\n"
                 "ANSWER: <value>")
SKIP = {"__pycache__", ".pytest_cache"}
META = ("id", "title", "labels", "difficulty", "description", "aka")
# Only the grader's type is part of the task version: how answers are graded does not change them. Editing a grader's
# settings (a rubric, a pass bar) keeps the task version and its answers; the grader's own version changes, so the
# grades go stale. (The type stays so two tasks with one prompt but different kinds of grading stay apart.)


def _hashed_spec(spec: dict) -> dict:
    out = {k: v for k, v in spec.items() if k not in META}
    if "grader" in out:
        g = out["grader"]
        out["grader"] = [x.get("type") for x in (g if isinstance(g, list) else [g])]
    return out


def content_hash(files: dict) -> str:
    """Hash of a task's content: all files, with task.yaml reduced to what shapes the answers (no names, only the grader types)."""
    f = dict(files)
    if "task.yaml" in f:
        spec = yaml.safe_load(f["task.yaml"]) or {}
        f["task.yaml"] = jdump(_hashed_spec(spec))
    return sha(jdump(f))
REQUIRED = ("id", "grader")


class TaskError(Exception):
    pass


def _files(folder: Path) -> dict:
    out = {}
    for p in sorted(folder.rglob("*")):
        if p.is_file() and not (set(p.relative_to(folder).parts) & SKIP) and p.suffix != ".pyc":
            raw = p.read_bytes()
            try:
                out[str(p.relative_to(folder))] = raw.decode("utf-8")
            except UnicodeDecodeError:   # images and other binaries: stored as base64 so the version hash covers them
                import base64
                out[str(p.relative_to(folder))] = "base64:" + base64.b64encode(raw).decode()
    return out


def _golden(folder: Path, spec: dict):
    if "golden" in spec:
        return spec["golden"]
    script = spec.get("golden_script")
    if not script:
        return None
    # Run in a clean interpreter; the script prints the golden value as JSON on stdout.
    r = subprocess.run([sys.executable, "-I", script], cwd=folder, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise TaskError(f"{folder}: golden_script failed: {r.stderr.strip()[-500:]}")
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as e:
        raise TaskError(f"{folder}: golden_script must print JSON on its last line ({e})")


def load_folder(folder: Path, root: Path) -> dict:
    spec = yaml.safe_load((folder / "task.yaml").read_text())
    for k in REQUIRED:
        if k not in spec:
            raise TaskError(f"{folder}/task.yaml: missing '{k}'")
    if "prompt" in spec:
        prompt = spec["prompt"]
    elif "prompt_file" in spec:
        prompt = (folder / spec["prompt_file"]).read_text()
    else:
        raise TaskError(f"{folder}/task.yaml: needs 'prompt' or 'prompt_file'")
    if spec.get("answer_format") == "answer_line":
        prompt = prompt.rstrip() + ANSWER_SUFFIX
    files = _files(folder)
    if spec.get("harness"):   # code shared by several tasks (harnesses/...): part of each task's version
        for pat in spec["harness"].get("files", []):
            hits = sorted(root.glob(pat))
            if not hits:
                raise TaskError(f"{folder}/task.yaml: harness file pattern {pat} matches nothing")
            for p in hits:
                files["harness:" + str(p.relative_to(root))] = p.read_text()
    return {
        "task_id": spec["id"], "path": str(folder.relative_to(root)), "title": spec.get("title"),
        "labels": sorted(spec.get("labels", [])), "difficulty": spec.get("difficulty"),
        "spec": spec, "prompt": prompt, "system": spec.get("system"), "files": files,
        "hash": content_hash(files), "folder": folder,
    }


def discover(root: Path) -> list[dict]:
    tasks, seen = [], {}
    for f in sorted((root / "tasks").rglob("task.yaml")):
        t = load_folder(f.parent, root)
        if t["task_id"] in seen:
            raise TaskError(f"duplicate task id {t['task_id']}: {seen[t['task_id']]} and {t['path']}")
        seen[t["task_id"]] = t["path"]
        tasks.append(t)
    return tasks


def sync(con, root: Path) -> dict:
    """Register new task versions. Returns {task_id: task_version_id} of the current versions."""
    current, new, renamed = {}, [], []
    for t in discover(root):
        row = con.execute("SELECT id, task_id FROM task_version WHERE hash=?", (t["hash"],)).fetchone()
        if row:
            tv_id = row["id"]
            if row["task_id"] != t["task_id"]:   # same content under a new id: a rename, history moves along
                if con.execute("SELECT 1 FROM task_version WHERE task_id=?", (t["task_id"],)).fetchone():
                    raise TaskError(f"cannot rename {row['task_id']} to {t['task_id']}: that id already has versions")
                con.execute("UPDATE task_version SET task_id=? WHERE task_id=?", (t["task_id"], row["task_id"]))
                renamed.append(f"{row['task_id']} -> {t['task_id']}")
            # naming metadata is not part of the version: refresh it in place
            con.execute("UPDATE task_version SET path=?, title=?, labels=?, difficulty=?, spec=? WHERE id=?",
                        (t["path"], t["title"], jdump(t["labels"]), t["difficulty"], jdump(t["spec"]), tv_id))
        else:
            golden = _golden(t["folder"], t["spec"])
            ver = con.execute("SELECT COALESCE(MAX(version),0)+1 FROM task_version WHERE task_id=?",
                              (t["task_id"],)).fetchone()[0]
            cur = con.execute(
                "INSERT INTO task_version(task_id, version, hash, path, title, labels, difficulty, spec, prompt,"
                " system, golden, files, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (t["task_id"], ver, t["hash"], t["path"], t["title"], jdump(t["labels"]), t["difficulty"],
                 jdump(t["spec"]), t["prompt"], t["system"], jdump(golden), jdump(t["files"]), time.time()))
            tv_id = cur.lastrowid
            new.append(f"{t['task_id']} v{ver}")
        con.execute("UPDATE task_version SET is_current = (id = ?) WHERE task_id = ?", (tv_id, t["task_id"]))
        current[t["task_id"]] = tv_id
    con.commit()
    if renamed:
        print("renamed:", ", ".join(renamed))
    if new:
        print("new task versions:", ", ".join(new))
    return current
