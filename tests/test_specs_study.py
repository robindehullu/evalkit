"""Study schemas, the `when:` conditions of planned studies, and the planner's handling of them."""
import copy
from pathlib import Path

import pytest
import yaml

from evalkit import explore, explore_plan, specs

ROOT = Path(__file__).resolve().parent.parent
CATALOGUE = yaml.safe_load((ROOT / "explore" / "options" / "llama-server.yaml").read_text())
CFGS = {"base": {"name": "base", "engine": "llama-server", "build": "/x/llama-server", "model": {"file": "/x/m.gguf"},
                 "settings": {"context": 8192}},
        "remote": {"name": "remote", "engine": "external", "url": "http://x/v1"}}

GRID = {"name": "g", "description": "d", "groups": {"a": {"base": "base"}, "b": {"base": "base", "change": {"add": ["--x"]}}},
        "axes": {"cache": {"none": {"remove": ["--moe-cache-mib"]}, "2g": {"set": {"--moe-cache-mib": "2048"}}}},
        "reference": {"cache": "none"}, "exclude": [{"group": "a", "cache": "2g"}], "rounds": 2, "race": False,
        "probe": {"reps": 1, "depths": [4096], "cold": True}}
PLANNED = {"name": "p", "description": "d", "groups": {"a": {"base": "base"}}, "consider": ["kv_q8", "moe_cache"],
           "min_context": 4096, "ram_budget_gib": 40}


def problems(study, cat=CATALOGUE, cfgs=CFGS):
    return explore_plan.check_study(study, cat, cfgs)


def mutate(study, **changes):
    out = copy.deepcopy(study)
    for k, v in changes.items():
        if v is KeyError:
            out.pop(k)
        else:
            out[k] = v
    return out


def test_valid_studies_pass():
    assert problems(GRID) == []
    assert problems(PLANNED) == []
    assert problems(mutate(PLANNED, consider="all")) == []


@pytest.mark.parametrize("study", [
    mutate(GRID, rounds=0), mutate(GRID, rouns=2), mutate(GRID, description=KeyError),
    mutate(GRID, groups={}), mutate(GRID, groups={"a": {"basee": "base"}}),
    mutate(GRID, groups={"a": {"base": "nope"}}),                                  # no such config
    mutate(GRID, groups={"a": {"base": "remote"}}),                                # evalkit cannot start it
    mutate(GRID, axes={"cache": {}}),
    mutate(GRID, axes={"cache": {"none": {"remov": []}}}),                         # a typo in a change
    mutate(GRID, axes={"cache": {"off": {"remove": ["--x"]}}}),                    # yaml reads a key `off` as false
    mutate(GRID, axes={"cache": {"on": {"set": {"--lazy-mode": False}}}}),         # a flag value false, not "off"
    mutate(GRID, axes={"cache": {"x": {"set": {"lazy-mode": "off"}}}}),            # a flag starts with -
    mutate(GRID, reference={"cache": "huge"}), mutate(GRID, reference={"cach": "none"}),
    mutate(GRID, exclude=[{"cache": "huge"}]), mutate(GRID, exclude=[{"group": "zz"}]),
    mutate(GRID, probe={"reps": 0}), mutate(GRID, probe={"depth": [1]}),
    mutate(GRID, axes=KeyError), mutate(GRID, consider="all"),                     # axes or consider, not both
    mutate(GRID, min_context=4096),                                                # planned-only key
    mutate(PLANNED, axes={"c": {"x": None}}), mutate(PLANNED, reference={"c": "x"}),
    mutate(PLANNED, consider=["no_such_option"]), mutate(PLANNED, consider=[]), mutate(PLANNED, consider="some"),
    mutate(PLANNED, consider=None), mutate(PLANNED, ram_budget_gib=0),
])
def test_a_bad_study_fails(study):
    assert problems(study)


def test_an_unknown_key_gets_a_hint():
    assert any("did you mean `rounds`" in e for e in problems(mutate(GRID, rouns=2)))


def test_a_study_can_add_an_option_of_its_own():
    own = {"table_quant": {"levels": {"q8": {"set": {"--ple": "~/models/x.gguf"}}}},
           "my_flag": {"does": "d", "kind": "data", "levels": {"on": {"add": ["--my-flag"]}}}}
    assert problems(mutate(PLANNED, consider=["table_quant", "my_flag"], options=own)) == []
    assert problems(mutate(PLANNED, options={"my_flag": {"levels": {"on": {"add": ["--f"]}}}}))   # new, needs does+kind
    assert problems(mutate(PLANNED, options={"kv_q8": {"sizes": ["1"]}}))                         # sizes need a change


# ---------- `when` and the other expressions ----------

def opt(**kw):
    return {"options": {"o": {"does": "d", "kind": "data", "levels": {"x": {"add": ["--x"]}}, **kw}}}


@pytest.mark.parametrize("when", ["spil_mib > 0", "has_table and nope", "__import__('os')", "spill_mib.real > 0",
                                  "[x for x in ()]", "open('f')", "lambda: 1", "spill_mib >", "max(spill_mib, key=len)"])
def test_a_when_that_cannot_be_evaluated_is_an_error(when):
    assert explore_plan.check_catalogue(opt(when=when))


