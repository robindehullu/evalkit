"""`evalkit sync` runs on demand and is cached by file hash; a run refuses to start while a sync is due, and
`evalkit run --sync` (what the queue runs) syncs first. Spec checks happen at sync time; task metadata comes from the
task.yaml files alone. On the fixture history (tests/test_fixture.py) against a stub server."""
import contextlib
import io
import os
import time
from pathlib import Path

import pytest
import yaml

from conftest import new_db
from evalkit import catalog, cli, configs, migrations, runner, specs, structured, sync, tasks
from test_runner_errors import stub
import test_fixture as F
from test_views import point_alpha_at, reply

QUIET = dict(log=lambda *a: None)


@pytest.fixture
def synced(tmp_path):
    root, path = F.synced(tmp_path)
    con = migrations.migrated(path)
    yield root, con
    con.close()


def edit_yaml(f, **changes):
    data = yaml.safe_load(f.read_text())
    data.update(changes)
    f.write_text(yaml.safe_dump(data))


def test_a_sync_is_due_when_a_file_it_reads_changes(synced):
    root, con = synced
    assert sync.due(con, root) == []
    edit_yaml(root / "configs" / "beta.yaml", description="edited")
    assert sync.due(con, root) == ["configs"]
    edit_yaml(root / "tasks" / "math" / "add" / "task.yaml", title="Adding")
    assert sync.due(con, root) == ["tasks", "configs"]
    assert sync.run(con, root, **QUIET) == ["tasks", "configs"]
    assert sync.due(con, root) == []


def test_a_rebuilt_server_or_replaced_model_file_makes_a_sync_due(synced, tmp_path):
    root, con = synced
    model, binary = tmp_path / "m.gguf", tmp_path / "llama-server"
    model.write_bytes(b"gguf")
    binary.write_text("#!/bin/sh\necho version: 1\n")
    (root / "configs" / "local.yaml").write_text(yaml.safe_dump(
        {"engine": "llama-server", "build": str(binary), "model": {"file": str(model)}}))
    sync.run(con, root, **QUIET)
    t = time.time() + 10
    os.utime(binary, (t, t))
    assert sync.due(con, root) == ["machine"]


def test_sync_when_nothing_changed_does_nothing(synced, monkeypatch):
    root, con = synced
    monkeypatch.setattr(tasks, "sync", lambda *a, **k: pytest.fail("synced again"))
    lines = []
    assert sync.run(con, root, log=lines.append) == []
    assert lines == ["sync: up to date"]


def test_a_process_whose_code_was_replaced_syncs_in_a_new_one(synced, monkeypatch):
    """A collection run that started before a merge still holds the old modules: it must not write what they make."""
    root, con = synced
    monkeypatch.setattr(sync, "LOADED", "the code from before a merge", raising=False)
    monkeypatch.setattr(configs, "display_name", lambda *a: "old name")
    edit_yaml(root / "configs" / "beta.yaml", description="edited")
    lines = []
    assert sync.run(con, root, log=lines.append) == ["configs"]
    assert con.execute("SELECT COUNT(*) FROM config WHERE label = 'old name'").fetchone()[0] == 0
    assert sync.due(con, root) == [] and "sync: configs changed" in lines


def test_a_run_refuses_to_start_while_a_sync_is_due(synced):
    root, con = synced
    runs = con.execute("SELECT COUNT(*) FROM run").fetchone()[0]
    edit_yaml(root / "configs" / "alpha.yaml", sampling={"temperature": 0.9})
    with pytest.raises(sync.SyncDue, match="configs changed.*evalkit sync"):
        runner.run(con, root, "extra", "alpha", auto_grade=False)
    assert con.execute("SELECT COUNT(*) FROM run").fetchone()[0] == runs
    # a dry run says so and shows the numbers as the database has them
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        runner.run(con, root, "extra", "alpha", dry_run=True)
    assert "a sync is due (configs changed)" in out.getvalue() and "to run" in out.getvalue()


def test_run_with_sync_syncs_first_then_runs(synced, monkeypatch, capsys):
    root, con = synced
    httpd = stub(lambda n: reply("ANSWER: 4"))
    point_alpha_at(root, httpd.server_port)   # edited while the item waited in the queue
    monkeypatch.setenv("EVALKIT_ROOT", str(root))
    try:
        cli.main(["run", "-s", "extra", "-c", "alpha", "--sync", "--no-grade"])
    finally:
        httpd.shutdown()
    out = capsys.readouterr().out
    assert out.index("sync: configs changed") < out.index("suite extra:")
    assert sync.due(con, root) == []


