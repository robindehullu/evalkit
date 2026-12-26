"""Later pass-1 rounds: after round 1, a candidate runs again only where one more round can change a decision,
judged against how much its engine's speeds moved between two rounds in earlier studies on this GPU
(`explore_race.engine_noise`, stored in the run's spec as `noise`). When that history is missing, every candidate
still in the race runs every round, so a noisy engine cannot pick the wrong config. Rounds run through
`explore._run_stage` against the stub server of test_explore_passes."""
import json

import pytest

from conftest import new_db
from evalkit import explore, explore_plan, explore_race, migrations, runner
from tests.test_explore_passes import DIST, PARAMS, Quiet, Srv, out, probes

PASS1 = ["load", "first", "decode:short", "long", "prefill:16384", "end"]
OBJECTIVE = {"decode": 1.0, "prefill": {16384: 0.5}}


def history(noise=0.01, candidates=20, engine="llama-server"):
    """A run spec's `noise`: every speed the objective reads moved at most `noise` over `candidates` candidates."""
    speeds = {k: {"max": noise, "candidates": candidates} for k in ("decode", "long", "prefill:16384")}
    return {"gpus": ["RTX"], "min_candidates": explore_race.NOISE_MIN, "engines": {engine: speeds}}


PLANNED = {"consider": ["a"], "objective": OBJECTIVE, "noise": history()}
GRID = {"objective": OBJECTIVE, "noise": history()}


@pytest.fixture
def con(tmp_path):
    return new_db(tmp_path / "e.sqlite")


@pytest.fixture
def stage(con, tmp_path, monkeypatch):
    """Run one stage over candidates {name: (decode, prefill)}, a value or a list with one value per start; in stage 1
    the first is the reference. Returns the run id and the candidate ids by name."""
    nothing = dict.fromkeys(("rss_mib", "rss_anon_mib", "rss_file_mib", "vram_mib", "ram_used_mib", "resident_mib"), 0)
    monkeypatch.setattr(explore, "snapshot", lambda srv, spec: {**nothing, "rss_mib": 10_000, "extra": {}})
    monkeypatch.setattr(explore, "long_text", lambda root: "text " * 2000)
    monkeypatch.setattr(explore, "measure_dist", lambda pr, srv, root, params: pr.store(
        {"probe": "dist", "rep": 1, "status": "ok", "extra": DIST}))
    starts = {}

    def server(spec, *a, **k):
        n = starts[spec["name"]] = starts.get(spec["name"], 0) + 1
        at = lambda v: v[min(n, len(v)) - 1] if isinstance(v, list) else v
        return Srv({**spec, "decode": at(spec["decode"]), "prefill": at(spec["prefill"])})
    monkeypatch.setattr(runner, "Server", server)
    monkeypatch.setattr(runner, "Sampler", Quiet)
    state = {}

    def go(cands, study, rounds=2, stage_no=1, run_id=None, pass2=False):
        if run_id is None:
            run_id = con.execute("INSERT INTO explore_run(study, study_hash, spec, rounds, started_at, status)"
                                 " VALUES ('s', 'h', ?, ?, 0, 'running')", (json.dumps(study), rounds)).lastrowid
        ids = state.setdefault(run_id, {})
        specs = {n: {"engine": "llama-server", "launch": {}, "name": n, "decode": v[0], "prefill": v[1]}
                 for n, v in cands.items()}
        for i, name in enumerate(cands):
            if name not in ids:
                ref = int(i == 0 and stage_no == 1)
                ids[name] = con.execute(
                    "INSERT INTO explore_candidate(explore_run_id, grp, name, axes, is_reference, stage, spec)"
                    " VALUES (?, 'g', ?, ?, ?, ?, ?)", (run_id, name, json.dumps({} if ref else {n: "on" for n in
                                                                                             name.split("+")}),
                                                      ref, stage_no, json.dumps(specs[name]))).lastrowid
        con.commit()
        reg = {("g", n): (ids[n], specs[n]) for n in cands}
        monkeypatch.setattr(explore, "_register", lambda *a, **k: reg)
        sc = [{"group": "g", "name": n, "is_reference": int(i == 0 and stage_no == 1),
               "cfg": {"engine": "llama-server"}} for i, n in enumerate(cands)]
        assert explore._run_stage(con, tmp_path, run_id, study, sc, stage_no, rounds, PARAMS) == "done"
        if pass2:
            monkeypatch.setattr(explore, "measure_dist", lambda pr, srv, root, params: pr.store(
                {"probe": "dist", "rep": 1, "status": "ok", "extra": DIST}))
            monkeypatch.setattr(explore, "long_text", lambda root: "text " * 2000)
            assert explore._pass2(con, tmp_path, run_id, study, sc, PARAMS) == "done"
        return run_id, ids
    return go


