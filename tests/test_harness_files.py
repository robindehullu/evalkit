"""What a harness is (harness.yaml, its settings, its part of a task's version), and changes that keep a version."""
import shutil
from pathlib import Path

import pytest
import yaml

from conftest import new_db
from evalkit import harness, specs, tasks

ROOT = Path(__file__).resolve().parent.parent
NAMES = harness.names(ROOT)


@pytest.mark.parametrize("name", NAMES)
def test_every_harness_says_what_it_is_and_can_run(name):
    assert harness.load(ROOT, name)["description"]
    assert callable(harness.module(ROOT, name).run)


@pytest.mark.parametrize("name", NAMES)
def test_a_harness_names_every_shared_file_it_loads(name):
    """Else a change to that file would change its tasks without making new versions of them."""
    folder = ROOT / "harnesses"
    named, todo, seen = set(harness.load(ROOT, name)["files"]), [folder / name / "harness.py"], set()
    while todo:
        path = todo.pop()
        text = path.read_text()
        for line in text.splitlines():
            if line.startswith("from . import ") and path.parent.name == name:
                continue   # a file of the harness's own folder, which its version holds anyway
            if line.startswith(("from ..shared import ", "from . import ")):
                found = [folder / "shared" / f"{n.strip()}.py" for n in line.split(" import ")[1].split(",")]
            elif line.startswith("from ..shared."):
                found = [folder / "shared" / f"{line.split()[1].rsplit('.', 1)[1]}.py"]
            elif line.startswith("from evalkit"):
                found = [ROOT / (line.split()[1].replace(".", "/") + ".py")]
            else:
                continue
            todo += [p for p in found if p not in seen and "harnesses" in p.parts]
            seen |= set(found)
    assert named == {str(p.relative_to(ROOT)) for p in seen}


def test_an_unknown_harness_or_setting_is_refused():
    with pytest.raises(specs.SpecError, match="there are: .*project_agent"):
        harness.load(ROOT, "h2h2")
    with pytest.raises(specs.SpecError, match="no setting turns; it has compact"):
        harness.settings(ROOT, {"name": "project_agent", "settings": {"turns": 3}})


def test_settings_come_from_the_suite_then_the_task_then_the_harness():
    spec = {"name": "project_agent", "settings": {"reply_tokens": 80}}
    assert harness.settings(ROOT, spec)["reply_tokens"] == 80
    assert harness.settings(ROOT, spec, {"reply_tokens": 2})["reply_tokens"] == 2
    assert harness.settings(ROOT, {"name": "project_agent"})["reply_tokens"] is None


# ---------- keeping a version ----------

def repo(tmp_path):
    """A root with one harness task, which has a stored version."""
    (tmp_path / "tasks").mkdir()
    shutil.copytree(ROOT / "harnesses", tmp_path / "harnesses", ignore=shutil.ignore_patterns("__pycache__", "sites"))
    shutil.copytree(ROOT / "tasks/long_context/contract_recall_1000_clauses",
                    tmp_path / "tasks/long_context/contract_recall_1000_clauses")
    con = new_db(tmp_path / "evalkit.sqlite")
    (version,) = tasks.sync(con, tmp_path).values()
    return con, version, tasks.discover(tmp_path)[0]["hash"]


def change(root):
    path = root / "harnesses/document_recall/harness.py"
    path.write_text(path.read_text() + "\n# another comment\n")
    return tasks.discover(root)[0]["hash"]


def keep(root, was, now, task="long_context.contract_recall_1000_clauses"):
    (root / "tasks/kept_versions.yaml").write_text(yaml.safe_dump(
        [{"reason": "only a comment", "versions": [{"task": task, "was": was, "now": now}]}]))


def test_a_changed_harness_makes_a_new_version(tmp_path):
    con, version, was = repo(tmp_path)
    assert change(tmp_path) != was
    assert list(tasks.sync(con, tmp_path).values()) != [version]


def test_a_change_declared_to_keep_the_version_keeps_it(tmp_path):
    con, version, was = repo(tmp_path)
    now = change(tmp_path)
    keep(tmp_path, was, now)
    assert list(tasks.sync(con, tmp_path).values()) == [version]
    assert [tuple(r) for r in con.execute("SELECT id, hash, is_current FROM task_version")] == [(version, was, 1)]
    change(tmp_path)   # the next change is not covered by it
    assert list(tasks.sync(con, tmp_path).values()) != [version]


def test_a_declaration_for_another_task_keeps_nothing(tmp_path):
    con, version, was = repo(tmp_path)
    keep(tmp_path, was, change(tmp_path), task="math.other")
    assert list(tasks.sync(con, tmp_path).values()) != [version]


def test_a_declaration_needs_a_reason():
    assert specs.check_kept_versions([{"versions": [{"task": "math.q", "was": "a" * 64, "now": "b" * 64}]}])
