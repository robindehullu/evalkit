"""Task folders -> versioned rows in task_version.

A task is one question: a folder containing task.yaml (and any extra files: expected.py, tests.py, fixtures).
Suites list the tasks they run; a task says nothing about the suites it is in.

The version hash covers the prompt as the model receives it and every other file in the folder, so editing a test,
the expected-answer script or the question creates a new version. How the prompt is written down is not part of it:
inline or in prompt_file, with the ANSWER line spelled out or asked for by `answer_format: answer_line` (and the rules
for code by `answer_format: python_block`, written from what the grader refuses). The turns
before it (`conversation`) are part of the version. Naming
metadata (id, title, labels, difficulty, description) and `language` (which models are asked it: evalkit/support.py) are
left out too: renaming or relabelling a task keeps its version and all its results (see NAMING.md). Nor is the name of the key that holds the answer key: `expected`
(automatic graders) and `reference` (the judge) hash as the one key `golden` they replaced (HASHED_AS). A task whose
folder is deleted is retired: none of its versions is current.

Two ways to read the folders: index() reads only each task.yaml (id, title, labels, the spec), for what needs to know
which tasks exist (suites, lists, reports); discover() reads every file, renders the prompt and hashes it, for
`evalkit sync` and lint. Both check task.yaml against its schema (specs.check_task). A run reads its prompts from the
task versions in the database.
"""
import json
import time
from pathlib import Path

import yaml

from . import specs
from .db import jdump, sha
from .paths import PACKAGE

ANSWER_SUFFIX = ("\n\nThink it through, then end your reply with a final line in exactly this form:\n"
                 "ANSWER: <value>")
SKIP = {"__pycache__", ".pytest_cache"}
KEPT = "kept_versions.yaml"   # in tasks/: the changes that kept a task's answers
META = ("id", "title", "labels", "difficulty", "description", "language")
# Only the grader's type is part of the task version: how answers are graded does not change them. Editing a grader's
# settings (a rubric, a pass bar) keeps the task version and its answers; the grader's own version changes, so the
# grades go stale. (The type stays so two tasks with one prompt but different kinds of grading stay apart.)


PROMPT_KEYS = ("prompt", "prompt_file", "answer_format")   # replaced by the rendered prompt in the hash
# The answer key under the name it is hashed by. Until schema 8 one key, `golden`, held both what an automatic grader
# compares an answer against and the prose the judge is shown; hashing the keys that replaced it under that name keeps
# every task version. A task with both `expected` and `reference` (no such task had a golden) hashes `reference` as
# itself.
HASHED_AS = {"expected": "golden", "reference": "golden"}


class TaskError(Exception):
    pass


def render_prompt(spec: dict, read) -> str:
    """The prompt as the model receives it. read(name) returns the text of a file in the task folder."""
    if "prompt" in spec:
        prompt = spec["prompt"]
    elif "prompt_file" in spec:
        prompt = read(spec["prompt_file"])
    else:
        raise TaskError("task.yaml needs 'prompt' or 'prompt_file'")
    if spec.get("answer_format") == "answer_line":
        prompt = prompt.rstrip() + ANSWER_SUFFIX
    elif spec.get("answer_format") == "python_block":
        from .graders.pyrules import ONE_BLOCK, rules   # the graders import this module
        g = spec["grader"]
        g = next((x for x in (g if isinstance(g, list) else [g]) if x.get("type") == "python_tests"), {})
        prompt = prompt.rstrip() + f"\n\n{rules(files='open' in g.get('allow_names', ()))} {ONE_BLOCK}"
    return prompt


def turns(spec: dict) -> list[dict]:
    """The chat messages before the prompt: the task's `conversation`, [] when it has none."""
    return [{"role": t["role"], "content": t["text"]} for t in spec.get("conversation") or []]


def asked(tv) -> str:
    """Everything a task version asks, as text for a reader: its prompt, after the turns before it when it has any."""
    before = turns(json.loads(tv["spec"]))
    if not before:
        return tv["prompt"]
    return "\n\n".join(f"[{m['role']}]\n{m['content'].strip()}"
                       for m in [*before, {"role": "user", "content": tv["prompt"]}])


def _hashed_spec(spec: dict) -> dict:
    out = {}
    for k, v in spec.items():
        if k in META + PROMPT_KEYS:
            continue
        out[k if k == "reference" and "expected" in spec else HASHED_AS.get(k, k)] = v
    if "grader" in out:
        g = out["grader"]
        out["grader"] = [x.get("type") for x in (g if isinstance(g, list) else [g])]
    return out


def content_hash(files: dict) -> str:
    """Hash of a task's content: the rendered prompt, task.yaml reduced to what shapes the answers (no names, only
    the grader types) and every other file."""
    f = dict(files)
    if "task.yaml" in f:
        spec = yaml.safe_load(f["task.yaml"]) or {}
        hashed = _hashed_spec(spec)
        if "prompt" in spec or spec.get("prompt_file") in f:
            hashed["prompt"] = render_prompt(spec, f.__getitem__)
            f.pop(spec.get("prompt_file"), None)
        f["task.yaml"] = jdump(hashed)
    return sha(jdump(f))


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


def _expected(folder: Path, spec: dict):
    """What the task's automatic graders compare an answer against: `expected`."""
    return spec.get("expected")


def _json_or_null(v):
    return None if v is None else jdump(v)


def read_spec(folder: Path, root: Path, check=True) -> dict:
    """task.yaml of a task folder. check: against its schema (specs.check_task); SpecError lists every problem."""
    spec = yaml.safe_load((folder / "task.yaml").read_text())
    if check:
        specs.raise_if(specs.check_task(spec, f"{folder.relative_to(root)}/task.yaml"))
    return spec


