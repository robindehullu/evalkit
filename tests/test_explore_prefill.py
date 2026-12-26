"""The prefill probes of a study cut their prompt with the engine's own tokenizer, which reads the candidate's config
(where its program and model lie), not the resolved setup: there `build` is a commit and the paths are gone."""
import json

import pytest

from conftest import new_db
from evalkit import engines, explore, runner
from test_engines import files, scoring_setup   # noqa: F401 (fixtures: the engines' stub tokenizers)
from test_explore_passes import Quiet

import fake_model

DEPTHS = [20, 40]   # the objective reads the first (pass 1); the second is pass 2's


class Srv:
    """A server that answers at once, with the setup's real adapter."""
    base, pid, log, load_s = "http://127.0.0.1:9", None, None, 1.0
    asked = []

    def __init__(self, spec):
        self.engine = engines.of(spec)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return None

    def chat(self, body, timeout):
        self.asked.append(body["messages"][0]["content"])
        return {"choices": [{"message": {"content": "x"}}],
                "timings": {"prompt_n": 10, "predicted_n": 5, "predicted_per_second": 50.0, "prompt_per_second": 500.0}}


@pytest.mark.parametrize("engine", ["strata", "qengine"])
def test_both_passes_cut_the_prefill_prompt_with_the_engines_own_tokenizer(scoring_setup, tmp_path, monkeypatch,
                                                                                engine):
    monkeypatch.setenv("HOME", str(tmp_path))   # configs/*.yaml write their paths with ~
    cfg = json.loads(json.dumps(scoring_setup["cfg"][engine]).replace(f'"{tmp_path}/', '"~/'))
    assert cfg["build"].startswith("~/") and cfg["model"]["file"].startswith("~/")
    nothing = dict.fromkeys(("rss_mib", "rss_anon_mib", "rss_file_mib", "vram_mib", "ram_used_mib", "resident_mib"), 0)
    monkeypatch.setattr(explore, "snapshot", lambda srv, spec: {**nothing, "extra": {}})
    monkeypatch.setattr(explore, "long_text", lambda root: "The quick brown fox.")   # repeated until it is deep enough
    monkeypatch.setattr(runner, "Server", lambda spec, *a, **k: Srv(spec))
    monkeypatch.setattr(runner, "Sampler", Quiet)
    monkeypatch.setattr(Srv, "asked", [])
    con = new_db(tmp_path / "e.sqlite")
    study = {"groups": {"g": {"base": "c"}}, "objective": {"decode": 1.0, "prefill": {DEPTHS[0]: 0.5}}}
    con.execute("INSERT INTO explore_run(id, study, study_hash, spec, rounds, started_at, status)"
                " VALUES (1, 's', 'h', ?, 1, 0, 'running')", (json.dumps(study),))
    params = {**explore.PROBE, "cold": False, "reps": 1, "depths": DEPTHS, "seed": 1, "kl_positions": 0,
              "speed_prompts": [["short", "p"]]}
    cands = [{"group": "g", "name": "reference", "axes": {}, "is_reference": 1, "cfg": cfg}]
    assert explore._run_stage(con, tmp_path, 1, study, cands, 1, 1, params) == "done"
    assert explore._pass2(con, tmp_path, 1, study, cands, params) == "done"
    rows = [tuple(r) for r in con.execute("SELECT probe, status FROM explore_measure WHERE probe LIKE 'prefill%'"
                                          " ORDER BY id")]
    assert rows == [(f"prefill:{d}", "ok") for d in DEPTHS]
    deep = [p.split("\n\nIn one sentence:")[0] for p in Srv.asked if "what kind of document" in p]
    # after a first line no prompt had, unless the engine can be told to skip its prompt cache
    bodies = [p if engines.get(engine).cache_control else p.split("\n\n", 1)[1] for p in deep]
    assert [len(fake_model.tokenize(b)) for b in bodies] == DEPTHS
    con.close()
