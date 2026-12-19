"""Seconds per agent turn (PLAN-explore-shorter.md, section 9 and step 8): a study whose objective is `turn` ranks on
the modelled time of an agent turn, new input at the speed of prompt processing on a cached prefix plus output at
the speed of decoding at that depth, with the turn mix of the agent tasks' answers or the study's own. The turn
probe measures both speeds in one request; the mix is stored with the run, so a resumed run keeps it."""
import json

import pytest
import yaml

from evalkit import explore, explore_plan, migrations, runner, specs
from test_explore_cut import PARAMS, Quiet, Srv, out, probes, stage  # noqa: F401  (fixture)

TURN = {**explore.TURN, "depth": 1000, "new_tokens": 100, "out_tokens": 50}


@pytest.fixture
def con(tmp_path):
    return migrations.migrated(tmp_path / "e.sqlite")


# ---------- the objective ----------

def row(prompt_tps, gen_tps):
    return {"turn": {"prompt_tps": prompt_tps, "gen_tps": gen_tps}}


def test_faster_prefill_wins_an_input_heavy_mix_and_loses_an_output_heavy_one():
    ref, cand = row(1000, 50), row(1500, 46)   # prompt processing 50% faster, decode 8% slower
    reads = {"turn": {"new_tokens": 8000, "out_tokens": 300}}
    writes = {"turn": {"new_tokens": 1000, "out_tokens": 2000}}
    assert explore.merit(cand, ref, reads) > 1 > explore.merit(cand, ref, writes)
    # the reference's seconds over the candidate's
    secs = lambda r, m: m["new_tokens"] / r["turn"]["prompt_tps"] + m["out_tokens"] / r["turn"]["gen_tps"]
    assert explore.merit(cand, ref, writes) == pytest.approx(secs(ref, writes["turn"]) / secs(cand, writes["turn"]))


def test_a_turn_not_measured_has_no_value():
    mix = {"turn": {"new_tokens": 1, "out_tokens": 1}}
    assert explore.merit({"turn": None}, row(1, 1), mix) is None
    assert explore.merit(row(1, None), row(1, 1), mix) is None


def test_the_noise_of_a_turn_is_that_of_its_two_speeds():
    turn = {"turn": {"new_tokens": 1, "out_tokens": 1}}
    assert explore_plan.objective_speeds(turn) == ["turn:prefill", "turn:decode"]
    noise = {"min_candidates": 1, "engines": {"e": {"turn:prefill": {"max": 0.02, "candidates": 3},
                                                     "turn:decode": {"max": 0.005, "candidates": 3}}}}
    assert explore_plan.value_noise(noise, "e", turn) == 0.02


# ---------- the study file ----------

def check(study, cfgs=None):
    study = {"name": "s", "description": "d", "groups": {"g": {"base": "b"}}, "axes": {"x": {"a": None}}, **study}
    return specs.check_study(study, names=explore_plan.VARS) + explore._limit_errors(study, cfgs)


def test_a_turn_objective_is_agent_or_a_mix_and_stands_alone():
    assert check({"objective": {"turn": "agent"}}) == []
    assert check({"objective": {"turn": {"new_tokens": 1000, "out_tokens": 2000}}}) == []
    assert any("goes without" in e for e in check({"objective": {"turn": "agent", "decode": 1.0}}))
    assert any("out_tokens" in e for e in check({"objective": {"turn": {"new_tokens": 1000}}}))
    assert any("agent" in e for e in check({"objective": {"turn": "sessions"}}))


def test_turn_probe_settings_need_a_turn_objective_and_room_in_the_context():
    assert any("probe.turn" in e for e in check({"probe": {"turn": {"depth": 8192}}}))
    cfgs = {"b": {"name": "b", "engine": "llama-server", "build": "/x", "model": {"file": "/m.gguf"},
                  "settings": {"context": 16384}}}
    errs = check({"objective": {"turn": "agent"}}, cfgs)
    assert any("too few for the turn probe" in e for e in errs), errs
    assert check({"objective": {"turn": "agent"}, "probe": {"turn": {"depth": 8192}}}, cfgs) == []


def test_only_a_turn_study_has_turn_probe_settings():
    assert "turn" not in explore.probe_params({"objective": {"decode": 1.0}})
    assert explore.probe_params({"objective": {"turn": "agent"}, "probe": {"turn": {"depth": 8192}}})["turn"] == \
        {**explore.TURN, "depth": 8192}


# ---------- the mix ----------

