"""Runs and studies record which evalkit code made them, including uncommitted changes."""
import subprocess

from evalkit import migrations
from evalkit.code_state import code_state


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def repo(tmp_path):
    root = tmp_path / "evalkit-checkout"
    (root / "evalkit").mkdir(parents=True)
    (root / "evalkit" / "runner.py").write_text("x = 1\n")
    (root / "README.md").write_text("docs\n")
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "first")
    return root


def test_a_clean_checkout_is_not_dirty(tmp_path):
    s = code_state(repo(tmp_path))
    assert s["commit"] and s["dirty"] == 0 and s["diff_sha"] is None


def test_a_changed_code_file_makes_it_dirty(tmp_path):
    root = repo(tmp_path)
    (root / "evalkit" / "runner.py").write_text("x = 2\n")
    s = code_state(root)
    assert s["dirty"] == 1 and len(s["diff_sha"]) == 64


def test_an_untracked_code_file_makes_it_dirty(tmp_path):
    root = repo(tmp_path)
    (root / "evalkit" / "support.py").write_text("y = 1\n")
    assert code_state(root)["dirty"] == 1


def test_the_same_changes_give_the_same_hash_and_other_changes_another(tmp_path):
    root = repo(tmp_path)
    (root / "evalkit" / "runner.py").write_text("x = 2\n")
    first = code_state(root)["diff_sha"]
    assert code_state(root)["diff_sha"] == first
    (root / "evalkit" / "runner.py").write_text("x = 3\n")
    assert code_state(root)["diff_sha"] != first


def test_docs_outside_the_code_do_not_count(tmp_path):
    root = repo(tmp_path)
    (root / "README.md").write_text("more docs\n")
    assert code_state(root)["dirty"] == 0


def test_outside_git_nothing_is_known(tmp_path):
    assert code_state(tmp_path) == {"commit": None, "dirty": None, "diff_sha": None}


def test_run_and_study_tables_have_the_columns(tmp_path):
    con = migrations.migrated(tmp_path / "e.sqlite")
    for table in ("run", "explore_run"):
        cols = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
        assert {"evalkit_dirty", "evalkit_diff_sha"} <= cols
    assert "evalkit_dirty" in {r[1] for r in con.execute("PRAGMA table_info(fact_run)")}
