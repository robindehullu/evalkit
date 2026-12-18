"""Schemas of the yaml files (evalkit/specs.py): graders, tasks, suites, configs. Reads files only."""
import re
from pathlib import Path

import pytest
import yaml

from evalkit import configs, explore, explore_plan, graders, specs, suites, tasks

ROOT = Path(__file__).resolve().parent.parent


def errors(spec):
    return specs.check_grader(spec)


# ---------- graders ----------

VALID = [
    {"type": "exact"}, {"type": "exact", "field": "content"},
    {"type": "numeric", "tol_abs": 0.5, "tol_rel": 0.01},
    {"type": "regex", "pattern": "a+"}, {"type": "regex", "patterns": ["a", "b"], "field": "answer"},
    {"type": "contains", "all": ["a", "b"]}, {"type": "contains", "any": ["a"]},
    {"type": "python_tests", "tests": "tests.py", "allow_imports": ["numpy"], "timeout_s": 10, "per_test_s": 2, "mem_mb": 512},
    {"type": "check", "file": "check.py", "field": "content"}, {"type": "harness_cases"},
    {"type": "judge", "rubric": "1. is right", "show_reasoning": True},
    {"type": "human"}, {"type": "none"}, {"type": "original_grade"},
]


@pytest.mark.parametrize("spec", VALID, ids=lambda s: s["type"])
def test_a_valid_grader_spec_passes(spec):
    assert errors(spec) == []


def test_every_grader_type_has_a_schema():
    assert set(specs.GRADERS) == set(graders.REGISTRY) | {"judge", "human", "none", "original_grade"}


@pytest.mark.parametrize("spec", [{"type": "contains", "all": []}, {"type": "contains", "any": []},
                                  {"type": "contains"}, {"type": "contains", "all": ["a"], "any": ["b"]},
                                  {"type": "contains", "all": [""]}, {"type": "contains", "all": "a"}])
def test_a_contains_grader_needs_one_non_empty_list_of_texts(spec):
    assert errors(spec)


@pytest.mark.parametrize("spec", [{"type": "regex"}, {"type": "regex", "pattern": "a", "patterns": ["b"]},
                                  {"type": "regex", "pattern": "("}, {"type": "regex", "patterns": []}])
def test_a_regex_grader_needs_one_valid_pattern_source(spec):
    assert errors(spec)


def test_an_unknown_option_is_an_error_with_a_hint():
    (e,) = errors({"type": "exact", "feild": "answer"})
    assert "unknown key `feild`" in e and "did you mean `field`" in e


def test_an_unknown_type_is_an_error_with_a_hint():
    (e,) = errors({"type": "exat"})
    assert "unknown grader type 'exat'" in e and "did you mean `exact`" in e


def test_option_values_are_typed():
    assert errors({"type": "python_tests", "timeout_s": 0})
    assert errors({"type": "numeric", "tol_rel": "1%"})
    assert errors({"type": "judge", "show_reasoning": "yes"})
    assert errors({"type": "exact", "field": "reply"})


def test_a_task_lists_one_grader_or_a_non_empty_list():
    assert specs.check_graders([]) != []
    assert specs.check_graders([{"type": "exact"}, {"type": "judge", "rubric": "r"}]) == []
    assert specs.check_graders([{"type": "exact"}, {"type": "contains", "all": []}])


# ---------- tasks ----------

def task(**kw):
    return {"id": "math.a", "prompt": "A?", "grader": {"type": "exact"}, **kw}


def test_a_task_spec_passes_and_checks_its_graders():
    assert specs.check_task(task(expected=4, answer_format="answer_line", labels=["math"])) == []
    assert any("grader" in e for e in specs.check_task(task(grader={"type": "contains", "all": []})))


@pytest.mark.parametrize("spec", [task(promt="x"), task(prompt_file="p.md"), {"id": "math.a", "grader": {"type": "exact"}},
                                  task(expected=1, expected_script="g.py"), task(answer_format="boxed"),
                                  task(harness={"module": "m"}), task(limits={"max_tokens": 0})])
def test_a_bad_task_spec_fails(spec):
    assert specs.check_task(spec)


# ---------- suites ----------

@pytest.mark.parametrize("spec", [{"description": "d"}, {"description": "d", "tasks": ["math.a"], "reps": "2"},
                                  {"description": "d", "tasks": ["math.a"], "params": {"max_token": 5}},
                                  {"description": "d", "tasks": []}, {"collection": ["a"]},
                                  {"description": "d", "collection": ["a"], "reps": 2}])
