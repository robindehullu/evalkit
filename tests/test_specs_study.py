"""Study schemas, the `when:` conditions of planned studies, and the planner's handling of them."""
import copy
from pathlib import Path

import pytest
import yaml

from evalkit import explore_plan, specs
from test_explore_architecture import gguf_file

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
    assert problems(mutate(PLANNED, ignore_ram=True)) == [] and problems(mutate(GRID, ignore_ram=False)) == []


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
    mutate(GRID, options={}),                                                      # planned-only key
    mutate(PLANNED, axes={"c": {"x": None}}), mutate(PLANNED, reference={"c": "x"}),
    mutate(PLANNED, consider=["no_such_option"]), mutate(PLANNED, consider=[]), mutate(PLANNED, consider="some"),
    mutate(PLANNED, consider=None), mutate(PLANNED, ram_budget_gib=0),
    mutate(PLANNED, ignore_ram="yes"),
])
def test_a_bad_study_fails(study):
    assert problems(study)


GROUP_AXES = {"a": {"base": "base"},
              "b": {"base": "base", "axes": {"kv": {"f16": None, "q8": {"add": ["-ctk", "q8_0"]}}}}}


def with_groups(study=GRID, **changes):
    return mutate(study, **{"groups": GROUP_AXES, "exclude": [], **changes})


def test_the_new_keys_parse():
    study = with_groups(objective={"decode": 1.0, "prefill": {4096: 0.5}}, anchor="a", min_context=4096,
                        ram_budget_gib=40, reference={"cache": "none", "kv": "f16"},
                        exclude=[{"group": "b", "kv": "q8"}, {"kv": "q8", "cache": "2g"}])
    study["probe"] = {**study["probe"], "score_text": "v1", "score_positions": 600, "loss_max": 0.05}
    assert problems(study) == []
    assert problems(mutate(PLANNED, objective={"prefill": {4096: 1}}, anchor="a")) == []   # without probe.depths: any depth
    assert problems(mutate(PLANNED, objective={"decode": 2})) == []


def has(study, text):
    errs = problems(study)
    assert any(text in e for e in errs), errs


def test_an_objective_needs_positive_weights():
    for bad in ({}, {"decode": 0}, {"decode": -1}, {"decode": "1"}, {"prefill": {}}, {"prefill": {4096: 0}},
                {"prefill": {"4096": 1}}, {"prefill": {0: 1}}, {"prefill": [4096]}, {"decode": True}):
        assert problems(mutate(GRID, objective=bad)), bad
    has(mutate(GRID, objective={}), "needs at least one weight")
    has(mutate(GRID, objective={"decod": 1}), "did you mean `decode`")
    has(mutate(GRID, objective={"decode": 1, "latency": 1}), "unknown key `latency`")


def test_a_prefill_depth_must_be_one_of_the_probe_depths():
    has(mutate(GRID, objective={"prefill": {8192: 1}}), "depth 8192 is not one of probe.depths (4096)")
    assert problems(mutate(GRID, objective={"prefill": {4096: 1}})) == []


def test_a_group_axis_cannot_reuse_a_study_axis_or_be_called_group():
    has(mutate(GRID, groups={"a": {"base": "base", "axes": {"cache": {"x": None}}}}), "also one of the study's `axes`")
    has(mutate(GRID, groups={"a": {"base": "base", "axes": {"group": {"x": None}}}}), "cannot be called `group`")
    assert problems(mutate(GRID, groups={"a": {"base": "base", "axes": {"x": {}}}}))   # a group's axis needs levels


def test_reference_and_exclude_know_group_axes():
    has(with_groups(reference={"kv": "q4"}), "unknown level 'q4'")
    has(with_groups(reference={"kvv": "f16"}), "unknown axis `kvv`")
    has(with_groups(exclude=[{"group": "b", "kv": "q4"}]), "exclude[0].kv: unknown level 'q4'")
    has(with_groups(exclude=[{"group": "a", "kv": "q8"}]), "exclude[0]: unknown axis `kv`")   # group a has no `kv`
    has(with_groups(exclude=[{"group": "zz", "kv": "q8"}]), "unknown group 'zz'")