def test_without_sync_the_cli_says_what_to_do(synced, monkeypatch):
    root, con = synced
    edit_yaml(root / "suites" / "extra.yaml", reps=2)
    monkeypatch.setenv("EVALKIT_ROOT", str(root))
    with pytest.raises(SystemExit, match="suites changed since the last sync.*evalkit sync"):
        cli.main(["run", "-s", "extra", "-c", "alpha"])


def test_a_broken_file_stops_the_sync_before_it_writes(synced):
    root, con = synced
    (root / "explore").mkdir()
    (root / "explore" / "s.yaml").write_text(yaml.safe_dump({"groups": {"g": {"base": "alpha"}}, "axes": {}}))  # unknown key
    edit_yaml(root / "configs" / "beta.yaml", description="edited")
    before = sync.stored(con)
    with pytest.raises(specs.SpecError, match="explore/s.yaml|study s"):
        sync.run(con, root, **QUIET)
    assert sync.stored(con) == before and sync.due(con, root) == ["configs"]
    (root / "explore" / "s.yaml").unlink()
    edit_yaml(root / "tasks" / "math" / "add" / "task.yaml", graders=[{"type": "exact"}])   # a typo of `grader`
    with pytest.raises(specs.SpecError, match="unknown key `graders`"):
        sync.run(con, root, **QUIET)


def test_the_task_index_reads_task_yaml_only(tmp_path):
    folder = tmp_path / "tasks" / "math" / "q"
    folder.mkdir(parents=True)
    (folder / "task.yaml").write_text(yaml.safe_dump({"id": "math.q", "grader": {"type": "exact"},
                                                       "expected": 1, "prompt_file": "prompt.md"}))
    # no prompt.md: discover() has to read it, index() does not
    assert [t["task_id"] for t in tasks.index(tmp_path)] == ["math.q"]
    with pytest.raises(FileNotFoundError):
        tasks.discover(tmp_path)


def test_a_run_reads_no_task_folder_in_full(synced, monkeypatch):
    root, con = synced
    monkeypatch.setattr(tasks, "discover", lambda *a, **k: pytest.fail("read every task folder"))
    monkeypatch.setattr(tasks, "load_folder", lambda *a, **k: pytest.fail("read a task folder"))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        runner.run(con, root, "core", "alpha", dry_run=True)
    assert "to run" in out.getvalue()


def test_a_missing_model_file_leaves_the_config_versions_and_a_bug_crashes(synced, monkeypatch):
    root, con = synced
    (root / "configs" / "gone.yaml").write_text(yaml.safe_dump(
        {"engine": "llama-server", "build": "/none/llama-server", "model": {"file": "/none/m.gguf"}}))
    lines = []
    catalog.sync_configs(con, root, log=lines.append)
    assert any("config gone: FileNotFoundError" in l for l in lines)

    def bug(con, cfg, store=True):
        raise KeyError("engine")
    monkeypatch.setattr(configs, "resolve", bug)
    with pytest.raises(KeyError):
        catalog.sync_configs(con, root, **QUIET)


FOLDER_CONFIGS = {   # an engine whose `model.file` is a folder -> its keys
    "vllm": {"build": "~/src/vllm/.venv", "model": {"file": "~/models/m"}, "settings": {"context": 8192},
             "args": ["--reasoning-parser", "qwen3", "--tool-call-parser", "hermes"]},
    "qengine": {"build": "~/src/QEngine", "model": {"file": "~/models/m", "drafter": "~/models/d/model.safetensors"},
                "settings": {"context": 8192, "vision": "gpu", "drafter": {"type": "dflash2"}, "kv": "fp8"},
                "args": ["--empty-retry", 0, "--loop-guard-tokens", 0, "--loop-guard-turns", 0, "--presence-penalty", 0]},
    "strata": {"build": "~/src/Strata/build/strata",
               "model": {"file": "~/models/m", "native": "~/models/n.gguf", "ple": "~/models/p.gguf",
                         "profile": "~/models/profile.bin", "drafter": "~/models/d"},
               "settings": {"context": 8192, "vision": "off", "drafter": {"type": "mtp", "max_tokens": 3}, "kv": "int8"}},
}