def answer(con, turns, new, out_, harness=True, status="ok", n=[0]):
    n[0] += 1
    k = n[0]
    cfg = con.execute("INSERT INTO config(name, created_at) VALUES (?, 0)", (f"c{k}",)).lastrowid
    cv = con.execute("INSERT INTO config_version(config_id, version, hash, spec, created_at) VALUES (?, 1, ?, '{}', 0)",
                     (cfg, f"h{k}")).lastrowid
    spec = {"id": f"agent.t{k}", **({"harness": {"module": "h2h2", "task": "a"}} if harness else {})}
    tv = con.execute("INSERT INTO task_version(task_id, version, hash, path, labels, spec, prompt, files, created_at)"
                     " VALUES (?, 1, ?, 'p', '[]', ?, 'x', '{}', 0)", (f"agent.t{k}", f"t{k}", json.dumps(spec))).lastrowid
    env = con.execute("INSERT INTO environment(hash, spec, created_at) VALUES (?, '{}', 0)", (f"e{k}",)).lastrowid
    run = con.execute("INSERT INTO run(suite, suite_spec, config_version_id, environment_id, params_hash, started_at)"
                      " VALUES ('agent', '{}', ?, ?, 'p', 0)", (cv, env)).lastrowid
    con.execute("INSERT INTO sample(run_id, task_version_id, config_version_id, params_hash, params, rep, status,"
                " request, started_at, extra) VALUES (?, ?, ?, 'p', '{}', 1, ?, '{}', 0, ?)",
                (run, tv, cv, status, json.dumps({"harness_record": {"turns": turns, "prompt_tokens": new,
                                                                     "tokens": out_}})))
    con.commit()


def test_the_mix_is_new_input_and_output_per_turn_over_the_agent_sessions(con):
    answer(con, 10, 10_000, 30_000)
    answer(con, 30, 50_000, 50_000)
    answer(con, 1, 5_000, 60_000)                      # one turn: a single answer, not an agent session
    answer(con, 20, 1, 1, status="error")              # a failed answer does not count
    answer(con, 20, 1, 1, harness=False)               # nor an answer outside a harness
    assert explore_plan.turn_mix(con) == {"new_tokens": 1500, "out_tokens": 2000, "sessions": 2, "turns": 40,
                                          "configs": 2}


def test_without_agent_sessions_a_study_names_its_own_mix(con):
    with pytest.raises(ValueError, match="new_tokens"):
        explore_plan.run_objective(con, {"objective": {"turn": "agent"}})
    own = explore_plan.run_objective(con, {"objective": {"turn": {"new_tokens": 5, "out_tokens": 7}}})
    assert own == {"turn": {"new_tokens": 5, "out_tokens": 7, "from": "study"}}
    assert explore_plan.run_objective(con, {"objective": {"decode": 1.0}}) == {"decode": 1.0}


# ---------- the probe ----------

class TurnSrv(Srv):
    """Srv, with the turn probe's request: prompt processing at the setup's `prefill` speed, reusing the cached
    prefix unless `no_cache`."""
    def chat(self, body, timeout):
        if "### new_file.py" not in body["messages"][0]["content"]:
            return super().chat(body, timeout)
        new = TURN["new_tokens"] * (5 if self.spec.get("no_cache") else 1)
        return {"choices": [{"message": {"content": "def f(): ..."}}],
                "timings": {"prompt_n": new, "predicted_n": 50, "prompt_per_second": self.spec["prefill"],
                            "predicted_per_second": self.spec["decode"]}}


@pytest.fixture
def turn_stage(stage, monkeypatch):
    """`stage`, with {name: (decode, prefill)} the speeds of the turn probe too."""
    monkeypatch.setattr(runner, "Server", lambda spec, *a, **k: TurnSrv(spec))
    monkeypatch.setattr(explore, "code_text", lambda root: "def g(x):\n    return x\n" * 500)
    monkeypatch.setitem(PARAMS, "turn", TURN)
    return stage


MIX = {"turn": {"new_tokens": 1000, "out_tokens": 2000, "from": "study"}}
PLANNED = {"consider": ["a"], "ignore_ram": True, "objective": MIX}


def test_the_turn_probe_comes_first_and_a_loser_is_cut_after_it(con, turn_stage):
    # a: decode 20% slower, prompt processing twice as fast; on an output-heavy mix it loses
    run_id, ids = turn_stage({"reference": (100, 1000), "a": (80, 2000)}, PLANNED)
    assert probes(con, ids["reference"])[:5] == ["load", "first", "turn:prefix", "turn", "decode:short"]
    assert probes(con, ids["a"]) == ["load", "first", "turn:prefix", "turn", "end"]
    assert out(con, ids["a"])[1].startswith("cut after turn in round 1: not clearly faster")
    rows = {r["name"]: r for r in explore.summary(con, run_id)["groups"]["g"]["rows"]}
    assert rows["a"]["turn"]["seconds"] == pytest.approx(1000 / 2000 + 2000 / 80)
    assert rows["a"]["merit"] == pytest.approx((1000 / 1000 + 2000 / 100) / (1000 / 2000 + 2000 / 80))


