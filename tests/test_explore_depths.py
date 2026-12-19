"""Deep prefill only where it is used (PLAN-explore-shorter.md, step 3): in a study that races, the prefill depths
deeper than every depth the objective reads (`explore.deep_depths`) are measured in every round of the reference and
in a candidate's rounds after its first, which adaptive rounds give to the pick and to a candidate near a decision. A
candidate's first round leaves them out. Rounds run through the stub server of test_explore_cut."""
from evalkit import explore, explore_plan
from tests.test_explore_cut import PARAMS, probes
from tests.test_explore_rounds import GRID, OBJECTIVE, PLANNED, con, history, order, stage  # noqa: F401 (fixtures)

REFERENCE = ["load", "first", "decode:short", "long", "prefill:16384", "dist", "prefill:4096", "prefill:32768", "end"]
FIRST = ["load", "first", "decode:short", "long", "prefill:16384", "dist", "prefill:4096", "end"]


def depth(con, run_id, name, d):
    row = next(r for r in explore.summary(con, run_id)["groups"]["g"]["rows"] if r["name"] == name)
    return (row["prefill"].get(d) or {}).get("prompt_tps")


def test_deep_depths_are_those_deeper_than_every_depth_the_objective_reads():
    assert explore.deep_depths([4096, 16384, 32768, 65536], OBJECTIVE) == [32768, 65536]
    assert explore.deep_depths([4096, 16384, 32768], {"decode": 1, "prefill": {4096: 1, 16384: 1}}) == [32768]
    assert explore.deep_depths([4096, 16384], {"decode": 1.0}) == [4096, 16384]   # it reads none: every depth
    assert explore.deep_depths([4096, 16384], None) == [4096, 16384]


def test_a_candidates_first_round_leaves_the_deep_depths_out_and_the_references_measures_them(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "far": (120, 1000)}, PLANNED)
    assert probes(con, ids["reference"]) == probes(con, ids["reference"], 2) == REFERENCE
    assert probes(con, ids["far"]) == FIRST and probes(con, ids["far"], 2) == []
    assert depth(con, run_id, "far", 32768) is None and depth(con, run_id, "reference", 32768) == 1000


def test_the_pick_measures_them_in_its_second_round(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "fast": (130, 1000)}, GRID, pick=True)
    assert probes(con, ids["fast"]) == FIRST and probes(con, ids["fast"], 2) == REFERENCE
    assert depth(con, run_id, "fast", 32768) == 1000


def test_a_candidate_near_a_decision_measures_them_in_its_second_round(con, stage):
    _, ids = stage({"reference": (100, 1000), "near": (105.3, 1000)}, PLANNED)
    assert probes(con, ids["near"]) == FIRST and probes(con, ids["near"], 2) == REFERENCE


def test_without_engine_history_every_survivor_measures_them_in_round_2(con, stage):
    _, ids = stage({"reference": (100, 1000), "far": (120, 1000)},
                   {**PLANNED, "noise": history(candidates=explore_plan.NOISE_MIN - 1)})
    assert probes(con, ids["far"]) == FIRST and probes(con, ids["far"], 2) == REFERENCE


def test_a_study_that_does_not_race_measures_every_depth_of_every_candidate(con, stage):
    _, ids = stage({"reference": (100, 1000), "far": (120, 1000)}, {**PLANNED, "race": False}, rounds=1)
    assert probes(con, ids["far"]) == REFERENCE


def test_an_objective_without_prefill_leaves_every_depth_to_the_reference_and_later_rounds(con, stage):
    _, ids = stage({"reference": (100, 1000), "far": (120, 1000)}, {**GRID, "objective": {"decode": 1.0}}, rounds=1)
    assert probes(con, ids["reference"]) == ["load", "first", "decode:short", "long", "dist", "prefill:4096",
                                             "prefill:16384", "prefill:32768", "end"]
    assert probes(con, ids["far"]) == ["load", "first", "decode:short", "long", "dist", "end"]


def test_the_report_says_where_the_deep_depths_were_measured(con, stage, capsys):
    run_id, _ = stage({"reference": (100, 1000), "far": (120, 1000)}, PLANNED)
    con.execute("UPDATE explore_run SET study='s'")
    explore.report(con, "s")
    assert ("prefill at 32768: measured for the reference and in a candidate's rounds after its first"
            in capsys.readouterr().out)