@pytest.mark.parametrize("name", FOLDER_CONFIGS)
def test_a_config_whose_checkpoint_folder_is_not_on_this_machine_does_not_stop_the_sync(synced, tmp_path, monkeypatch, name):
    """A fresh clone has the example configs and none of their models."""
    root, con = synced
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (root / "configs" / f"{name}.yaml").write_text(yaml.safe_dump(
        {"description": "d", "engine": name, **FOLDER_CONFIGS[name]}))
    lines = []
    sync.run(con, root, log=lines.append)
    assert any(f"config {name}: FileNotFoundError" in l for l in lines)
    assert sync.due(con, root) == []
    before = sync.fingerprint(root)["machine"]
    folder = Path(configs.expand(yaml.safe_load((root / "configs" / f"{name}.yaml").read_text()))["model"]["file"])
    folder.mkdir(parents=True)
    (folder / "config.json").write_text("{}")
    if "qengine" not in name:   # its fingerprint also needs the engine's libraries
        assert sync.fingerprint(root)["machine"] != before


# ---------- explore: a failed server or request is data, a bug crashes ----------

@pytest.fixture
def candidate(tmp_path, monkeypatch):
    from evalkit import explore
    con = new_db(tmp_path / "e.sqlite")
    con.execute("INSERT INTO explore_run(id, study, study_hash, spec, started_at, status) "
                "VALUES (1, 's', 'h', '{}', 0, 'running')")
    con.execute("INSERT INTO explore_candidate(id, explore_run_id, grp, name) VALUES (1, 1, 'g', 'c')")
    con.commit()

    class Sampler:
        def __init__(self, pid): pass
        def start(self): pass
        def stop(self): pass
        def columns(self): return dict.fromkeys(("vram_peak_mib", "rss_peak_mib", "ram_used_peak_mib", "gpu_power_avg_w"))
    monkeypatch.setattr(runner, "Sampler", Sampler)
    yield explore, con
    con.close()


def test_a_failed_probe_is_an_error_row_and_a_bug_crashes(candidate):
    explore, con = candidate

    class Srv:
        pid = None
        def __init__(self, fail): self.fail = fail
        def chat(self, body, timeout): raise self.fail
    params = {"seed": 0}
    row = explore.Probe(con, Srv(runner.ServerUnavailable("connection refused")), {}, 1, 1, params).ask("first", "hi", 8)
    assert row["status"] == "error" and row["error"].startswith("ServerUnavailable")
    with pytest.raises(KeyError):
        explore.Probe(con, Srv(KeyError("choices")), {}, 1, 1, params).ask("first", "hi", 8)
    assert con.execute("SELECT COUNT(*) FROM explore_measure").fetchone()[0] == 1


SPEC = {"launch": {}}


def test_a_busy_port_blocks_the_candidate_without_matching_text(candidate, tmp_path, monkeypatch):
    explore, con = candidate

    def server(fail):
        def start(spec, logs, **kw):
            raise fail
        return start
    monkeypatch.setattr(runner, "Server", server(runner.PortBusy("something else serves the port")))
    assert explore.run_candidate(con, tmp_path, SPEC, {}, 1, 1, {"cold": False}, "c") == "blocked"
    monkeypatch.setattr(runner, "Server", server(runner.ServerStartError("already listens")))   # the old text
    assert explore.run_candidate(con, tmp_path, SPEC, {}, 1, 1, {"cold": False}, "c") == "error"
    monkeypatch.setattr(runner, "Server", server(TypeError("a bug")))
    with pytest.raises(TypeError):
        explore.run_candidate(con, tmp_path, SPEC, {}, 1, 1, {"cold": False}, "c")


def test_a_dry_run_of_a_config_that_resolves_to_a_new_version_runs_everything_again(synced):
    root, con = synced

    def dry():
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            runner.run(con, root, "core", "alpha", dry_run=True)
        return out.getvalue()
    assert " 0 reused" not in dry()   # alpha answered core in the fixture
    edit_yaml(root / "configs" / "alpha.yaml", sampling={"temperature": 0.9})
    out = dry()   # a sync is due: the database still marks the old version current
    assert "a new version, stored when it runs" in out and " 0 reused" in out, out
    sync.run(con, root, **QUIET)
    assert " 0 reused" in dry()


def test_a_server_binary_that_hangs_leaves_that_config_alone(synced, monkeypatch):
    import subprocess
    root, con = synced
    real = configs.resolve

    def resolve(con, cfg, store=True):
        if cfg["name"] == "beta":
            raise subprocess.TimeoutExpired(["llama-server", "--version"], 30)
        return real(con, cfg, store)
    monkeypatch.setattr(configs, "resolve", resolve)
    before = con.execute("SELECT id, is_current FROM config_version ORDER BY id").fetchall()
    lines = []
    catalog.sync_configs(con, root, log=lines.append)
    assert any("config beta: TimeoutExpired" in l for l in lines)
    assert con.execute("SELECT id, is_current FROM config_version ORDER BY id").fetchall() == before
