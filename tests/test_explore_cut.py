"""The check within a round (`explore.cut`): once a candidate's probes the study's objective reads are measured, a
candidate that cannot win stops there. Its end snapshot is stored, so its round counts, and it skips `dist`, the other
prefill depths and the recall task. (A candidate's first round leaves out the depths deeper than the objective's:
test_explore_depths.) Each candidate's round runs through `explore._run_stage` against a stub server
whose speeds come from the candidate's setup; a temporary database holds the rows."""
import json
import types

import pytest

from evalkit import explore, migrations, runner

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
            buffers=lambda log: {}, distributions=True, cache_control=True,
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
    return migrations.migrated(tmp_path / "e.sqlite")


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
        {"probe": "recall", "rep": 1, "status": "ok", "extra": {"passed": True}}))
    monkeypatch.setattr(runner, "Server", lambda spec, *a, **k: Srv(spec))
    monkeypatch.setattr(runner, "Sampler", Quiet)
    state = {}

    def go(cands, study, rounds=1, stage_no=1, run_id=None, recall=False):
        if run_id is None:
            run_id = con.execute("INSERT INTO explore_run(study, study_hash, spec, rounds, started_at, status)"
                                 " VALUES ('s', 'h', ?, ?, 0, 'running')", (json.dumps(study), rounds)).lastrowid
        ids = state.setdefault(run_id, {})
        for i, (name, spec) in enumerate(cands.items()):
            if name not in ids:
                ids[name] = con.execute(
                    "INSERT INTO explore_candidate(explore_run_id, grp, name, axes, is_reference, stage, spec)"
                    " VALUES (?, 'g', ?, ?, ?, ?, ?)", (run_id, name, json.dumps({} if i == 0 and stage_no == 1 else
                                                                                 {n: "on" for n in name.split("+")}),
                                                      int(i == 0 and stage_no == 1), stage_no, None)).lastrowid
        con.commit()
        reg = {("g", n): (ids[n], {"launch": {}, "decode": v[0], "prefill": v[1], "fail_decode": len(v) > 2 and v[2]})
               for n, v in cands.items()}
        monkeypatch.setattr(explore, "_register", lambda *a, **k: reg)
        sc = [{"group": "g", "name": n, "is_reference": int(i == 0 and stage_no == 1), "recall": recall}
              for i, n in enumerate(cands)]
        assert explore._run_stage(con, tmp_path, run_id, study, sc, stage_no, rounds, PARAMS) == "done"
        return run_id, ids
    return go


def probes(con, cid, rnd=1):
    return [r[0] for r in con.execute("SELECT probe FROM explore_measure WHERE candidate_id=? AND round=? ORDER BY id",
                                      (cid, rnd))]


def not_cut(con, cid):
    """The candidate ran its whole round, and the check did not stop it (the race after the round still may)."""
    why = out(con, cid)[1] or ""
    return probes(con, cid) == FIRST and not why.startswith("cut after")


def out(con, cid):
    return tuple(con.execute("SELECT out_after_round, out_reason FROM explore_candidate WHERE id=?", (cid,)).fetchone())


PLANNED = {"consider": ["a", "b"], "ignore_ram": True, "objective": OBJECTIVE}
GRID = {"ignore_ram": True, "objective": OBJECTIVE}
FULL = ["load", "first", "decode:short", "long", "prefill:16384", "dist", "prefill:4096", "prefill:32768", "end"]
FIRST = [p for p in FULL if p != "prefill:32768"]   # a candidate's first round in a racing study: no deep depth


def test_the_probes_the_objective_reads_come_first_then_dist_and_the_other_depths(con, stage):
    _, ids = stage({"reference": (100, 1000), "a": (110, 1000)}, PLANNED)
    assert probes(con, ids["reference"]) == FULL and probes(con, ids["a"]) == FIRST
    assert out(con, ids["a"]) == (None, None)


def test_an_option_slower_than_the_reference_stops_after_the_objectives_probes_and_its_round_counts(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "a": (95, 1000)}, {**PLANNED, "rounds": 2}, rounds=2)
    assert probes(con, ids["a"]) == ["load", "first", "decode:short", "long", "prefill:16384", "end"]
    assert probes(con, ids["a"], 2) == []
    rnd, why = out(con, ids["a"])
    assert rnd == 1 and why.startswith("cut after decode, long, prefill:16384 in round 1: not clearly faster")
    row = next(r for r in explore.summary(con, run_id)["groups"]["g"]["rows"] if r["name"] == "a")
    assert row["rounds"] == 1 and row["merit"] < 1
    assert explore.summary(con, run_id)["groups"]["g"]["pick"]["name"] == "reference"