def order(con, run_id, rnd):
    """The candidates' names in the order they ran round rnd."""
    return [r[0] for r in con.execute(
        "SELECT c.name FROM explore_measure m JOIN explore_candidate c ON c.id = m.candidate_id WHERE"
        " c.explore_run_id=? AND m.round=? AND m.probe='load' ORDER BY m.id", (run_id, rnd))]


# merit = decode ratio ** (2/3) at the reference's prefill speed: the boundary of an option that helps is 1.03

def test_a_candidate_near_a_boundary_gets_round_2(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "near": (105.3, 1000)}, PLANNED)   # 1.035, noise 1%
    assert probes(con, ids["near"], 2) == PASS1
    assert order(con, run_id, 2) == ["reference", "near"]   # the reference first
    assert explore.summary(con, run_id)["groups"]["g"]["rows"][1]["rounds"] == 2


def test_a_candidate_far_from_every_boundary_does_not(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "far": (120, 1000)}, PLANNED)
    assert probes(con, ids["far"], 2) == [] and out(con, ids["far"]) == (None, None)
    assert order(con, run_id, 2) == ["reference"]
    assert explore.summary(con, run_id)["groups"]["g"]["rows"][1]["rounds"] == 1


def test_run_10s_two_options_that_helped_by_2_percent_more_than_the_boundary_run_one_round(con, stage):
    # drafter_type=none and kv_q8 at 1.051 and 1.09 the reference; llama.cpp moved at most 1.46% (prefill:16384)
    d = lambda m: round(100 * m ** 1.5, 3)
    run_id, ids = stage({"reference": (100, 1000), "drafter": (d(1.051), 1000), "kv": (d(1.09), 1000)},
                        {**PLANNED, "noise": history(0.0146)})
    assert probes(con, ids["drafter"], 2) == probes(con, ids["kv"], 2) == []
    assert order(con, run_id, 2) == ["reference"]


def test_the_reference_moving_more_than_the_noise_sends_every_survivor_to_round_2(con, stage):
    run_id, ids = stage({"reference": ([100, 104], 1000), "far": (120, 1000)}, PLANNED)
    assert order(con, run_id, 2) == ["reference", "far"]


def test_a_reference_moving_within_the_noise_does_not(con, stage):
    run_id, ids = stage({"reference": ([100, 100.5], 1000), "far": (120, 1000)}, PLANNED)
    assert order(con, run_id, 2) == ["reference"]


def test_an_engine_without_enough_history_runs_every_round(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "far": (120, 1000)},
                        {**PLANNED, "noise": history(candidates=explore_race.NOISE_MIN - 1)})
    assert order(con, run_id, 2) == ["far", "reference"]   # as before: reversed


def test_a_run_started_before_adaptive_rounds_runs_every_round(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "far": (120, 1000)},
                        {k: v for k, v in PLANNED.items() if k != "noise"})
    assert order(con, run_id, 2) == ["far", "reference"]


def test_a_group_whose_only_candidate_left_is_its_reference_runs_no_more_rounds(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "slow": (90, 1000)}, PLANNED)
    assert out(con, ids["slow"])[0] == 1 and order(con, run_id, 2) == []


def test_a_lone_reference_runs_no_more_rounds_without_history_too(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "slow": (90, 1000)}, {**PLANNED, "noise": history(candidates=0)})
    assert order(con, run_id, 2) == []


