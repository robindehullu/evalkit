"""Task versions: one version per question as the model sees it, and deleted tasks stop being current."""
import json
import shutil

import yaml

from evalkit import catalog, db, migrations, tasks

SUFFIX = tasks.ANSWER_SUFFIX


def write_task(root, tid, **spec):
    cat, subj = tid.split(".")
    folder = root / "tasks" / cat / subj
    folder.mkdir(parents=True)
    (folder / "task.yaml").write_text(yaml.safe_dump({"id": tid, "grader": {"type": "exact"}, "expected": 1, **spec},
                                                     sort_keys=False))
    return folder


def test_answer_line_written_in_prompt_or_asked_by_answer_format_is_one_version(tmp_path):
    a = tasks.load_folder(write_task(tmp_path / "a", "math.q", prompt="How many?" + SUFFIX), tmp_path / "a")
    b = tasks.load_folder(write_task(tmp_path / "b", "math.q", prompt="How many?", answer_format="answer_line"),
                          tmp_path / "b")
    assert a["prompt"] == b["prompt"]
    assert a["hash"] == b["hash"]


def test_prompt_in_a_file_or_inline_is_one_version(tmp_path):
    a = tasks.load_folder(write_task(tmp_path / "a", "math.q", prompt="How many?"), tmp_path / "a")
    folder = write_task(tmp_path / "b", "math.q", prompt_file="prompt.md")
    (folder / "prompt.md").write_text("How many?")
    b = tasks.load_folder(folder, tmp_path / "b")
    assert a["hash"] == b["hash"]


def test_names_labels_and_grader_settings_keep_the_version(tmp_path):
    a = tasks.load_folder(write_task(tmp_path / "a", "math.q", prompt="How many?"), tmp_path / "a")
    b = tasks.load_folder(write_task(tmp_path / "b", "math.q", prompt="How many?", title="Other title",
                                     labels=["math", "counting"], difficulty="hard", aka="old_name",
                                     grader={"type": "exact", "field": "answer"}), tmp_path / "b")
    assert a["hash"] == b["hash"]


def test_a_different_question_is_a_new_version(tmp_path):
    a = tasks.load_folder(write_task(tmp_path / "a", "math.q", prompt="How many?"), tmp_path / "a")
    b = tasks.load_folder(write_task(tmp_path / "b", "math.q", prompt="How many, exactly?"), tmp_path / "b")
    c = tasks.load_folder(write_task(tmp_path / "c", "math.q", prompt="How many?", expected=3), tmp_path / "c")
    assert len({a["hash"], b["hash"], c["hash"]}) == 3


def test_sync_retires_a_deleted_task(tmp_path):
    write_task(tmp_path, "math.kept", prompt="Kept?")
    gone = write_task(tmp_path, "math.gone", prompt="Gone?")
    con = migrations.migrated(tmp_path / "data" / "evalkit.sqlite")
    tasks.sync(con, tmp_path); catalog.sync_tasks(con, tmp_path, tasks.discover(tmp_path))
    shutil.rmtree(gone)
    tasks.sync(con, tmp_path); catalog.sync_tasks(con, tmp_path, tasks.discover(tmp_path))
    cur = dict(con.execute("SELECT task_id, MAX(is_current) FROM task_version GROUP BY task_id").fetchall())
    assert cur == {"math.kept": 1, "math.gone": 0}
    task = dict(con.execute("SELECT id, current_version_id FROM task").fetchall())
    assert task["math.gone"] is None and task["math.kept"] is not None


def test_rehash_moves_stored_versions_to_the_current_rule(tmp_path):
    con = migrations.migrated(tmp_path / "evalkit.sqlite")
    files = {"task.yaml": yaml.safe_dump({"id": "math.q", "grader": {"type": "exact"}, "prompt": "How many?" + SUFFIX})}
    con.execute("INSERT INTO task_version(task_id, version, hash, path, labels, spec, prompt, files, created_at)"
                " VALUES ('math.q', 1, 'old-rule', 'tasks/math/q', '[]', '{}', '', ?, 0)", (json.dumps(files),))
    con.execute("DELETE FROM meta WHERE key LIKE 'hash_rules_%'")
    con.execute("UPDATE meta SET value = '4' WHERE key = 'schema_version'")   # as the database was before schema 5
    con.commit()
    migrations.migrate(con, log=lambda *a: None)
    (h,) = con.execute("SELECT hash FROM task_version").fetchone()
    assert h == tasks.content_hash(files)