def load_folder(folder: Path, root: Path, check=True) -> dict:
    spec = read_spec(folder, root, check)
    try:
        prompt = render_prompt(spec, lambda name: (folder / name).read_text())
    except TaskError as e:
        raise TaskError(f"{folder}/{e}") from None
    files = _files(folder)
    if spec.get("harness"):   # the harness's code is part of each of its tasks' versions
        from . import harness   # it reads tasks through this module
        files |= harness.files(root, spec["harness"])
    return {**_meta(spec, folder, root), "prompt": prompt, "system": spec.get("system"), "files": files,
            "hash": content_hash(files), "folder": folder}


def _meta(spec: dict, folder: Path, root: Path) -> dict:
    return {"task_id": spec["id"], "path": str(folder.relative_to(root)), "title": spec.get("title"),
            "labels": sorted(spec.get("labels", [])), "difficulty": spec.get("difficulty"), "spec": spec}


def _each(root: Path, read, check) -> list[dict]:
    """read(folder) for every task folder, in path order. Spec errors of all folders are collected into one
    SpecError, so one command lists every broken task.yaml; a repeated id is a TaskError."""
    tasks, seen, errs = [], {}, []
    for f in sorted((root / "tasks").rglob("task.yaml")):
        try:
            t = read(f.parent)
        except specs.SpecError as e:
            errs += str(e).splitlines()
            continue
        if t["task_id"] in seen:
            raise TaskError(f"duplicate task id {t['task_id']}: {seen[t['task_id']]} and {t['path']}")
        seen[t["task_id"]] = t["path"]
        tasks.append(t)
    specs.raise_if(errs)
    return tasks


def index(root: Path, check=True) -> list[dict]:
    """Every task's metadata (task_id, path, title, labels, difficulty, spec) from its task.yaml alone: no prompt
    files, images or harness files are read and nothing is hashed."""
    return _each(root, lambda folder: _meta(read_spec(folder, root, check), folder, root), check)


def discover(root: Path, check=True) -> list[dict]:
    """Every task in full: metadata, rendered prompt, files and version hash (for sync and lint), and `kept`: the
    hashes of older versions this content stands for (kept_versions)."""
    out, kept = _each(root, lambda folder: load_folder(folder, root, check), check), kept_versions(root)
    for t in out:
        t["kept"] = [k["was"] for k in kept if (k["task"], k["now"]) == (t["task_id"], t["hash"])]
    return out


def kept_versions(root: Path) -> list[dict]:
    """tasks/kept_versions.yaml: changes to a task's files that change neither what the model receives nor how an answer
    is graded, with the evidence. {task, was, now: version hashes}: content `now` keeps the version of content `was`,
    with its answers. The row keeps the files it was made with."""
    path = root / "tasks" / KEPT
    if not path.is_file():
        return []
    spec = yaml.safe_load(path.read_text())
    specs.raise_if(specs.check_kept_versions(spec, f"tasks/{KEPT}"))
    return [{**k, "reason": change["reason"]} for change in spec for k in change["versions"]]


def version_row(con, t: dict):
    """The task_version row (id, task_id) a task of discover() is: the one with its content, else the newest it keeps."""
    for hashes in ([t["hash"]], t.get("kept") or []):
        row = con.execute("SELECT id, task_id FROM task_version WHERE hash IN (SELECT value FROM json_each(?))"
                          " ORDER BY id DESC LIMIT 1", (jdump(hashes),)).fetchone()
        if row:
            return row
    return None


def sync(con, root: Path, all_tasks: list[dict] | None = None) -> dict:
    """Register new task versions (all_tasks: discover(root), when the caller has it already). Returns
    {task_id: task_version_id} of the current versions."""
    current, new, renamed = {}, [], []
    for t in all_tasks if all_tasks is not None else discover(root):
        row = version_row(con, t)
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
            ver = con.execute("SELECT COALESCE(MAX(version),0)+1 FROM task_version WHERE task_id=?",
                              (t["task_id"],)).fetchone()[0]
            # golden (the answer key of versions from before schema 8) is not written: expected and reference are
            cur = con.execute(
                "INSERT INTO task_version(task_id, version, hash, path, title, labels, difficulty, spec, prompt,"
                " system, expected, reference, files, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (t["task_id"], ver, t["hash"], t["path"], t["title"], jdump(t["labels"]), t["difficulty"],
                 jdump(t["spec"]), t["prompt"], t["system"], _json_or_null(_expected(t["folder"], t["spec"])),
                 _json_or_null(t["spec"].get("reference")), jdump(t["files"]), time.time()))
            tv_id = cur.lastrowid
            new.append(f"{t['task_id']} v{ver}")
        con.execute("UPDATE task_version SET is_current = (id = ?) WHERE task_id = ?", (tv_id, t["task_id"]))
        current[t["task_id"]] = tv_id
    marks = ",".join("?" * len(current))
    retired = [r[0] for r in con.execute(f"SELECT DISTINCT task_id FROM task_version WHERE is_current IS NOT 0"
                                         f" AND task_id NOT IN ({marks}) ORDER BY task_id", list(current))]
    con.executemany("UPDATE task_version SET is_current = 0 WHERE task_id = ?", [(t,) for t in retired])
    con.commit()
    if retired:
        print("retired (folder deleted):", ", ".join(retired))
    if renamed:
        print("renamed:", ", ".join(renamed))
    if new:
        print("new task versions:", ", ".join(new))
    return current


def current_versions(con) -> dict:
    """{task_id: task_version_id} of the current task versions, as the last sync left them."""
    return dict(con.execute("SELECT task_id, id FROM task_version WHERE is_current = 1").fetchall())
