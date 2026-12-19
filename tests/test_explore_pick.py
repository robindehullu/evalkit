"""Exploration studies, the pure parts: candidates of a study, how two candidates compare (speed and RAM held within
noise), the pick, and the KL measure of answer quality. No database, no server."""
import math

import pytest

from evalkit import explore


def cand(name="c", decode=100.0, long=None, ram=10_000, rounds=2, changes=False, out_reason=None, axes=None, ref=0,
         out_after_round=None):
    """A candidate's summary row (what explore.summary returns per candidate), with the keys the comparisons read."""
    if out_reason and out_after_round is None:
        out_after_round = 1
    return {"name": name, "decode_tps": decode, "long_tps": decode if long is None else long, "ram_held_mib": ram,
            "rounds": rounds, "quality": explore.DIFFERS if changes else explore.SAME, "out_reason": out_reason,
            "out_after_round": out_after_round, "axes": axes or {}, "is_reference": ref}


# ---------- speed ----------

def test_a_candidates_speed_is_the_median_of_its_short_and_long_decode_speeds():
    assert explore.speed(cand(decode=100, long=60)) == 80


def test_speed_uses_the_one_probe_that_has_a_number():
    assert explore.speed(cand(decode=90, long=None) | {"long_tps": None}) == 90
    assert explore.speed(cand(decode=None) | {"decode_tps": None, "long_tps": None}) is None


# ---------- dominates / equivalent / versus ----------

def test_clearly_faster_with_the_same_ram_dominates():
    assert explore.dominates(cand(decode=110), cand(decode=100))


def test_clearly_less_ram_at_the_same_speed_dominates():
    assert explore.dominates(cand(ram=8_000), cand(ram=12_000))


def test_faster_but_holding_more_ram_does_not_dominate():
    assert not explore.dominates(cand(decode=120, ram=20_000), cand(decode=100, ram=10_000))


def test_slower_beyond_noise_does_not_dominate_even_with_less_ram():
    assert not explore.dominates(cand(decode=90, ram=1_000), cand(decode=100, ram=10_000))


def test_speed_and_ram_within_noise_dominate_nothing():
    a, b = cand(decode=101, ram=10_100), cand(decode=100, ram=10_000)
    assert not explore.dominates(a, b) and not explore.dominates(b, a)


def test_a_candidate_does_not_dominate_itself():
    assert not explore.dominates(cand(), cand())


def test_within_noise_and_with_the_reference_answers_two_candidates_are_equivalent():
    assert explore.equivalent(cand(decode=101, ram=10_100), cand(decode=100, ram=10_000))


def test_a_candidate_that_changes_answers_is_never_equivalent():
    assert not explore.equivalent(cand(changes=True), cand())
    assert not explore.equivalent(cand(), cand(changes=True))


def test_candidates_that_differ_in_speed_or_ram_are_not_equivalent():
    assert not explore.equivalent(cand(decode=120), cand(decode=100))
    assert not explore.equivalent(cand(ram=20_000), cand(ram=10_000))


def test_versus_says_how_much_slower_and_how_much_ram_less():
    assert explore.versus(cand(decode=90, ram=0), cand(decode=100, ram=10_240)) == "10.0% slower, 10.0 GiB less RAM held"


def test_versus_says_faster_and_more_ram():
    assert explore.versus(cand(decode=125, ram=12_288), cand(decode=100, ram=10_240)) == "25.0% faster, 2.0 GiB more RAM held"


def test_versus_says_so_when_it_is_all_noise():
    assert explore.versus(cand(decode=101, ram=10_100), cand(decode=100, ram=10_000)) == (
        "as fast within noise, same RAM within noise")


# ---------- pick ----------

def test_nothing_to_pick_from_gives_none():
    assert explore.pick([]) is None
    assert explore.pick([cand(rounds=0)]) is None


