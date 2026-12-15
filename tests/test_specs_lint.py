"""`evalkit lint` checks all four kinds of file against their schema: a bad task, suite, config and study each fail."""
import shutil
from pathlib import Path

import yaml

from evalkit import lint
from tests.test_lint import repo

ROOT = Path(__file__).resolve().parent.parent
CONFIG = {"description": "d", "endpoint": {"type": "llama-server", "binary": "/x/llama-server", "model": "/x/m.gguf"}}
STUDY = {"description": "d", "groups": {"g": {"base": "base"}}, "axes": {"cache": {"none": {"remove": ["--moe-cache-mib"]}}}}


def put(root, rel, data):
    f = root / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(yaml.safe_dump(data))


def clean(tmp_path):
    root = repo(tmp_path, [{"id": "math.a", "prompt": "A?"}], ["math.a"])
    put(root, "configs/base.yaml", CONFIG)
    put(root, "explore/study.yaml", STUDY)
    assert lint.check(root) == []
    return root


def test_a_bad_task_fails_lint(tmp_path):
    root = clean(tmp_path)
    put(root, "tasks/math/a/task.yaml", {"id": "math.a", "title": "A question", "labels": ["math"], "prompt": "A?",
                                         "grader": {"type": "exact", "feild": "answer"}})
    assert any("task math.a" in e and "unknown key `feild`" in e for e in lint.check(root))


def test_a_bad_suite_fails_lint(tmp_path):
    root = clean(tmp_path)
    put(root, "suites/core-math.yaml", {"description": "d", "tasks": ["math.a"], "reps": "two"})
    assert any("suite core-math" in e and "reps" in e for e in lint.check(root))


def test_a_bad_collection_fails_lint(tmp_path):
    root = clean(tmp_path)
    put(root, "suites/everything.yaml", {"description": "d", "collection": ["core-math"], "reps": 2})
    assert any("suite everything" in e and "unknown key `reps`" in e for e in lint.check(root))


def test_a_bad_config_fails_lint(tmp_path):
    root = clean(tmp_path)
    put(root, "configs/base.yaml", {**CONFIG, "endpoint": {**CONFIG["endpoint"], "args": ["--flash-attn", False]}})
    assert any("configs/base.yaml" in e and "args[1]" in e for e in lint.check(root))


def test_every_bad_config_is_listed(tmp_path):
    root = clean(tmp_path)
    put(root, "configs/one.yaml", {**CONFIG, "servce": "x"})
    put(root, "configs/two.yaml", {"description": "d"})
    errs = lint.check(root)
    assert any("configs/one.yaml" in e for e in errs) and any("configs/two.yaml" in e for e in errs)


def test_a_bad_study_fails_lint(tmp_path):
    root = clean(tmp_path)
    put(root, "explore/study.yaml", {**STUDY, "rouns": 2})
    assert any("study study" in e and "unknown key `rouns`" in e for e in lint.check(root))


def test_a_study_whose_base_config_is_missing_fails_lint(tmp_path):
    root = clean(tmp_path)
    put(root, "explore/study.yaml", {**STUDY, "groups": {"g": {"base": "nope"}}})
    assert any("base config 'nope' does not exist" in e for e in lint.check(root))


def test_a_planned_study_is_checked_against_the_option_catalogue(tmp_path):
    root = clean(tmp_path)
    (root / "explore" / "options").mkdir()
    shutil.copy(ROOT / "explore" / "options" / "llama-server.yaml", root / "explore" / "options" / "llama-server.yaml")
    put(root, "explore/planned.yaml", {"description": "d", "groups": {"g": {"base": "base"}}, "consider": ["kv_q8"]})
    assert lint.check(root) == []
    put(root, "explore/planned.yaml", {"description": "d", "groups": {"g": {"base": "base"}}, "consider": ["kv_q9"]})
    assert any("option `kv_q9` is not in the options catalogue" in e for e in lint.check(root))


def test_a_condition_with_an_unknown_name_in_the_option_catalogue_fails_lint(tmp_path):
    root = clean(tmp_path)
    cat = yaml.safe_load((ROOT / "explore" / "options" / "llama-server.yaml").read_text())
    cat["options"]["kv_q8"]["when"] = "spil_mib > 0"
    put(root, "explore/options/llama-server.yaml", cat)
    assert any("kv_q8" in e and "unknown name `spil_mib`" in e for e in lint.check(root))


def test_a_contains_grader_that_lists_nothing_fails_lint_in_a_list_of_graders(tmp_path):
    root = repo(tmp_path, [{"id": "math.a", "prompt": "A?",
                            "grader": [{"type": "exact"}, {"type": "contains", "all": []}]}], ["math.a"])
    assert any("grader[1]" in e for e in lint.check(root))
