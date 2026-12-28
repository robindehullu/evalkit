"""Pass 2 measures the prefill depths the objective does not read, and only for the reference and the candidates
still in the race. Pass 1 never measures them. Rounds run through the stub server of test_explore_passes."""
from evalkit import explore, explore_plan, explore_race
from tests.test_explore_passes import PARAMS, probes
from tests.test_explore_rounds import GRID, OBJECTIVE, PLANNED, con, history, stage  # noqa: F401 (fixtures)

PASS1 = ["load", "first", "decode:short", "long", "prefill:16384", "end"]
PASS2 = ["dist", "prefill:4096", "prefill:32768"]


def depth(con, run_id, name, d):
    row = next(r for r in explore.summary(con, run_id)["groups"]["g"]["rows"] if r["name"] == name)
    return (row["prefill"].get(d) or {}).get("prompt_tps")


def test_pass_1_leaves_the_other_depths_out(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "far": (120, 1000)}, PLANNED)
    assert probes(con, ids["reference"]) == probes(con, ids["far"]) == PASS1
    assert depth(con, run_id, "far", 32768) is None and depth(con, run_id, "reference", 32768) is None


def test_pass_2_measures_the_other_depths_for_the_reference_and_the_survivors(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "fast": (130, 1000), "slow": (90, 1000)}, PLANNED, pass2=True)
    for name in ("reference", "fast"):
        got = [r[0] for r in con.execute("SELECT probe FROM explore_measure WHERE candidate_id=?", (ids[name],))]
        assert all(p in got for p in PASS2)
        assert depth(con, run_id, name, 32768) == 1000
    slow = [r[0] for r in con.execute("SELECT probe FROM explore_measure WHERE candidate_id=?", (ids["slow"],))]
    assert slow == PASS1
    assert depth(con, run_id, "slow", 32768) is None


def test_a_grid_survivor_gets_pass_2_as_well(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "fast": (130, 1000)}, GRID, pass2=True)
    got = [r[0] for r in con.execute("SELECT probe FROM explore_measure WHERE candidate_id=?", (ids["fast"],))]
    assert all(p in got for p in PASS2)
    assert depth(con, run_id, "fast", 32768) == 1000


def test_without_engine_history_every_survivor_still_gets_pass_2(con, stage):
    _, ids = stage({"reference": (100, 1000), "far": (120, 1000)},
                   {**PLANNED, "compare": history(candidates=explore_race.NOISE_MIN - 1)}, pass2=True)
    got = [r[0] for r in con.execute("SELECT probe FROM explore_measure WHERE candidate_id=?", (ids["far"],))]
    assert all(p in got for p in PASS2)


def test_a_study_that_does_not_race_measures_every_depth_of_every_candidate_in_pass_2(con, stage):
    _, ids = stage({"reference": (100, 1000), "far": (80, 1000)}, {**PLANNED, "race": False}, rounds=1, pass2=True)
    got = [r[0] for r in con.execute("SELECT probe FROM explore_measure WHERE candidate_id=?", (ids["far"],))]
    assert all(p in got for p in PASS2)


def test_an_objective_without_prefill_leaves_every_depth_to_pass_2(con, stage):
    _, ids = stage({"reference": (100, 1000), "far": (120, 1000)}, {**GRID, "objective": {"decode": 1.0}},
                   rounds=1, pass2=True)
    ref = [r[0] for r in con.execute("SELECT probe FROM explore_measure WHERE candidate_id=?", (ids["reference"],))]
    far = [r[0] for r in con.execute("SELECT probe FROM explore_measure WHERE candidate_id=?", (ids["far"],))]
    assert ref[:5] == ["load", "first", "decode:short", "long", "end"]
    assert "prefill:4096" in ref and "prefill:16384" in ref
    assert "prefill:32768" in far