def test_a_resumed_study_keeps_the_decisions(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "far": (120, 1000)}, PLANNED)
    before = con.execute("SELECT COUNT(*) FROM explore_measure").fetchone()[0]
    stage({"reference": (100, 1000), "far": (105.3, 1000)}, PLANNED, run_id=run_id)   # now it would be near
    assert con.execute("SELECT COUNT(*) FROM explore_measure").fetchone()[0] == before


def test_a_study_interrupted_in_round_2_decides_the_same_when_resumed(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "near": (105.3, 1000)}, PLANNED)
    con.execute("DELETE FROM explore_measure WHERE round=2 AND candidate_id=?", (ids["near"],))   # stopped there
    con.commit()
    stage({"reference": (100, 1000), "near": (105.3, 1000)}, PLANNED, run_id=run_id)
    assert order(con, run_id, 2) == ["reference", "near"]   # the reference did not run again, near did


def test_a_pick_far_ahead_of_every_decision_skips_round_2(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "fast": (130, 1000)}, GRID)
    assert order(con, run_id, 2) == ["reference"]
    rows = {r["name"]: r for r in explore.summary(con, run_id)["groups"]["g"]["rows"]}
    assert rows["fast"]["rounds"] == 1


def test_the_round_rule_and_eliminate_share_one_rule(monkeypatch, con, stage):
    seen = []
    real = explore.race_out
    monkeypatch.setattr(explore, "race_out", lambda *a, **k: seen.append(1) or real(*a, **k))
    stage({"reference": (100, 1000), "far": (120, 1000)}, GRID)
    assert seen   # eliminate and near_boundary both decide through race_out


# ---------- beating the reference: another round, and the noise as the margin ----------

BEAT = {**PLANNED, "beat_noise": True}   # what a new run stores (noise 1%)


def rows_of(con, run_id):
    return {r["name"]: r for r in explore.summary(con, run_id)["groups"]["g"]["rows"]}


def picked(con, run_id):
    """The candidate the speeds prefer, before quality is known: these stubs are not scored."""
    return explore.ranking(list(rows_of(con, run_id).values()), objective=OBJECTIVE)[0]["name"]


@pytest.mark.parametrize("study", [BEAT, {**GRID, "beat_noise": True}], ids=["planned", "grid"])
def test_a_candidate_above_the_reference_within_the_noise_gets_round_2(con, stage, study):
    run_id, ids = stage({"reference": (100, 1000), "a": (100.5, 1000), "b": (90, 1000)}, study)
    assert sorted(order(con, run_id, 2)) == ["a", "reference"]
    assert picked(con, run_id) == "reference"   # 0.3% above is still within the noise


def test_a_gain_beyond_the_noise_wins_though_it_is_under_3_percent(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "a": (103, 1000)}, BEAT)   # 1.020 on the objective
    assert rows_of(con, run_id)["a"]["rounds"] == 2 and picked(con, run_id) == "a"


def test_a_gain_that_round_2_does_not_repeat_does_not_win(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "a": ([103, 97], 1000)}, BEAT)
    assert picked(con, run_id) == "reference"


def test_without_enough_history_the_margin_stays_3_percent(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "a": (103, 1000)}, {**BEAT, "noise": history(candidates=0)})
    assert rows_of(con, run_id)["a"]["rounds"] == 2 and picked(con, run_id) == "reference"


def test_a_noisy_engine_never_needs_more_than_3_percent(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "a": (108, 1000)}, {**BEAT, "noise": history(0.31)})   # 1.053
    assert picked(con, run_id) == "a"


def test_a_run_started_before_this_rule_keeps_the_3_percent_margin(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "a": (103, 1000)}, PLANNED)
    assert rows_of(con, run_id)["a"]["rounds"] == 1 and picked(con, run_id) == "reference"


# ---------- the history ----------