def test_a_when_may_use_the_facts_the_study_settings_and_arithmetic():
    when = "spill_mib > 0 and min_context < context and max(1, floor(kv_mib / 2)) > 1 and not (mmproj_on_gpu or has_table)"
    assert explore_plan.check_catalogue(opt(when=when)) == []
    assert explore_plan.check_catalogue(opt(sizes=["ceil(spill_mib / 2)"], change={"settings": {"context": "{value}"}})) == []


def test_the_text_of_an_option_may_only_name_facts():
    assert explore_plan.check_catalogue(opt(why="holds {spill_gib} GiB", trades="{mmproj_mib} MiB")) == []
    assert explore_plan.check_catalogue(opt(why="holds {spil_gib} GiB"))
    assert explore_plan.check_catalogue(opt(why="unbalanced {"))
    assert explore_plan.check_catalogue(opt(sizes=["1"], change={"settings": {"context": "{valu}"}}))
    assert explore_plan.check_catalogue(opt(sizes=["1"], name="{value}g", change={"settings": {"context": "{value}"}})) == []


def test_the_real_catalogue_passes():
    assert explore_plan.check_catalogue(CATALOGUE) == []


FACTS = {"gpu_total_mib": 24000, "gpu_other_mib": 0, "gpu_servers_ignored_mib": 0, "gpu_usable_mib": 20000, "gpu_need_mib": 22000,
         "spill_mib": 2000, "spill_raw_mib": 2000, "experts_mib": 3000, "kv_mib": 4000, "kv_q8_saving_mib": 2000, "context": 8192,
         "kv_mib_per_token": 0.5, "has_table": False, "table_mib": 0, "mmproj_mib": 0, "mmproj_on_gpu": False,
         "ram_total_mib": 64000, "ram_available_mib": 40000, "estimate": {}}


def plan_with(tmp_path, options, facts=None, consider=None):
    """The planner's notes for one group, with a catalogue of `options`."""
    (tmp_path / "explore" / "options").mkdir(parents=True)
    (tmp_path / "explore" / "options" / "llama-server.yaml").write_text(yaml.safe_dump({"options": options}))
    study = {"name": "s", "groups": {"a": {"base": "base"}}, "consider": consider or list(options)}
    return explore_plan.plan(study, CFGS, {"a": {**FACTS, **(facts or {})}}, tmp_path)


def option(when, **kw):
    return {"does": "d", "kind": "data", "when": when, "levels": {"x": {"add": ["--x"]}}, **kw}


def test_a_condition_that_holds_keeps_the_option(tmp_path):
    p = plan_with(tmp_path, {"o": option("spill_mib > 0")})
    assert [c["name"] for c in p["candidates"]] == ["reference", "o=x"]


def test_a_condition_that_does_not_hold_says_why_not(tmp_path):
    p = plan_with(tmp_path, {"o": option("spill_mib > 5000", why_not="it spills too little")})
    assert p["notes"]["a"] == [{"option": "o", "kept": False, "why": "it spills too little"}]


def test_an_unknown_name_in_a_condition_is_an_error_not_a_skipped_option(tmp_path):
    with pytest.raises(specs.SpecError, match="unknown name `spil_mib`"):
        plan_with(tmp_path, {"o": option("spil_mib > 0")})


def test_a_fact_that_is_not_known_skips_the_option_and_says_so(tmp_path):
    p = plan_with(tmp_path, {"o": option("spill_mib > 0 and min_context < context")}, facts={"context": None})
    (note,) = p["notes"]["a"]
    assert note["kept"] is False and note["why"] == "context is not known for this setup"


def test_an_unknown_fact_is_not_looked_at_when_an_earlier_part_decides(tmp_path):
    p = plan_with(tmp_path, {"o": option("spill_mib > 0 and min_context < context", why_not="no spill")},
                  facts={"context": None, "spill_mib": 0})
    assert p["notes"]["a"][0]["why"] == "no spill"


def test_other_errors_in_a_condition_are_not_swallowed(tmp_path):
    with pytest.raises(TypeError):
        plan_with(tmp_path, {"o": option("has_table + 'a'")})


def test_a_survey_returns_exactly_the_facts_the_conditions_may_use(tmp_path, monkeypatch):
    est = {"gpu_model": 100, "gpu_ctx": 10, "gpu_compute": 5, "host_model": 0, "host_ctx": 0, "host_compute": 0}
    monkeypatch.setattr(explore_plan, "_gpu", lambda datadir: (24000, 0, 0))
    monkeypatch.setattr(explore_plan.hw, "meminfo_mib", lambda: {"MemTotal": 64000, "MemAvailable": 40000})
    monkeypatch.setattr(explore_plan, "fit_estimate", lambda *a, **k: est)
    (tmp_path / "explore" / "options").mkdir(parents=True)
    (tmp_path / "explore" / "options" / "llama-server.yaml").write_text(yaml.safe_dump({"options": {}}))
    facts = explore_plan.survey({"name": "s", "groups": {"a": {"base": "base"}}}, CFGS, tmp_path)
    assert set(facts["a"]) == explore_plan.FACTS
    assert set(explore_plan._vars({"name": "s"}, facts["a"])) == explore_plan.VARS
