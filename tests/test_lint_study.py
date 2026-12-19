"""Recon bugs #6 and #11: the queue's estimate for a planned study, and an unknown grader type."""
import yaml

from evalkit import explore, lint
from tests.test_lint import repo

CATALOGUE = {
    "options": {
        "a": {"kind": "data", "levels": {"x": {"add": ["--a"]}, "y": {"add": ["--b"]}, "z": {"add": ["--c"]}}},
        "b": {"kind": "numerics", "levels": {"2g": {"set": {"--moe-cache-mib": "2048"}},
                                           "4g": {"set": {"--moe-cache-mib": "4096"}}}},
        "w": {"kind": "weights", "levels": {"q8": {"add": ["--w"]}}},   # only when a study lists it
        "c": {"kind": "capability", "levels": {"short": {"settings": {"context": 4096}}}},
    }}


CFGS = {"base": {"engine": "llama-server"}}


def study_root(tmp_path, consider):
    (tmp_path / "explore" / "options").mkdir(parents=True)
    (tmp_path / "explore" / "options" / "llama-server.yaml").write_text(yaml.safe_dump(CATALOGUE))
    study = {"groups": {"g": {"base": "base"}, "h": {"base": "base"}}, "consider": consider, "rounds": 2}
    return tmp_path, study


def test_consider_all_counts_the_options_it_stands_for_not_the_letters_of_the_word(tmp_path):
    root, study = study_root(tmp_path, "all")
    # per group: the reference, 3 levels of a, 2 levels of b (weights and capability options are not in "all"),
    # and the few combinations of stage 2; 2 groups, 2 rounds
    assert explore.estimate_starts(study, CFGS, root) == (1 + 3 + 2 + explore.STAGE2_ESTIMATE) * 2 * 2


def test_a_listed_option_counts_its_levels(tmp_path):
    root, study = study_root(tmp_path, ["a", "w"])
    assert explore.estimate_starts(study, CFGS, root) == (1 + 3 + 1 + explore.STAGE2_ESTIMATE) * 2 * 2


def test_an_unknown_grader_is_a_lint_error(tmp_path):
    root = repo(tmp_path, [{"id": "math.a", "prompt": "A?", "grader": {"type": "no_such_grader"}}], ["math.a"])
    assert any("math.a" in e and "no_such_grader" in e for e in lint.check(root))