def test_the_fastest_complete_candidate_wins():
    p = explore.pick([cand("slow", 80), cand("fast", 120), cand("mid", 100)])
    assert p["name"] == "fast"
    assert p["why"].startswith("120.0 tok/s")


def test_within_the_tie_margin_the_candidate_holding_less_ram_wins():
    p = explore.pick([cand("fastest", 100, ram=20_000), cand("close", 98, ram=10_000)])
    assert p["name"] == "close"
    assert "1 other(s) within 3% of the fastest" in p["why"]


def test_just_outside_the_tie_margin_the_fastest_wins():
    assert explore.pick([cand("fastest", 100, ram=20_000), cand("slower", 96, ram=10_000)])["name"] == "fastest"


def test_candidates_that_change_the_answers_are_not_picked():
    assert explore.pick([cand("wrong", 200, changes=True), cand("right", 100)])["name"] == "right"
    assert explore.pick([cand("wrong", 200, changes=True)]) is None


@pytest.mark.parametrize("reason", ["same as base (speed and RAM within noise, same quality)", "dropped from the study"])
def test_duplicates_and_dropped_candidates_are_not_picked(reason):
    assert explore.pick([cand("gone", 200, out_reason=reason), cand("here", 100)])["name"] == "here"


def test_candidates_that_lost_the_race_are_not_picked():
    rows = [cand("reference", 100, ref=1),
            cand("beaten", 200, out_reason="beaten by reference (as fast within noise, 5.3 GiB less RAM held)")]
    assert explore.pick(rows)["name"] == "reference"
    assert explore.pick([cand("beaten", 200, out_reason="beaten by x (10% slower)")]) is None


def test_candidates_without_a_complete_round_or_a_speed_are_not_picked():
    rows = [cand("unfinished", 300, rounds=0), cand("no-speed", None) | {"decode_tps": None, "long_tps": None}, cand("ok", 50)]
    assert explore.pick(rows)["name"] == "ok"


def test_a_ram_budget_leaves_out_candidates_holding_more():
    rows = [cand("fast-big", 200, ram=50 * 1024), cand("slow-small", 100, ram=20 * 1024)]
    p = explore.pick(rows, budget_mib=40 * 1024)
    assert p["name"] == "slow-small"
    assert "within the RAM budget of 40 GiB" in p["why"]
    assert explore.pick(rows)["name"] == "fast-big"


def test_nothing_fits_a_budget_nothing_is_picked():
    assert explore.pick([cand(ram=50 * 1024)], budget_mib=40 * 1024) is None


def test_the_trade_offs_are_the_candidates_nobody_beats_on_both_speed_and_ram():
    rows = [cand("winner", 120, ram=20_000), cand("lean", 80, ram=5_000), cand("beaten", 70, ram=25_000)]
    alts = explore.pick(rows)["alternatives"]
    assert len(alts) == 1 and alts[0].startswith("lean: ")
    assert "slower" in alts[0] and "less RAM held" in alts[0]


def test_an_equivalent_candidate_is_no_trade_off():
    rows = [cand("winner", 100, ram=10_000), cand("twin", 101, ram=10_100)]
    assert explore.pick(rows)["alternatives"] == []


# ---------- candidates ----------

CFGS = {"base": {"engine": "llama-server", "build": "b", "model": {"file": "m.gguf"}, "settings": {"context": 8192},
                 "args": ["-ngl", "99"]},
        "other": {"engine": "external", "url": "http://x/v1"}}


def study(**kw):
    return {"name": "s", "groups": {"g": {"base": "base"}}, **kw}


def test_a_study_without_axes_has_one_candidate_the_base():
    [c] = explore.candidates(study(), CFGS)
    assert (c["group"], c["name"], c["axes"], c["is_reference"]) == ("g", "base", {}, 0)
    assert c["cfg"]["name"] == "explore-s-g-base"


