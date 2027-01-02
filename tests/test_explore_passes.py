"""Pass 1 of a study measures what the objective reads. After that round, a candidate that cannot win stops:
in stage 1 of a planned study when it is not clearly faster than the reference, otherwise when a trusted
candidate beats it. Dist, the other depths and the recall task are pass 2, and only for those still in the
race. Each candidate's round runs through `explore._run_stage` against a stub server whose speeds come from
the candidate's setup; a temporary database holds the rows."""
import json
import types

import pytest

from conftest import new_db
from evalkit import explore, runner

DIST = {"warmup": 0, "tokens": [1, 2], "ids": [[1, 2], [1, 2]], "logprobs": [[-0.1, -3.0], [-0.1, -3.0]]}
OBJECTIVE = {"decode": 1.0, "prefill": {16384: 0.5}}
PARAMS = {**explore.PROBE, "cold": False, "reps": 1, "depths": [4096, 16384, 32768], "seed": 1,
          "speed_prompts": [["short", "p"]]}


class Srv:
    """A server answering at the setup's speeds: `decode` tok/s, `prefill` tok/s of prompt processing. With
    `fail_decode`, the decode probe's request fails (the long answer still gives a speed)."""
    base, pid, log, load_s = "http://127.0.0.1:9", None, None, 1.0

    def __init__(self, spec):
        self.spec = spec
        self.engine = types.SimpleNamespace(
            buffers=lambda log: {}, common_reply=lambda r: r, distributions=True, cache_control=True,
            tokenize=lambda cfg, texts, base=None: [[ord(c) for c in t] for t in texts],
            prefix_by_tokens=lambda cfg, text, n, base=None: text[:n])

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return None

    def chat(self, body, timeout):
        deep = "what kind of document" in body["messages"][0]["content"]
        if self.spec.get("fail_decode") and not deep and body["max_tokens"] == PARAMS["decode_tokens"]:
            raise runner.RequestRefused("refused")
        return {"choices": [{"message": {"content": "x"}}],
                "timings": {"prompt_n": 10, "predicted_n": 5, "predicted_per_second": self.spec["decode"],
                            "prompt_per_second": self.spec["prefill"] if deep else 500.0}}


class Quiet:
    """A sampler that reads no hardware."""
    def __init__(self, pid=None):
        pass

    start = stop = lambda self: None
    columns = lambda self: dict.fromkeys(("vram_peak_mib", "rss_peak_mib", "ram_used_peak_mib", "gpu_power_avg_w"))


@pytest.fixture
def con(tmp_path):
    return new_db(tmp_path / "e.sqlite")


