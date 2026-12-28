"""Later pass-1 rounds: a comparison gets another round while it may still hide a gain that matters (1%), judged against
how much two candidates' speeds differ from round to round in earlier studies on this GPU and in the study itself
(`explore_race.engine_spread`, `own_spread`, stored in the run's spec as `compare`). When that history is missing, every
candidate still in the race runs every round, so a noisy engine cannot pick the wrong config. Rounds run through
`explore._run_stage` against the stub server of test_explore_passes."""
import json
import math
import random

import pytest

from conftest import new_db
from evalkit import explore, explore_race, migrations, runner
from tests.test_explore_passes import DIST, PARAMS, Quiet, Srv, out, probes

PASS1 = ["load", "first", "decode:short", "long", "prefill:16384", "end"]
OBJECTIVE = {"decode": 1.0, "prefill": {16384: 0.5}}


def history(sd=0.0044, candidates=20, engine="llama-server"):
    """A run spec's `compare`: two candidates' difference varied by `sd` over `candidates` candidates."""
    return {"gain": explore_race.GAIN, "z": explore_race.Z, "max_rounds": explore_race.MAX_ROUNDS,
            "min_candidates": explore_race.NOISE_MIN, "gpus": ["RTX"],
            "engines": {engine: {"sd": sd, "candidates": candidates}}}


PLANNED = {"consider": ["a"], "objective": OBJECTIVE, "compare": history(), "beat_noise": True}
GRID = {"objective": OBJECTIVE, "compare": history(), "beat_noise": True}
SHORT = {**PLANNED, "compare": history(candidates=explore_race.NOISE_MIN - 1)}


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

    def go(cands, study, rounds=2, stage_no=1, run_id=None, pass2=False, earlier=()):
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
        before = [{"group": "g", "name": n, "cfg": {"engine": "llama-server"}} for n in earlier]
        assert explore._run_stage(con, tmp_path, run_id, study, sc, stage_no, rounds, PARAMS, earlier=before) == "done"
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


def d(merit):
    """The decode speed that gives this weighted speed, at the reference's prefill speed (reference: 100 tok/s)."""
    return 100 * merit ** 1.5


def rows_of(con, run_id):
    return {r["name"]: r for r in explore.summary(con, run_id)["groups"]["g"]["rows"]}


def rounds_of(con, run_id):
    return {n: r["rounds"] for n, r in rows_of(con, run_id).items()}


def picked(con, run_id):
    """The candidate the speeds prefer, before quality is known: these stubs are not scored."""
    return explore.ranking(list(rows_of(con, run_id).values()), objective=OBJECTIVE)[0]["name"]


@pytest.mark.parametrize("study", [PLANNED, GRID], ids=["planned", "grid"])
def test_a_gain_of_1_percent_wins_once_rounds_have_shown_it(con, stage, study):
    run_id, ids = stage({"reference": (100, 1000), "a": (d(1.011), 1000)}, study)
    assert rounds_of(con, run_id) == {"reference": 2, "a": 2} and picked(con, run_id) == "a"
    assert probes(con, ids["a"], 2) == PASS1


def test_a_close_call_gets_more_rounds_than_the_study_asks_for(con, stage):
    # +0.7%: after two rounds the margin is 0.75%, after three 0.61%
    run_id, ids = stage({"reference": (100, 1000), "a": (d(1.007), 1000)}, PLANNED)
    assert rounds_of(con, run_id) == {"reference": 3, "a": 3} and picked(con, run_id) == "a"


def test_an_option_stops_when_a_gain_of_1_percent_is_ruled_out(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "same": (100, 1000)}, PLANNED)
    assert rounds_of(con, run_id)["same"] == 2 and out(con, ids["same"])[0] == 2
    assert picked(con, run_id) == "reference"


def test_a_clear_gain_and_a_clear_loss_run_one_round(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "fast": (d(1.05), 1000), "slow": (d(0.97), 1000)}, PLANNED)
    assert rounds_of(con, run_id) == {"reference": 1, "fast": 1, "slow": 1}
    assert out(con, ids["slow"])[0] == 1 and picked(con, run_id) == "fast"