def test_every_combination_of_the_axes_is_a_candidate_per_group():
    axes = {"kv": {"f16": None, "q8": {"settings": {"kv": "q8_0"}}}, "fa": {"on": {"add": ["-fa"]}, "off": None}}
    cands = explore.candidates(study(axes=axes, groups={"g1": {"base": "base"}, "g2": {"base": "base"}}), CFGS)
    assert len(cands) == 2 * 2 * 2
    assert {c["group"] for c in cands} == {"g1", "g2"}
    assert sorted(c["name"] for c in cands if c["group"] == "g1") == ["f16-off", "f16-on", "q8-off", "q8-on"]


def test_a_candidates_server_arguments_have_its_changes_applied():
    axes = {"ngl": {"few": {"set": {"-ngl": "10"}}, "many": {"set": {"--n-gpu-layers": "50"}}}}
    args = {c["name"]: c["cfg"]["args"] for c in explore.candidates(study(axes=axes), CFGS)}
    assert args["few"] == ["-ngl", "10"] and args["many"] == ["-ngl", "50"]


def test_a_change_sets_settings_and_variables_and_null_removes_them():
    axes = {"o": {"a": {"settings": {"context": 4096, "kv": "q8_0"}, "env": {"X": 1}}, "b": {"settings": {"context": None}}}}
    cfgs = {c["name"]: c["cfg"] for c in explore.candidates(study(axes=axes), CFGS)}
    assert cfgs["a"]["settings"] == {"context": 4096, "kv": "q8_0"} and cfgs["a"]["env"] == {"X": 1}
    assert cfgs["b"]["settings"] == {} and "env" not in cfgs["b"]


def test_a_change_can_swap_the_model_file():
    axes = {"quant": {"q4": {"model": "m-q4.gguf"}, "q8": None}}
    models = {c["name"]: c["cfg"]["model"]["file"] for c in explore.candidates(study(axes=axes), CFGS)}
    assert models == {"q4": "m-q4.gguf", "q8": "m.gguf"}


def test_candidates_leave_the_base_config_alone():
    explore.candidates(study(axes={"ctx": {"a": {"settings": {"context": 1}, "set": {"-ngl": "1"}}}}), CFGS)
    assert (CFGS["base"]["settings"], CFGS["base"]["args"]) == ({"context": 8192}, ["-ngl", "99"])


def test_exclude_drops_the_combinations_it_matches():
    axes = {"kv": {"f16": None, "q8": None}, "fa": {"on": None, "off": None}}
    cands = explore.candidates(study(axes=axes, exclude=[{"kv": "q8", "fa": "off"}]), CFGS)
    assert sorted(c["name"] for c in cands) == ["f16-off", "f16-on", "q8-on"]


def test_exclude_can_name_a_group():
    axes = {"kv": {"f16": None, "q8": None}}
    groups = {"g1": {"base": "base"}, "g2": {"base": "base"}}
    cands = explore.candidates(study(axes=axes, groups=groups, exclude=[{"group": "g2", "kv": "q8"}]), CFGS)
    assert sorted((c["group"], c["name"]) for c in cands) == [("g1", "f16"), ("g1", "q8"), ("g2", "f16")]


def test_the_reference_is_the_candidate_with_the_named_axis_values():
    axes = {"kv": {"f16": None, "q8": None}, "fa": {"on": None, "off": None}}
    cands = explore.candidates(study(axes=axes, reference={"kv": "f16", "fa": "off"}), CFGS)
    assert [c["name"] for c in cands if c["is_reference"]] == ["f16-off"]


def test_a_group_whose_base_studies_cannot_change_is_an_error():
    with pytest.raises(ValueError, match="studies cannot change"):
        explore.candidates(study(groups={"g": {"base": "other"}}), CFGS)


def test_a_group_with_an_unknown_base_is_an_error():
    with pytest.raises(KeyError, match="unknown base config"):
        explore.candidates(study(groups={"g": {"base": "nope"}}), CFGS)