@pytest.fixture
def stage(con, tmp_path, monkeypatch):
    """Run one stage of a study over candidates {name: (decode, prefill[, fail_decode])}; in stage 1 the first is
    the reference. Returns the run id and the candidate ids by name."""
    nothing = dict.fromkeys(("rss_mib", "rss_anon_mib", "rss_file_mib", "vram_mib", "ram_used_mib", "resident_mib"), 0)
    monkeypatch.setattr(explore, "snapshot", lambda srv, spec: {**nothing, "rss_mib": 10_000, "extra": {}})
    monkeypatch.setattr(explore, "long_text", lambda root: "text " * 2000)
    monkeypatch.setattr(explore, "measure_dist", lambda pr, srv, root, params: pr.store(
        {"probe": "dist", "rep": 1, "status": "ok", "extra": DIST}))
    monkeypatch.setattr(explore, "measure_recall", lambda pr, srv, spec, root: pr.store(
        {"probe": "recall", "rep": 1, "status": "ok", "extra": {"score": 1.0, "passed": True}}))
    monkeypatch.setattr(runner, "Server", lambda spec, *a, **k: Srv(spec))
    monkeypatch.setattr(runner, "Sampler", Quiet)
    state = {}

    def go(cands, study, rounds=1, stage_no=1, run_id=None, recall=False, pass2=False):
        if run_id is None:
            run_id = con.execute("INSERT INTO explore_run(study, study_hash, spec, rounds, started_at, status)"
                                 " VALUES ('s', 'h', ?, ?, 0, 'running')", (json.dumps(study), rounds)).lastrowid
        ids = state.setdefault(run_id, {})
        specs = {}
        for i, (name, spec) in enumerate(cands.items()):
            specs[name] = {"engine": "llama-server", "launch": {}, "decode": spec[0], "prefill": spec[1],
                           "fail_decode": len(spec) > 2 and spec[2]}
            if name not in ids:
                ids[name] = con.execute(
                    "INSERT INTO explore_candidate(explore_run_id, grp, name, axes, is_reference, stage, spec)"
                    " VALUES (?, 'g', ?, ?, ?, ?, ?)", (run_id, name, json.dumps({} if i == 0 and stage_no == 1 else
                                                                                 {n: "on" for n in name.split("+")}),
                                                      int(i == 0 and stage_no == 1), stage_no,
                                                      json.dumps(specs[name]))).lastrowid
        con.commit()
        reg = {("g", n): (ids[n], specs[n]) for n in cands}
        monkeypatch.setattr(explore, "_register", lambda *a, **k: reg)
        sc = [{"group": "g", "name": n, "is_reference": int(i == 0 and stage_no == 1), "recall": recall,
               "cfg": {"engine": "llama-server"}}
              for i, n in enumerate(cands)]
        assert explore._run_stage(con, tmp_path, run_id, study, sc, stage_no, rounds, PARAMS) == "done"
        if pass2:
            assert explore._pass2(con, tmp_path, run_id, study, sc, PARAMS) == "done"
            if study.get("race", True):
                explore.eliminate(con, run_id, rounds)
        return run_id, ids
    return go


def probes(con, cid, rnd=1):
    return [r[0] for r in con.execute("SELECT probe FROM explore_measure WHERE candidate_id=? AND round=? ORDER BY id",
                                      (cid, rnd))]


def out(con, cid):
    return tuple(con.execute("SELECT out_after_round, out_reason FROM explore_candidate WHERE id=?", (cid,)).fetchone())


PLANNED = {"consider": ["a", "b"], "objective": OBJECTIVE}
GRID = {"objective": OBJECTIVE}
PASS1 = ["load", "first", "decode:short", "long", "prefill:16384", "end"]


def test_pass_1_measures_only_the_probes_the_objective_reads(con, stage):
    _, ids = stage({"reference": (100, 1000), "a": (110, 1000)}, PLANNED)
    assert probes(con, ids["reference"]) == probes(con, ids["a"]) == PASS1
    assert out(con, ids["a"]) == (None, None)


def test_an_option_slower_than_the_reference_stops_after_pass_1_and_its_round_counts(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "a": (95, 1000)}, {**PLANNED, "rounds": 2}, rounds=2)
    assert probes(con, ids["a"]) == PASS1
    assert probes(con, ids["a"], 2) == []
    rnd, why = out(con, ids["a"])
    assert rnd == 1 and ("not clearly faster" in why or why.startswith("beaten by reference"))
    row = next(r for r in explore.summary(con, run_id)["groups"]["g"]["rows"] if r["name"] == "a")
    assert row["rounds"] == 1 and row["merit"] < 1
    assert explore.summary(con, run_id)["groups"]["g"]["pick"]["name"] == "reference"


def test_a_loser_skips_pass_2_and_a_survivor_gets_it(con, stage):
    _, ids = stage({"reference": (100, 1000), "kv": (95, 1000), "fast": (120, 1000)}, PLANNED,
                   recall=True, pass2=True)
    have = lambda cid: [r[0] for r in con.execute(
        "SELECT probe FROM explore_measure WHERE candidate_id=? ORDER BY id", (cid,))]
    assert "recall" in have(ids["reference"]) and "recall" in have(ids["fast"])
    assert "dist" in have(ids["fast"]) and "prefill:32768" in have(ids["fast"])
    assert "recall" not in have(ids["kv"]) and "dist" not in have(ids["kv"])
    assert probes(con, ids["kv"])[-1] == "end"