def test_the_same_candidate_wins_on_an_input_heavy_mix(con, turn_stage):
    reads = {**PLANNED, "objective": {"turn": {"new_tokens": 20_000, "out_tokens": 300, "from": "study"}}}
    run_id, ids = turn_stage({"reference": (100, 1000), "a": (80, 2000)}, reads)
    assert out(con, ids["a"]) == (None, None)
    rows = {r["name"]: r for r in explore.summary(con, run_id)["groups"]["g"]["rows"]}
    assert rows["a"]["merit"] > 1 + explore.TIE


def test_the_turn_reads_its_new_input_on_the_cached_prefix(con, turn_stage):
    _, ids = turn_stage({"reference": (100, 1000)}, {"ignore_ram": True, "objective": MIX})
    prefix, turn = con.execute("SELECT prompt, status FROM (SELECT probe, status, prompt_tokens AS prompt FROM"
                               " explore_measure WHERE candidate_id=? AND probe LIKE 'turn%' ORDER BY id)",
                               (ids["reference"],)).fetchall()
    assert turn["status"] == "ok" and turn["prompt"] == TURN["new_tokens"]


def test_no_reuse_of_the_prefix_is_stored_as_an_error(con, turn_stage, monkeypatch):
    monkeypatch.setattr(runner, "Server", lambda spec, *a, **k: TurnSrv({**spec, "no_cache": True}))
    _, ids = turn_stage({"reference": (100, 1000)}, {"ignore_ram": True, "objective": MIX})
    status, error = con.execute("SELECT status, error FROM explore_measure WHERE candidate_id=? AND probe='turn'",
                                (ids["reference"],)).fetchone()
    assert status == "error" and "did not reuse the cached prefix" in error


def test_round_speeds_read_the_turn(con, turn_stage):
    _, ids = turn_stage({"reference": (100, 1000)}, {"ignore_ram": True, "objective": MIX})
    per = explore_plan.round_speeds(con, [ids["reference"]])[ids["reference"]][1]
    assert per["turn:prefill"] == 1000 and per["turn:decode"] == 100


# ---------- stored with the run ----------

@pytest.fixture
def turn_queue(queue_root, monkeypatch):
    rq = queue_root
    (rq.ROOT / "configs" / "base.yaml").write_text(yaml.safe_dump(
        {"engine": "llama-server", "build": "/x/llama-server", "model": {"file": "/x/m.gguf"},
         "settings": {"context": 65536}}))
    (rq.ROOT / "explore" / "turns.yaml").write_text(yaml.safe_dump(
        {"description": "turns", "groups": {"g": {"base": "base"}}, "axes": {"x": {"a": None}},
         "objective": {"turn": "agent"}, "rounds": 1}))
    monkeypatch.setattr(explore, "_register", lambda *a, **k: {})
    return rq


class Started(Exception):
    pass


def test_a_run_stores_its_mix_and_a_resumed_run_keeps_it(turn_queue, monkeypatch, capsys):
    rq = turn_queue
    mixes = iter([{"new_tokens": 1000, "out_tokens": 2000, "sessions": 3, "turns": 30, "configs": 1},
                  {"new_tokens": 9000, "out_tokens": 100, "sessions": 9, "turns": 90, "configs": 2}])
    monkeypatch.setattr(explore_plan, "turn_mix", lambda con: next(mixes))
    seen = []

    def stage(con, root, run_id, study, cands, stage_no, rounds, params, *a, **k):
        seen.append((study["objective"], params["turn"]))
        raise Started
    monkeypatch.setattr(explore, "_run_stage", stage)
    con = migrations.db.connect(rq.db_file())
    with pytest.raises(Started):
        explore.run(con, rq.ROOT, "turns")
    assert "1000 new input and 2000 output tokens per turn, from 3 agent sessions" in capsys.readouterr().out
    spec = json.loads(con.execute("SELECT spec FROM explore_run WHERE study='turns'").fetchone()["spec"])
    assert spec["objective"]["turn"]["new_tokens"] == 1000 and spec["probe"]["turn"] == explore.TURN
    with pytest.raises(Started):
        explore.run(con, rq.ROOT, "turns")   # later answers would give another mix: the run keeps its own
    assert seen[1] == seen[0] and seen[0][0]["turn"]["out_tokens"] == 2000
    assert con.execute("SELECT COUNT(*) FROM explore_run WHERE study='turns'").fetchone()[0] == 1
