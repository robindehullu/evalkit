"""Lint catches copied questions, tasks no suite uses, suite names as labels and ANSWER lines in prompts."""
import yaml

from evalkit import lint, tasks


def repo(tmp_path, task_specs, suite_tasks):
    for spec in task_specs:
        cat, subj = spec["id"].split(".")
        d = tmp_path / "tasks" / cat / subj
        d.mkdir(parents=True)
        (d / "task.yaml").write_text(yaml.safe_dump({"title": "A question", "labels": [cat], "grader": {"type": "exact"},
                                                     "expected": 1, **spec}))
    (tmp_path / "suites").mkdir()
    (tmp_path / "suites" / "core-math.yaml").write_text(yaml.safe_dump({"description": "d", "tasks": suite_tasks}))
    return tmp_path


def test_a_clean_repo_passes(tmp_path):
    root = repo(tmp_path, [{"id": "math.a", "prompt": "A?"}], ["math.a"])
    assert lint.check(root) == []


def test_the_same_question_twice_is_an_error(tmp_path):
    root = repo(tmp_path, [{"id": "math.a", "prompt": "A?"}, {"id": "math.b", "prompt": "A?"}], ["math.a", "math.b"])
    assert any("asks the same as math.a" in e for e in lint.check(root))


def test_a_task_no_suite_lists_is_an_error(tmp_path):
    root = repo(tmp_path, [{"id": "math.a", "prompt": "A?"}, {"id": "math.b", "prompt": "B?"}], ["math.a"])
    assert any("math.b: no suite lists it" in e for e in lint.check(root))


def test_an_unknown_id_in_a_suite_is_an_error(tmp_path):
    root = repo(tmp_path, [{"id": "math.a", "prompt": "A?"}], ["math.a", "math.nope"])
    assert any("math.nope" in e for e in lint.check(root))


def test_a_label_naming_a_suite_is_an_error(tmp_path):
    root = repo(tmp_path, [{"id": "math.a", "prompt": "A?", "labels": ["math", "core-math"]}], ["math.a"])
    assert any("label 'core-math'" in e for e in lint.check(root))


def test_an_answer_line_written_into_the_prompt_is_an_error(tmp_path):
    root = repo(tmp_path, [{"id": "math.a", "prompt": "A?" + tasks.ANSWER_SUFFIX}], ["math.a"])
    assert any("answer_format: answer_line" in e for e in lint.check(root))


def _config(root, name, quant, archived=False, **extra):
    d = root / "configs" / ("archive" if archived else "")
    d.mkdir(parents=True, exist_ok=True)
    cfg = {"description": "d", "info": {"model": "m-8b", "quant": quant}, "engine": "llama-server",
           "build": "/x/llama-server", "model": {"file": f"/x/{name}.gguf"}, **extra}
    if archived:
        cfg["archived"] = "replaced"
    (d / f"{name}.yaml").write_text(yaml.safe_dump(cfg))


def _variant_errors(root):
    return [e for e in lint.check(root) if "show as" in e]


def test_two_configs_of_one_variant_need_one_preferred(tmp_path):
    """A model variant is model, quant and mode, never the engine: two setups of the same weights may both be in use
    while they are compared, but one heads the variant on the leaderboards (preferred)."""
    root = repo(tmp_path, [{"id": "math.a", "prompt": "A?"}], ["math.a"])
    _config(root, "m-8b-q4-llama", "Q4")
    _config(root, "m-8b-q4-strata", "Q4", info={"model": "m-8b", "quant": "Q4", "engine": "Strata"})
    assert _variant_errors(root), "two active configs of one variant: none heads it"
    _config(root, "m-8b-q4-llama", "Q4", preferred="fastest in study x")
    assert _variant_errors(root) == []
    _config(root, "m-8b-q4-strata", "Q4", preferred="also fastest")
    assert _variant_errors(root), "two preferred configs of one variant"


def test_one_config_per_variant_needs_no_preferred_and_archived_ones_do_not_count(tmp_path):
    root = repo(tmp_path, [{"id": "math.a", "prompt": "A?"}], ["math.a"])
    _config(root, "m-8b-q4-llama", "Q4")
    _config(root, "m-8b-q8-llama", "Q8")
    _config(root, "m-8b-q4-old", "Q4", archived=True)
    assert _variant_errors(root) == []