def test_an_option_within_the_tie_margin_of_the_reference_stops_too(con, stage):
    _, ids = stage({"reference": (100, 1000), "a": (102, 1000)}, PLANNED)
    assert out(con, ids["a"])[0] == 1 and "as fast within noise" in out(con, ids["a"])[1]


def test_slower_decode_but_faster_prefill_stays_in(con, stage):
    _, ids = stage({"reference": (100, 1000), "a": (94, 1400)}, PLANNED)
    assert probes(con, ids["a"]) == PASS1 and out(con, ids["a"]) == (None, None)


def test_without_an_objective_pass_1_reads_decode_and_long_before_any_depth(con, stage):
    _, ids = stage({"reference": (100, 1000), "a": (95, 2000)}, {"consider": ["a"]})
    assert probes(con, ids["a"]) == ["load", "first", "decode:short", "long", "end"]
    why = out(con, ids["a"])[1]
    assert "not clearly faster" in why or why.startswith("beaten by reference")


def test_without_racing_nothing_stops_after_pass_1(con, stage):
    _, ids = stage({"reference": (100, 1000), "a": (80, 1000)}, {**PLANNED, "race": False})
    assert probes(con, ids["a"]) == PASS1 and out(con, ids["a"]) == (None, None)


def test_no_prune_when_the_reference_failed_a_probe_the_objective_reads(con, stage):
    _, ids = stage({"reference": (100, 1000, True), "a": (80, 1000)}, PLANNED)
    # the race may still stop a clearly slower candidate; the stage-1 prune itself does not
    why = out(con, ids["a"])[1] or ""
    assert "not clearly faster" not in why


def test_no_prune_when_the_candidate_failed_a_probe_the_objective_reads(con, stage):
    _, ids = stage({"reference": (100, 1000), "a": (80, 1000, True)}, PLANNED)
    assert out(con, ids["a"])[0] is None or not (out(con, ids["a"])[1] or "").startswith("not clearly faster")


def test_the_reference_is_never_stopped(con, stage):
    _, ids = stage({"reference": (100, 1000), "a": (200, 1000)}, {**PLANNED, "rounds": 2}, rounds=2)
    assert probes(con, ids["reference"], 2)[-1] == "end" and out(con, ids["reference"]) == (None, None)


def test_a_resumed_study_keeps_the_prune(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "a": (95, 1000)}, PLANNED, rounds=1)
    before = (probes(con, ids["a"]), out(con, ids["a"]))
    stage({"reference": (100, 1000), "a": (150, 1000)}, PLANNED, rounds=2, run_id=run_id)   # now it would win
    assert (probes(con, ids["a"]), out(con, ids["a"])) == before and probes(con, ids["a"], 2) == []


def test_outside_stage_one_of_a_planned_study_a_trusted_candidate_that_beats_it_stops_it(con, stage):
    _, ids = stage({"reference": (100, 1000), "fast": (130, 1000), "slower": (115, 1000), "close": (128, 1000),
                    "par": (101, 1000)}, GRID, pass2=True)
    assert out(con, ids["fast"]) == (None, None)
    assert out(con, ids["slower"])[1].startswith("beaten by fast")
    assert out(con, ids["par"])[1].startswith("same as") or "beaten by" in (out(con, ids["par"])[1] or "")


def test_a_grid_candidate_not_clearly_faster_than_the_reference_but_beaten_by_nobody_is_a_duplicate(con, stage):
    _, ids = stage({"reference": (100, 1000), "par": (101, 1000)}, GRID, pass2=True)
    assert out(con, ids["par"])[1].startswith("same as reference")