def test_a_group_can_change_its_own_base():
    s = study(groups={"g": {"base": "base", "change": {"settings": {"context": 2048}, "model": "g.gguf"}}})
    [c] = explore.candidates(s, CFGS)
    assert c["cfg"]["settings"] == {"context": 2048} and c["cfg"]["model"] == {"file": "g.gguf"}


# ---------- estimates ----------

def test_a_grid_study_costs_one_server_start_per_candidate_and_round():
    axes = {"kv": {"f16": None, "q8": None, "q4": None}}
    assert explore.estimate_starts(study(axes=axes, rounds=2), CFGS) == 6


def test_a_study_runs_two_rounds_unless_it_says_otherwise():
    assert explore.estimate_starts(study(axes={"kv": {"a": None, "b": None}}), CFGS) == 4


# planned studies (#6) are covered in test_specs_bugs.py, with an option catalogue under a temporary root


def test_a_server_start_costs_four_minutes_in_the_eta():
    assert explore.eta_s(0) == 0 and explore.eta_s(3) == 720


# ---------- kl_compare ----------

def dist(ids, logprobs, tokens=(1, 2)):
    return {"tokens": list(tokens), "ids": ids, "logprobs": logprobs}


def lp(*ps):
    return [round(math.log(p), 5) for p in ps]


def test_identical_distributions_have_no_divergence_and_the_same_top_token():
    d = dist([[1, 2, 3], [4, 5, 6]], [lp(.6, .2, .1), lp(.5, .3, .1)])
    r = explore.kl_compare(d, d)
    assert r["kl"] == pytest.approx(0, abs=1e-6)
    assert (r["top1_same"], r["n"]) == (1.0, 2)


def test_a_flatter_candidate_diverges_from_the_reference():
    ref = dist([[1, 2, 3]], [lp(.8, .1, .05)], tokens=(7,))
    cand = dist([[1, 2, 3]], [lp(.4, .3, .2)], tokens=(7,))
    r = explore.kl_compare(ref, cand)
    assert r["kl"] > 0.1 and r["top1_same"] == 1.0


def test_a_different_top_token_counts_against_top1_same():
    ref = dist([[1, 2], [4, 5]], [lp(.7, .2), lp(.7, .2)])
    cand = dist([[1, 2], [5, 4]], [lp(.7, .2), lp(.7, .2)])
    assert explore.kl_compare(ref, cand)["top1_same"] == 0.5


def test_distributions_over_different_tokens_cannot_be_compared():
    d = dist([[1]], [lp(.5)], tokens=(1,))
    assert explore.kl_compare(d, d | {"tokens": [2]}) is None


def test_a_missing_distribution_cannot_be_compared():
    d = dist([[1]], [lp(.5)], tokens=(1,))
    assert explore.kl_compare(None, d) is None and explore.kl_compare(d, {}) is None


def test_positions_without_a_top_list_are_skipped():
    d = dist([[], [1, 2]], [[], lp(.6, .3)])
    assert explore.kl_compare(d, d)["n"] == 1
    assert explore.kl_compare(dist([[]], [[]], tokens=(1,)), dist([[]], [[]], tokens=(1,))) is None


# ---------- RAM over the rounds both candidates ran ----------

def by_round(name, decode, rams, ref=0):
    """A candidate with its RAM held per round (summary's `ram_rounds`); `ram_held_mib` is the most of them."""
    return cand(name, decode=decode, ram=max(rams.values()), rounds=len(rams), ref=ref) | {"ram_rounds": rams}


# QEngine study qwen4-35b-a3b-qengine-tune, run of 2026-12-18: the reference held 33.3 GiB after round 1 and 38.1
# after round 2; the MTP drafter, 3% slower, stopped after round 1 holding 36.5.
REF = by_round("reference", 312.6, {1: 33_312, 2: 38_147}, ref=1)
MTP = by_round("drafter_mtp", 304.0, {1: 36_538})   # 0.97x: within the 3% tie