def _past_run(con, gpu, rows, engine="llama-server"):
    """An earlier study run on `gpu`: rows {name: [(decode, long, prefill16k) per complete round]}."""
    env = con.execute("INSERT INTO environment(hash, spec, created_at) VALUES (?, ?, 0)",
                      (f"h{gpu}{len(rows)}{engine}", json.dumps({"gpus": [{"name": gpu}]}))).lastrowid
    run_id = con.execute("INSERT INTO explore_run(study, study_hash, spec, rounds, started_at, status, environment_id)"
                         " VALUES ('old', 'h', '{}', 2, 0, 'done', ?)", (env,)).lastrowid
    for name, rounds in rows.items():
        cid = con.execute("INSERT INTO explore_candidate(explore_run_id, grp, name, axes, is_reference, spec)"
                          " VALUES (?, 'g', ?, '{}', 0, ?)", (run_id, name, json.dumps({"engine": engine}))).lastrowid
        for rnd, (dec, long, pre) in enumerate(rounds, 1):
            for probe, gen, prompt in (("decode:a", dec, None), ("decode:b", dec, None), ("long", long, None),
                                       ("prefill:16384", 5, pre), ("end", None, None)):
                con.execute("INSERT INTO explore_measure(candidate_id, round, probe, rep, status, gen_tps, prompt_tps)"
                            " VALUES (?, ?, ?, 1, 'ok', ?, ?)", (cid, rnd, probe, gen, prompt))
    con.commit()


def test_engine_noise_is_the_largest_change_between_two_rounds_on_the_same_gpu(con):
    _past_run(con, "RTX", {"a": [(100, 50, 1000), (101, 50, 990)], "b": [(80, 40, 800), (80, 40.4, 800)],
                           "one round": [(100, 50, 1000)]})
    _past_run(con, "other", {"c": [(100, 50, 1000), (150, 50, 1000)]})
    n = explore_race.engine_noise(con, ["RTX"])
    assert n == {"llama-server": {"decode": {"max": 0.01, "candidates": 2}, "long": {"max": 0.01, "candidates": 2},
                                  "prefill:16384": {"max": 0.01, "candidates": 2}}}


def test_a_round_without_its_end_snapshot_is_not_history(con):
    _past_run(con, "RTX", {"a": [(100, 50, 1000), (150, 50, 1000)]})
    con.execute("DELETE FROM explore_measure WHERE round=2 AND probe='end'")
    assert explore_race.engine_noise(con, ["RTX"]) == {}


def test_value_noise_needs_enough_candidates_for_every_speed_the_objective_reads(con):
    noise = history(0.01)
    noise["engines"]["llama-server"]["prefill:16384"] = {"max": 0.02, "candidates": 20}
    assert explore_race.value_noise(noise, "llama-server", OBJECTIVE) == 0.02
    assert explore_race.value_noise(noise, "llama-server", {"decode": 1.0}) == 0.01
    assert explore_race.value_noise(noise, "llama-server", {"decode": 1.0, "prefill": {32768: 1}}) is None
    assert explore_race.value_noise(noise, "strata", OBJECTIVE) is None
    noise["engines"]["llama-server"]["long"]["candidates"] = explore_race.NOISE_MIN - 1
    assert explore_race.value_noise(noise, "llama-server", OBJECTIVE) is None


def test_a_new_run_stores_the_noise_of_its_gpu_and_rounds_say_so(queue_root, monkeypatch, capsys):
    from evalkit import configs
    rq = queue_root

    class Started(Exception):
        pass

    def stage(*a, **k):
        raise Started
    monkeypatch.setattr(explore, "_run_stage", stage)
    monkeypatch.setattr(explore, "_register", lambda *a, **k: [])
    monkeypatch.setattr(configs, "environment", lambda: {"gpus": [{"name": "RTX"}]})
    con = migrations.db.connect(rq.db_file())
    _past_run(con, "RTX", {"a": [(100, 50, 1000), (101, 50, 1000)]})
    with pytest.raises(Started):
        explore.run(con, rq.ROOT, "grid", rounds=2)
    spec = json.loads(con.execute("SELECT spec FROM explore_run WHERE study = 'grid'").fetchone()["spec"])
    assert spec["noise"] == {"gpus": ["RTX"], "min_candidates": explore_race.NOISE_MIN,
                             "engines": explore_race.engine_noise(con, ["RTX"])}
    assert spec["noise"]["engines"]["llama-server"]["decode"] == {"max": 0.01, "candidates": 1}
    assert "rounds after the first" in capsys.readouterr().out
    assert spec["beat_noise"] is True
