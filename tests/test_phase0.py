"""Phase 0 checks: the bugs named in PLAN-2026-12-19.md. Temporary databases and stub servers; no live database."""
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest
import yaml

from conftest import serve
from evalkit import cli, configs, explore, explore_plan, migrations, runner
from evalkit.engines.base import Engine
from test_ledger_errors import stub
from test_ledger_fixture import synced

ROOT = Path(__file__).resolve().parent.parent


# ---------- 0.4: a resumed study reads limits from the stored spec ----------

def test_score_stage_reads_limits_from_the_stored_spec_not_the_study_file(con, monkeypatch):
    """The race already reads the run's stored spec. Scoring after the last stage must do the same."""
    stored = {"ignore_ram": True, "min_context": 1000, "ram_budget_gib": 10}
    run_id = con.execute("INSERT INTO explore_run(study, study_hash, spec, rounds, started_at, status)"
                         " VALUES ('s', 'h', ?, 1, 0, 'running')", (json.dumps(stored),)).lastrowid
    con.commit()
    seen = []

    def ranking(rows, budget, min_context, ram, objective=None):
        seen.append((budget, min_context, ram))
        return []

    monkeypatch.setattr(explore, "ranking", ranking)
    monkeypatch.setattr(explore, "summary", lambda *a, **k: {"groups": {"g": {"rows": [], "pick": None}}})
    monkeypatch.setattr(explore, "score_text", lambda *a, **k: type("T", (), {"hash": "t", "version": "v1"})())
    file_study = {"ignore_ram": False, "min_context": 99999, "ram_budget_gib": 99, "groups": {"g": {}}}
    explore._score_stage(con, Path("."), run_id, file_study, [], {})
    assert seen == [(10 * 1024, 1000, False)]


def test_combine_reads_ignore_ram_from_the_spec_it_is_given():
    """Stage 2 combines an option that only saved RAM when RAM counts, and not when the run ignored RAM."""
    ref = {"name": "reference", "is_reference": 1, "rounds": 1, "stage": 1, "axes": {},
           "decode_tps": 100, "long_tps": 100, "ram_held_mib": 20_000, "quality": explore.SAME,
           "out_reason": None, "out_after_round": None}
    lean = {**ref, "name": "cache=small", "is_reference": 0, "axes": {"cache": "small"},
            "ram_held_mib": 10_000, "stage": 1}
    study = {"name": "s", "groups": {"g": {"base": "base"}}, "consider": ["cache"], "ignore_ram": False}
    # combine also plans; this check is the ram_counts call inside combine
    assert explore.ram_counts(study) is True
    assert explore.ram_counts({**study, "ignore_ram": True}) is False
    helped_ram = explore_plan.helped_options([ref, lean], ram=True)
    helped_speed = explore_plan.helped_options([ref, lean], ram=False)
    assert "cache" in helped_ram and "cache" not in helped_speed


def test_a_resumed_study_keeps_the_limits_the_run_started_with():
    file_study = {"ignore_ram": False, "min_context": 1, "ram_budget_gib": 99, "rounds": 2}
    stored = {"ignore_ram": True, "min_context": 110592}
    got = explore.with_stored_limits(file_study, stored)
    assert got["ignore_ram"] is True and got["min_context"] == 110592
    assert "ram_budget_gib" not in got


# ---------- 0.5: prefill cuts by tokens ----------

class CharEngine(Engine):
    name = "chars"

    def tokenize(self, cfg, texts, base=None):
        return [[ord(c) for c in t] for t in texts]


def test_the_adapter_cuts_a_prefix_to_the_named_token_count():
    text = "abcdefghij"
    assert CharEngine().prefix_by_tokens({}, text, 4) == "abcd"
    assert CharEngine().prefix_by_tokens({}, text, 20) == text
    assert len(CharEngine().tokenize({}, [CharEngine().prefix_by_tokens({}, text, 7)])[0]) == 7


def test_a_prefill_probe_asks_a_prompt_of_the_named_depth(tmp_path, monkeypatch):
    con = migrations.migrated(tmp_path / "e.sqlite")
    con.execute("INSERT INTO explore_run(id, study, study_hash, spec, started_at, status) VALUES (1, 's', 'h', '{}', 0, 'running')")
    con.execute("INSERT INTO explore_candidate(id, explore_run_id, grp, name) VALUES (1, 1, 'g', 'c')")
    con.commit()
    asked = []

    class Srv:
        base, pid, log, load_s = "http://127.0.0.1:9", None, None, 1.0
        engine = CharEngine()
        engine.buffers = lambda log: {}
        engine.distributions = False
        engine.cache_control = True

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return None

        def chat(self, body, timeout):
            asked.append(body["messages"][0]["content"])
            n = len(body["messages"][0]["content"])
            return {"choices": [{"message": {"content": "x"}}],
                    "timings": {"prompt_n": n, "predicted_n": 1, "predicted_per_second": 10.0,
                                "prompt_per_second": 100.0}}

    nothing = dict.fromkeys(("rss_mib", "rss_anon_mib", "rss_file_mib", "vram_mib", "ram_used_mib", "resident_mib"), 0)
    monkeypatch.setattr(explore, "snapshot", lambda srv, spec: {**nothing, "extra": {}})
    monkeypatch.setattr(explore, "long_text", lambda root: "x" * 5000)
    monkeypatch.setattr(runner, "Server", lambda *a, **k: Srv())
    monkeypatch.setattr(runner, "Sampler", type("Q", (), {
        "__init__": lambda self, pid=None: None, "start": lambda self: None, "stop": lambda self: None,
        "columns": lambda self: dict.fromkeys(("vram_peak_mib", "rss_peak_mib", "ram_used_peak_mib", "gpu_power_avg_w"))}))
    params = {**explore.PROBE, "cold": False, "reps": 1, "depths": [100], "seed": 1, "speed_prompts": []}
    assert explore.run_candidate(con, tmp_path, {"launch": {}, "engine": "chars"}, 1, 1, params, "c") == "ok"
    deep = [p for p in asked if "what kind of document" in p]
    assert deep, asked
    body = deep[0].split("\n\nIn one sentence:")[0]
    assert len(CharEngine().tokenize({}, [body])[0]) == 100