def test_ram_is_compared_over_the_rounds_both_ran():
    assert explore.dominates(REF, MTP)
    assert "GiB less RAM held" in explore.versus(REF, MTP)


def test_a_candidate_stopped_after_one_round_does_not_win_the_ram_tie_on_fewer_rounds():
    assert explore.pick([REF, MTP])["name"] == "reference"
    assert [r["name"] for r in explore.ranking([REF, MTP])] == ["reference", "drafter_mtp"]


def test_rows_without_rounds_compare_on_ram_held():
    assert explore.dominates(cand(ram=8_000), cand(ram=12_000) | {"ram_rounds": {1: 12_000}})


def by_speed_round(name, speeds, ram=10_000, ref=0):
    """A candidate with decode and long speeds per round (summary's `speed_rounds`). The row's decode_tps and
    long_tps are the medians over every round, as summary stores them."""
    import statistics
    decode = [s[0] for _, s in sorted(speeds.items())]
    long = [s[1] for _, s in sorted(speeds.items())]
    row = cand(name, decode=statistics.median(decode), long=statistics.median(long), ram=ram, rounds=len(speeds), ref=ref)
    row["speed_rounds"] = {rd: {"decode_tps": d, "long_tps": lg, "prefill": {}, "turn": None}
                           for rd, (d, lg) in speeds.items()}
    return row


def test_speeds_are_compared_over_the_rounds_both_ran():
    """Run 9, Strata Q4_K_XL: the race stopped g16 after round 1; the reference's round 2 was slower, so the
    all-round median made g16 look 3.2% faster. Over the shared round they are a tie."""
    ref = by_speed_round("reference", {1: (229.6, 229.6), 2: (211.9, 211.9)}, ram=37_836, ref=1)
    g16 = by_speed_round("resident_budget=g16", {1: (227.7, 227.7)}, ram=43_228)
    g16["out_after_round"] = None   # still in the race: the shared-round rule alone has to keep the reference
    g16["quality"] = explore.SAME
    ref["quality"] = explore.SAME
    assert explore.pick([ref, g16])["name"] == "reference"


# ---------- ignore_ram: only speed and quality count ----------

def test_without_ram_faster_dominates_even_holding_more_ram():
    assert explore.dominates(cand(decode=120, ram=20_000), cand(decode=100, ram=10_000), ram=False)


def test_without_ram_less_ram_at_the_same_speed_dominates_nothing():
    assert not explore.dominates(cand(ram=8_000), cand(ram=12_000), ram=False)


def test_without_ram_the_same_speed_is_equivalent_whatever_the_ram():
    assert explore.equivalent(cand(decode=101, ram=30_000), cand(decode=100, ram=10_000), ram=False)
    assert not explore.equivalent(cand(decode=101, ram=30_000), cand(decode=100, ram=10_000))


def test_an_option_improves_by_speed_or_by_ram_unless_ram_is_ignored():
    lean, ref = cand(ram=4_000), cand(ram=10_000)
    assert explore.improves(lean, ref) and not explore.improves(lean, ref, ram=False)
    assert explore.improves(cand(decode=120, ram=20_000), ref, ram=False)


def test_without_ram_within_the_tie_margin_the_fewest_changes_win():
    rows = [cand("base", 100, ram=10_000, ref=1),
            cand("lean", 102, ram=5_000, axes={"kv": "q8"}),
            cand("big", 99, ram=30_000, axes={"budget": "g16"})]
    p = explore.pick(rows, ram=False)
    assert p["name"] == "base"
    assert "changes the fewest options" in p["why"]
    assert explore.pick(rows)["name"] == "lean"


def test_without_ram_a_clearly_faster_candidate_holding_more_ram_wins():
    rows = [cand("base", 100, ram=10_000, ref=1), cand("big", 110, ram=40_000, axes={"budget": "g16"})]
    assert explore.pick(rows, ram=False)["name"] == "big"