def test_group_axes_are_for_grid_studies():
    has(mutate(PLANNED, groups={"a": {"base": "base", "axes": {"kv": {"f16": None}}}}), "`axes` is for grid studies only")


def test_an_anchor_names_a_group():
    has(mutate(GRID, anchor="zz"), "anchor: unknown group 'zz'")
    has(mutate(PLANNED, anchor="zz"), "anchor: unknown group 'zz'")


@pytest.mark.parametrize("probe", [{"score_text": ""}, {"score_text": "a/b"}, {"score_text": "../x"}, {"score_text": 1},
                                   {"score_positions": 0}, {"score_positions": 1.5}, {"loss_max": 0}, {"loss_max": -1},
                                   {"loss_max": "x"}, {"score_pos": 3}])
def test_bad_probe_keys(probe):
    assert problems(mutate(GRID, probe={**GRID["probe"], **probe}))


def test_the_limits_are_for_both_kinds_of_study():
    for study in (GRID, PLANNED):
        assert problems(mutate(study, min_context=4096, ram_budget_gib=24.5)) == []
        assert problems(mutate(study, min_context=0))
        assert problems(mutate(study, ram_budget_gib=0))


def test_the_existing_studies_still_pass():
    from evalkit import configs
    cfgs = configs.load_all(ROOT)
    cats = explore_plan.catalogues(ROOT)
    for f in sorted((ROOT / "explore").glob("*.yaml")):
        study = yaml.safe_load(f.read_text())
        # the catalogue of the groups' engines, as explore.load_all checks it
        assert problems(study, explore_plan.study_options(study, cats, cfgs), cfgs) == [], f.name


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
    model = gguf_file(tmp_path / "m.gguf", {"general.architecture": "qwen4exp"})
    cfgs = {**CFGS, "base": {**CFGS["base"], "model": {"file": str(model)}}}
    facts = explore_plan.survey({"name": "s", "groups": {"a": {"base": "base"}}}, cfgs, tmp_path)
    assert set(facts["a"]) == explore_plan.FACTS
    assert set(explore_plan._vars({"name": "s"}, facts["a"])) == explore_plan.VARS


def test_a_study_covers_one_model_variant():
    """Groups are engines or setups of one model variant (model, quant, mode): sizes are never raced against each
    other, as a smaller quant trades accuracy for speed and a study's pick cannot weigh that."""
    cfgs = {**CFGS,
            "q4": {**CFGS["base"], "name": "q4", "info": {"model": "m-8b", "quant": "UD-Q4_K_M"}},
            "q4-other": {**CFGS["base"], "name": "q4-other", "info": {"model": "m-8b", "quant": "UD-Q4_K_M"},
                         "args": ["--x"]},
            "q8": {**CFGS["base"], "name": "q8", "info": {"model": "m-8b", "quant": "Q8_0"}}}
    same = mutate(GRID, groups={"a": {"base": "q4"}, "b": {"base": "q4-other"}}, exclude=KeyError)
    assert problems(same, cfgs=cfgs) == []
    mixed = mutate(GRID, groups={"a": {"base": "q4"}, "b": {"base": "q8"}}, exclude=KeyError)
    errs = problems(mixed, cfgs=cfgs)
    assert any("one model variant" in e and "Q8_0" in e for e in errs), errs


def test_groups_whose_config_names_no_model_have_no_variant_to_compare():
    cfgs = {**CFGS, "q8": {**CFGS["base"], "name": "q8", "info": {"model": "m-8b", "quant": "Q8_0"}}}
    assert problems(mutate(GRID, groups={"a": {"base": "base"}, "b": {"base": "q8"}}, exclude=KeyError), cfgs=cfgs) == []