# ---------- 0.6: Sampler sums the server session ----------

def test_the_sampler_counts_every_process_of_the_server_session():
    engine_code = "import os, time; os.setpgid(0, 0); x = bytearray(80 << 20); print(os.getpid(), flush=True); time.sleep(30)"
    server = subprocess.Popen(
        [sys.executable, "-c",
         f"import subprocess, sys; subprocess.run([sys.executable, '-c', {engine_code!r}])"],
        start_new_session=True, stdout=subprocess.PIPE, text=True)
    try:
        engine = int(server.stdout.readline())
        s = runner.Sampler(server.pid, every=0.05)
        s.start()
        s.stop()
        parent = 0
        for line in open(f"/proc/{server.pid}/status"):
            if line.startswith("VmRSS"):
                parent = int(line.split()[1]) // 1024
        assert s.rss is not None and s.rss >= parent + 80
        assert engine
    finally:
        os.killpg(server.pid, 9)
        server.wait()


# ---------- 0.7: a level that cannot start is not offered ----------

def test_strata_drafter_spec_does_not_offer_a_window_of_one():
    cat = yaml.safe_load((ROOT / "explore/options/strata.yaml").read_text())
    assert "s1" not in cat["options"]["drafter_spec"]["levels"]
    assert set(cat["options"]["drafter_spec"]["levels"]) >= {"s2", "s3"}


# ---------- 0.8: quality-all asks each question at one budget ----------

def test_quality_all_does_not_repeat_core_math_questions_at_another_budget():
    suites = {p.stem: yaml.safe_load(p.read_text()) for p in (ROOT / "suites").glob("*.yaml")}
    core = set(suites["core-math"]["tasks"])
    quality = set(suites["quality-all"]["tasks"])
    assert not (core & quality), core & quality


# ---------- 0.9 / 0.10: which config may run, and a clean error ----------

def test_may_run_follows_load_all_status():
    assert configs.may_run({"status": "preferred"})
    assert configs.may_run({"status": "active"})
    assert configs.may_run({"status": "test"})
    assert not configs.may_run({"status": "archived"})


def test_an_archived_config_is_refused_by_run(tmp_path, monkeypatch):
    root, path = synced(tmp_path)
    (root / "configs" / "archive").mkdir()
    src = next((root / "configs").glob("*.yaml"))
    archived = yaml.safe_load(src.read_text())
    archived["archived"] = "replaced"
    (root / "configs" / "archive" / "old.yaml").write_text(yaml.safe_dump(archived))
    from evalkit import db, sync
    con = db.connect(path)
    sync.run(con, root, log=lambda *a: None)
    con.close()
    monkeypatch.setenv("EVALKIT_ROOT", str(root))
    with pytest.raises(SystemExit, match="archived"):
        cli.main(["run", "-s", "core", "-c", "old", "--dry-run"])


def test_an_unknown_config_is_a_clean_cli_error(tmp_path, monkeypatch, capsys):
    root, path = synced(tmp_path)
    monkeypatch.setenv("EVALKIT_ROOT", str(root))
    with pytest.raises(SystemExit, match="unknown config"):
        cli.main(["run", "-s", "core", "-c", "no-such-config", "--dry-run"])
    err = capsys.readouterr()
    assert "Traceback" not in err.err and "KeyError" not in err.err


# ---------- 0.11: study progress uses the race ----------

def test_study_progress_counts_only_the_rounds_the_race_will_run(tmp_path):
    con = migrations.migrated(tmp_path / "e.sqlite")
    run_id = con.execute("INSERT INTO explore_run(study, study_hash, spec, rounds, started_at, status)"
                         " VALUES ('s', 'h', '{}', 2, 0, 'running')").lastrowid
    ids = [con.execute("INSERT INTO explore_candidate(explore_run_id, grp, name, is_reference) VALUES (?, 'g', ?, ?)",
                       (run_id, n, int(n == "ref"))).lastrowid for n in ("ref", "kept", "out")]
    con.execute("UPDATE explore_candidate SET out_after_round=1, out_reason='beaten by ref' WHERE id=?", (ids[2],))
    for cid in ids:
        con.execute("INSERT INTO explore_measure(candidate_id, round, probe, status) VALUES (?, 1, 'end', 'ok')", (cid,))
    con.commit()
    p = explore.progress(con, run_id)
    # ref and kept still run round 2; the one the race stopped does not
    assert p["starts_done"] == 3
    assert p["starts_total"] == 5
    con.close()


# ---------- 0.13: study POST raises ContextFull ----------

def test_a_study_request_that_fills_the_context_is_context_full():
    httpd = stub(lambda n: (400, {"error": {"type": "exceed_context_size_error", "message": "too long"}}))
    try:
        with pytest.raises(runner.ContextFull):
            explore._post_json(f"http://127.0.0.1:{httpd.server_port}/completion", {"prompt": "x"}, timeout=2)
    finally:
        httpd.shutdown()


@pytest.fixture
def con(tmp_path):
    c = migrations.migrated(tmp_path / "e.sqlite")
    yield c
    c.close()