def test_a_cut_candidate_skips_the_recall_task(con, stage):
    _, ids = stage({"reference": (100, 1000), "kv": (95, 1000), "fast": (120, 1000)}, PLANNED, recall=True)
    assert probes(con, ids["reference"])[-1] == probes(con, ids["fast"])[-1] == "recall"
    assert probes(con, ids["kv"])[-1] == "end"


def test_an_option_within_the_tie_margin_of_the_reference_stops_too(con, stage):
    _, ids = stage({"reference": (100, 1000), "a": (102, 1000)}, PLANNED)
    assert out(con, ids["a"])[0] == 1 and "as fast within noise" in out(con, ids["a"])[1]


def test_slower_decode_but_faster_prefill_is_not_cut(con, stage):
    _, ids = stage({"reference": (100, 1000), "a": (94, 1400)}, PLANNED)
    assert probes(con, ids["a"]) == FIRST and out(con, ids["a"]) == (None, None)


def test_without_an_objective_the_check_reads_decode_and_long_before_any_depth(con, stage):
    _, ids = stage({"reference": (100, 1000), "a": (95, 2000)}, {"consider": ["a"], "ignore_ram": True})
    assert probes(con, ids["a"]) == ["load", "first", "decode:short", "long", "end"]
    assert out(con, ids["a"])[1].startswith("cut after decode, long in round 1")


def test_with_ram_counted_nothing_is_cut(con, stage):
    _, ids = stage({"reference": (100, 1000), "a": (80, 1000)}, {"consider": ["a"], "objective": OBJECTIVE})
    assert not_cut(con, ids["a"])


def test_without_racing_nothing_is_cut(con, stage):
    _, ids = stage({"reference": (100, 1000), "a": (80, 1000)}, {**PLANNED, "race": False})
    assert probes(con, ids["a"]) == FULL and out(con, ids["a"]) == (None, None)


def test_no_cut_when_the_reference_failed_a_probe_the_objective_reads(con, stage):
    _, ids = stage({"reference": (100, 1000, True), "a": (80, 1000)}, PLANNED)
    assert not_cut(con, ids["a"])


def test_no_cut_when_the_candidate_failed_a_probe_the_objective_reads(con, stage):
    _, ids = stage({"reference": (100, 1000), "a": (80, 1000, True)}, PLANNED)
    assert not_cut(con, ids["a"])


def test_the_reference_is_never_cut(con, stage):
    _, ids = stage({"reference": (100, 1000), "a": (200, 1000)}, {**PLANNED, "rounds": 2}, rounds=2)
    assert probes(con, ids["reference"], 2)[-1] == "end" and out(con, ids["reference"]) == (None, None)


def test_a_resumed_study_keeps_the_cut(con, stage):
    run_id, ids = stage({"reference": (100, 1000), "a": (95, 1000)}, PLANNED, rounds=1)
    before = (probes(con, ids["a"]), out(con, ids["a"]))
    stage({"reference": (100, 1000), "a": (150, 1000)}, PLANNED, rounds=2, run_id=run_id)   # now it would win
    assert (probes(con, ids["a"]), out(con, ids["a"])) == before and probes(con, ids["a"], 2) == []


def test_outside_stage_one_of_a_planned_study_only_a_trusted_candidate_that_beats_it_cuts_it(con, stage):
    _, ids = stage({"reference": (100, 1000), "fast": (130, 1000), "slower": (115, 1000), "close": (128, 1000),
                    "par": (101, 1000)}, GRID)
    assert out(con, ids["fast"]) == (None, None) and probes(con, ids["close"]) == FIRST
    assert out(con, ids["slower"])[1].startswith("cut after decode, long, prefill:16384 in round 1: beaten by fast")
    assert out(con, ids["par"])[1].startswith("cut after") and "beaten by fast" in out(con, ids["par"])[1]


def test_a_grid_candidate_not_clearly_faster_than_the_reference_but_beaten_by_nobody_runs_its_round(con, stage):
    _, ids = stage({"reference": (100, 1000), "par": (101, 1000)}, GRID)
    assert not_cut(con, ids["par"]) and out(con, ids["par"])[1].startswith("same as reference")


def test_eliminate_and_the_cut_share_one_rule(monkeypatch, con, stage):
    seen = []
    real = explore.beaten_by
    monkeypatch.setattr(explore, "beaten_by", lambda *a, **k: seen.append(1) or real(*a, **k))
    stage({"reference": (100, 1000), "a": (120, 1000)}, GRID)
    assert len(seen) == 2   # once in the check of `a`, once in the race after the round