def test_a_bad_suite_spec_fails(spec):
    assert specs.check_suite(spec)


def test_a_good_suite_and_collection_pass():
    assert specs.check_suite({"description": "d", "tasks": ["math.a"], "reps": 2, "grade": False,
                              "params": {"max_tokens": 10, "sampling": {"temperature": 0.5}}}) == []
    assert specs.check_suite({"description": "d", "collection": ["a", "b"]}) == []


# ---------- configs ----------

def config(**kw):
    return {"description": "d", "engine": "external", "url": "http://x/v1", "served_model": "m", **kw}


def llama(**kw):
    return {"description": "d", "engine": "llama-server", "build": "~/llama-server", "model": {"file": "~/m.gguf"}, **kw}


FULL = llama(model={"file": "~/m.gguf", "vision": "~/v.gguf", "drafter": "~/d.gguf"}, args=["-ngl", 99], env={"A": 1},
             settings={"context": 4096, "vision": "cpu", "drafter": {"type": "mtp", "max_tokens": 2}, "kv": "q8_0"})


def test_good_configs_pass():
    assert specs.check_config(config()) == []
    assert specs.check_config(llama()) == [] and specs.check_config(FULL) == []
    assert specs.check_config({**FULL, "sampling": {"temperature": 1.0}, "structured_output": False,
                               "request_extra": {"chat_template_kwargs": {"enable_thinking": False}}}) == []
    assert specs.check_config({"description": "d", "engine": "command", "command": ["python", "s.py"],
                               "hash_files": ["/a/*"]}) == []


@pytest.mark.parametrize("spec", [
    config(engin="external"),                                        # a typo
    {"description": "d"},                                            # no engine
    {"description": "d", "endpoint": {"type": "openai", "url": "u"}},   # the format from before engines
    config(engine="vllm"),                                           # unknown engine
    {"description": "d", "engine": "external"},                      # missing url
    llama(args=["--flash-attn", False]),                             # yaml read `off` as false
    llama(prot=5910),
    llama(args=["-c", "4096"]), llama(args=["--ctx-size", "4096"]),  # written as settings.context, in any spelling
    llama(args=["--cache-type-k", "q8_0"]), llama(args=["--port", "1"]),
    llama(settings={"contxt": 1}), llama(settings={"context": "4096"}), llama(settings={"kv": "q9"}),
    llama(settings={"vision": "cpu"}),                               # no projector file to run there
    llama(model={"file": "m", "drafter": "d"}),                      # a drafter nothing uses
    config(args=[]),                                                 # args are for servers evalkit starts
    config(service=True), config(preferred=True), config(sampling={"temperature": "hot"}),
    config(structured_output="no"), config(info={"modle": "x"}), config(name=3),
])
def test_a_bad_config_fails(spec):
    assert specs.check_config(spec)


def test_a_config_name_must_match_its_file():
    assert specs.check_config(config(name="other"), stem="mine")
    assert specs.check_config(config(name="mine"), stem="mine") == []


def test_loading_configs_checks_every_file_and_lists_all_problems(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "ok.yaml").write_text(yaml.safe_dump(config()))
    (tmp_path / "configs" / "bad1.yaml").write_text(yaml.safe_dump(config(servce="x")))
    (tmp_path / "configs" / "bad2.yaml").write_text(yaml.safe_dump({"description": "d"}))
    with pytest.raises(specs.SpecError) as e:
        configs.load_all(tmp_path)
    msg = str(e.value)
    assert "bad1.yaml" in msg and "bad2.yaml" in msg and "ok.yaml" not in msg


# ---------- every file in the repo ----------

def test_every_file_in_the_repo_validates():
    errs = []
    for t in tasks.discover(ROOT):
        errs += specs.check_task(t["spec"], f"task {t['task_id']}")
    for name, s in suites.load_all(ROOT).items():
        errs += specs.check_suite(s, f"suite {name}")
    configs.load_all(ROOT)   # raises with every problem
    cats = explore_plan.catalogues(ROOT)
    for engine, cat in cats.items():
        errs += explore_plan.check_catalogue(cat, engine)
    for name, s in explore.load_all(ROOT).items():
        errs += explore_plan.check_study(s, explore_plan.study_options(s, cats, configs.load_all(ROOT)), configs.load_all(ROOT))
    assert errs == []