def test_two_close_options_far_ahead_of_the_reference_are_compared_with_each_other(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "a": (d(1.10), 1000), "b": (d(1.115), 1000)}, GRID)
    assert rounds_of(con, run_id) == {"reference": 2, "a": 2, "b": 2} and picked(con, run_id) == "b"


def test_a_comparison_that_never_settles_stops_at_the_last_round_and_the_reference_stays(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "a": ([d(1.02), d(0.99)] * 3, 1000)}, PLANNED)
    assert rounds_of(con, run_id)["a"] == explore_race.MAX_ROUNDS
    assert picked(con, run_id) == "reference" and out(con, ids["a"])[0] == explore_race.MAX_ROUNDS


def test_what_moves_both_candidates_in_a_round_cancels(con, stage):
    run_id, ids = stage({"reference": ([100, 95], 1000), "a": ([d(1.02), 0.95 * d(1.02)], 1000)}, PLANNED)
    a, ref = rows_of(con, run_id)["a"], rows_of(con, run_id)["reference"]
    assert explore.gain(a, ref) == pytest.approx(0.02) and picked(con, run_id) == "a"


def test_a_study_noisier_than_the_history_widens_its_own_margin(con, stage):
    run_id, _ = stage({"reference": (100, 1000), "a": ([d(1.02), d(0.99)], 1000)}, PLANNED)
    assert rows_of(con, run_id)["a"]["compare"]["sd"] > history()["engines"]["llama-server"]["sd"]


def test_a_combination_gets_its_extra_rounds_together_with_the_reference(con, tmp_path, monkeypatch, stage):
    first = {"reference": (100, 1000), "a": (d(1.05), 1000)}
    run_id, ids = stage(first, PLANNED)
    assert rounds_of(con, run_id) == {"reference": 1, "a": 1}
    stage({"a+b": (d(1.06), 1000)}, PLANNED, stage_no=2, run_id=run_id, earlier=first)
    # +1% over a: both sides of the comparison and the reference run, until it is settled
    assert rounds_of(con, run_id) == {"reference": 2, "a": 2, "a+b": 2} and picked(con, run_id) == "a+b"


def test_a_study_of_one_round_stays_at_one(con, stage):
    run_id, _ = stage({"reference": (100, 1000), "a": (d(1.007), 1000)}, PLANNED, rounds=1)
    assert rounds_of(con, run_id) == {"reference": 1, "a": 1}


def test_an_engine_without_enough_history_runs_every_round(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "far": (120, 1000)}, SHORT)
    assert order(con, run_id, 2) == ["far", "reference"]   # reversed
    assert order(con, run_id, 3) == []


def test_without_enough_history_the_margin_stays_3_percent(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "a": (103, 1000)}, SHORT)   # 1.020 on the objective
    assert rows_of(con, run_id)["a"]["rounds"] == 2 and picked(con, run_id) == "reference"


@pytest.mark.parametrize("study", [PLANNED, SHORT], ids=["spread", "no history"])
def test_a_group_whose_only_candidate_left_is_its_reference_runs_no_more_rounds(con, stage, study):
    run_id, ids = stage({"reference": (100, 1000), "slow": (90, 1000)}, study)
    assert out(con, ids["slow"])[0] == 1 and order(con, run_id, 2) == []


def test_a_resumed_study_keeps_the_decisions(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "far": (120, 1000)}, PLANNED)
    before = con.execute("SELECT COUNT(*) FROM explore_measure").fetchone()[0]
    stage({"reference": (100, 1000), "far": (d(1.007), 1000)}, PLANNED, run_id=run_id)   # now it would be close
    assert con.execute("SELECT COUNT(*) FROM explore_measure").fetchone()[0] == before


def test_a_study_interrupted_in_an_extra_round_goes_on_there(con, stage):
    cands = {"reference": (100, 1000), "a": (d(1.007), 1000)}
    run_id, ids = stage(cands, PLANNED)
    con.execute("DELETE FROM explore_measure WHERE round=3 AND candidate_id=?", (ids["reference"],))   # stopped there
    con.commit()
    stage(cands, PLANNED, run_id=run_id)
    assert rounds_of(con, run_id) == {"reference": 3, "a": 3}
    assert order(con, run_id, 3) == ["a", "reference"]   # a did not run again


def test_progress_counts_the_extra_rounds(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "a": (d(1.007), 1000)}, PLANNED)
    p = explore.progress(con, run_id)
    assert p["starts_done"] == p["starts_total"] == 6


# a run whose spec holds a `noise` instead (started before runs stored a `compare`) keeps its pick in the report
OLD = {"objective": OBJECTIVE, "noise": {"min_candidates": explore_race.NOISE_MIN, "engines": {"llama-server": {
    k: {"max": 0.018, "candidates": 20} for k in ("decode", "long", "prefill:16384")}}}}


@pytest.mark.parametrize("merit, beat, pick", [(1.011, True, "reference"), (1.02, True, "a"), (1.02, False, "reference")])
def test_an_old_run_keeps_its_margin(con, stage, merit, beat, pick):
    run_id, ids = stage({"reference": (100, 1000), "a": (d(merit), 1000)}, {**OLD, "beat_noise": beat})
    assert picked(con, run_id) == pick


def test_value_noise_needs_enough_candidates_for_every_speed_the_objective_reads():
    noise = OLD["noise"]
    assert explore_race.value_noise(noise, "llama-server", OBJECTIVE) == 0.018
    assert explore_race.value_noise(noise, "llama-server", {"decode": 1.0, "prefill": {32768: 1}}) is None
    assert explore_race.value_noise(noise, "strata", OBJECTIVE) is None


def row(name, paces, sd=0.0044, ref=False):
    c = {**history(), "sd": sd}
    return {"name": name, "pace": dict(enumerate(paces, 1)), "compare": c, "merit": math.exp(sum(paces) / len(paces)),
            "is_reference": ref}


@pytest.mark.parametrize("true, least, most", [(0.0, 0, 0.04), (0.01, 0.94, 1), (0.02, 0.99, 1)])
def test_the_rule_finds_1_percent_and_rarely_invents_a_gain(true, least, most):
    """The numbers DESIGN.md gives for the rule, on llama.cpp's spread."""
    rng, wins, trials = random.Random(1), 0, 600
    for _ in range(trials):
        a, b = [], []
        for _ in range(explore_race.MAX_ROUNDS):
            a.append(math.log(1 + true) + rng.gauss(0, 0.0044))
            b.append(0.0)
            x, y = row("a", a), row("reference", b, ref=True)
            if not explore.could_gain(x, y):
                break
        wins += explore.improves(x, y)
    assert least <= wins / trials <= most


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


def test_engine_spread_is_how_much_a_difference_varies_between_rounds_on_the_same_gpu(con):
    _past_run(con, "RTX", {"a": [(100, 100, 1000), (101, 101, 1000)], "b": [(80, 80, 800), (80, 80, 800)],
                           "one round": [(100, 50, 1000)]})
    _past_run(con, "other", {"c": [(100, 50, 1000), (150, 50, 1000)]})
    s = explore_race.engine_spread(con, ["RTX"], {"decode": 1.0})["llama-server"]
    # a's two rounds are ln(1.01) apart: a variance of ln(1.01)**2 / 2 over 1 of 2 degrees of freedom, twice for a difference
    assert s == {"sd": pytest.approx(math.log(1.01) / math.sqrt(2), abs=1e-6), "candidates": 2}


def test_one_odd_round_does_not_set_the_spread(con):
    _past_run(con, "RTX", {**{f"c{i}": [(100, 100, 1000), (100.3, 100.3, 1000)] for i in range(29)},
                           "odd": [(100, 100, 1000), (102, 102, 1000)]})
    assert explore_race.engine_spread(con, ["RTX"], {"decode": 1.0})["llama-server"]["sd"] < 0.005


def test_a_round_without_its_end_snapshot_is_not_history(con):
    _past_run(con, "RTX", {"a": [(100, 50, 1000), (150, 50, 1000)]})
    con.execute("DELETE FROM explore_measure WHERE round=2 AND probe='end'")
    assert explore_race.engine_spread(con, ["RTX"], OBJECTIVE) == {}


def test_a_new_run_stores_what_it_compares_with_and_rounds_say_so(queue_root, monkeypatch, capsys):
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
    assert spec["compare"] == explore_race.compare_spec(con, ["RTX"], spec.get("objective"))
    assert spec["compare"]["engines"]["llama-server"]["candidates"] == 1 and "noise" not in spec
    assert "rounds after the first" in capsys.readouterr().out
