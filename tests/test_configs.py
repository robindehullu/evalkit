"""One versioning rule for configs, suites and imported data:
- a config version's identity is the config's name + its resolved setup, so two config yamls never share a version
  or take versions from each other;
- a deleted config yaml retires its config and a deleted suite file its suite, and restoring the file brings it back;
- one provenance field, `native | imported:<source>`, in place of the four labels imported data had.
On the fixture history (tests/test_fixture.py) against a stub server: no GPU, no live database."""
import json
import re
import shutil
import sqlite3
from pathlib import Path

import pytest
import yaml

from evalkit import catalog, cli, configs, db, estimate, migrations, runner, specs, sync, views
from test_runner_errors import stub
from test_fixture import synced
from test_views import point_alpha_at, reply

QUIET = dict(log=lambda *a: None)


@pytest.fixture
def history(tmp_path):
    root, path = synced(tmp_path)
    con = migrations.migrated(path)
    yield root, con
    con.close()


def versions(con):
    """{config version id: (config, version, is_current)}"""
    return {r[0]: tuple(r[1:]) for r in con.execute(
        "SELECT cv.id, c.name, cv.version, cv.is_current FROM config_version cv JOIN config c ON c.id = cv.config_id")}


# ---------- identity: name + resolved setup (#10) ----------

def test_the_identity_of_a_config_version_is_its_name_and_its_setup():
    spec = {"name": "a", "engine": "external", "url": "u", "served_model": "m", "sampling": {}}
    assert db.config_hash("a", spec) != db.config_hash("b", {**spec, "name": "b"})   # same setup, two configs
    assert db.config_hash("a", spec) != db.config_hash("a", {**spec, "sampling": {"temperature": 1}})
    # the config's name decides, not the name the stored spec carries (a config renamed before this rule)
    assert db.config_hash("a", {**spec, "name": "old"}) == db.config_hash("a", spec)
    assert db.config_hash("a", {**spec, "description": "words"}) == db.config_hash("a", spec)
    # the setup alone, whatever config holds it (explore matches its candidates by it)
    assert db.setup_hash(spec) == db.setup_hash({**spec, "name": "b"})


def test_setup_hash_is_the_identity_rule_from_before_schema_6():
    """db.setup_hash gives what db.config_hash(spec) gave before it took the name (evalkit at 7f2ea60): explore's
    stored candidate hashes and migration step 4's rehash keep their values."""
    spec = {"name": "qwen-x", "description": "d", "sampling": {"temperature": 0.6}, "request_extra": {},
            "endpoint": {"type": "llama-server", "binary": "/b", "model": "/m.gguf", "args": ["-c", "8192"]},
            "files": [{"path": "/m.gguf", "sha256": "ab"}], "argv": ["/b", "-m", "/m.gguf"]}
    assert db.setup_hash(spec) == "7d20e31d3f3d9cb3d67eca3026eda0a55f20cbf227ca0d0f6c9325e8a686a9c0"


def test_two_configs_with_the_same_setup_never_share_or_take_a_version(history):
    root, con = history
    httpd = stub(lambda n: reply("ANSWER: 4"))
    point_alpha_at(root, httpd.server_port)
    shutil.copy(root / "configs" / "alpha.yaml", root / "configs" / "delta.yaml")   # the same setup, another name
    sync.run(con, root, **QUIET)
    try:
        runner.run(con, root, "extra", "alpha", auto_grade=False)
        alpha_v = con.execute("SELECT config_version_id FROM run ORDER BY id DESC LIMIT 1").fetchone()[0]
        before = versions(con)
        runner.run(con, root, "extra", "delta", auto_grade=False)
        delta_v = con.execute("SELECT config_version_id FROM run ORDER BY id DESC LIMIT 1").fetchone()[0]
        runner.run(con, root, "extra", "alpha", auto_grade=False)   # alpha again: nothing to run, nothing moves
    finally:
        httpd.shutdown()
    after = versions(con)
    assert delta_v != alpha_v
    assert after[alpha_v] == before[alpha_v] == ("alpha", 4, 1)
    assert after[delta_v] == ("delta", 1, 1)
    # delta has its own answers; alpha's stay alpha's
    n = dict(con.execute("SELECT config, COUNT(*) FROM fact_answer WHERE counts AND config_version_id IN (?, ?)"
                         " GROUP BY config", (alpha_v, delta_v)).fetchall())
    assert n == {"alpha": 2, "delta": 2}


def test_a_setup_another_config_holds_becomes_a_version_of_its_own(history):
    _, con = history
    spec = json.loads(con.execute("SELECT spec FROM config_version WHERE id = 4").fetchone()[0])   # beta v1
    assert db.upsert_config_version(con, "beta", spec, label="B") == 4
    other = db.upsert_config_version(con, "alpha", spec, label="A")   # alpha with beta's setup: a version of alpha's own
    assert other != 4 and versions(con)[4][0] == "beta" and versions(con)[other][0] == "alpha"


# ---------- retiring deleted configs and suites (#9) ----------

def dump(con):
    """What retiring and restoring must leave as it was: every answer's state, the leaderboards, coverage, n/a."""
    q = lambda sql: [tuple(r) for r in con.execute(sql)]
    return {"state": q("SELECT * FROM answer_state ORDER BY sample_id"),
            "versions": q("SELECT id, config_id, version, hash, is_current FROM config_version ORDER BY id"),
            "support": q("SELECT name, vision, context FROM config ORDER BY name"),
            "na": q("SELECT * FROM config_task_na ORDER BY 1, 2"),
            "leaderboard": q("SELECT scope, config, answers, expected, score, out_of_date FROM leaderboard"
                             " ORDER BY scope, config"),
            "suites": q("SELECT name, current_version_id, kind FROM suite ORDER BY name")}


def refused(fn, match):
    with pytest.raises(catalog.Retired, match=match):
        fn()


def test_a_deleted_config_yaml_retires_its_config_and_restoring_it_brings_it_back(history, tmp_path):
    """Retired: it cannot run again; its results stay as they were (not out of date), with its n/a and coverage."""
    root, con = history
    yml, keep = root / "configs" / "beta.yaml", tmp_path / "beta.yaml"
    before = dump(con)
    shutil.move(yml, keep)
    sync.run(con, root, **QUIET)
    after = dump(con)
    assert {k: v for k, v in after.items() if k != "to_run"} == before   # every answer keeps its state
    assert con.execute("SELECT retired FROM config WHERE name = 'beta'").fetchone()[0] == 1
    assert con.execute("SELECT retired FROM dim_config WHERE config = 'beta'").fetchone()[0] == 1
    lb = con.execute("SELECT * FROM leaderboard WHERE scope = 'core'").fetchall()
    assert list(lb[0].keys())[-1] == "retired"
    assert {r["config"]: r["retired"] for r in lb} == {"alpha": 0, "beta": 1, "gamma": 0}
    # nothing is to run for it, and the estimate says so
    assert con.execute("SELECT COUNT(*) FROM to_run WHERE config = 'beta'").fetchone()[0] == 0
    plan = estimate.plan("core", "beta", con=con)
    assert (plan["retired"], plan["to_run"]) == (True, 0)
    assert estimate.plan("core", "alpha", con=con)["retired"] is False
    # a run or a dry run refuses with a named exception
    msg = "config beta is retired: its yaml was deleted"
    refused(lambda: runner.run(con, root, "extra", "beta", auto_grade=False), msg)
    refused(lambda: runner.run(con, root, "extra", "beta", dry_run=True), msg)
    # a reader that does not sync keeps what the retired config could take
    ro = db.connect(Path(db.db_path(con)), readonly=True)
    assert ro.execute("SELECT vision, context FROM config WHERE name = 'beta'").fetchone() is not None
    assert ro.execute("SELECT COUNT(*) FROM to_run WHERE config = 'beta'").fetchone()[0] == 0
    ro.close()

    shutil.move(keep, yml)
    sync.run(con, root, **QUIET)
    assert dump(con) == before
    assert con.execute("SELECT retired FROM config WHERE name = 'beta'").fetchone()[0] == 0


def test_a_restored_yaml_that_does_not_resolve_leaves_the_config_retired(history, tmp_path):
    root, con = history
    yml = root / "configs" / "beta.yaml"
    keep = yml.read_text()
    yml.unlink()
    sync.run(con, root, **QUIET)
    before = dump(con)
    yml.write_text(yaml.safe_dump({"engine": "llama-server", "build": str(tmp_path / "no-server"),
                                   "model": {"file": str(tmp_path / "no-model.gguf")}}))
    lines = []
    sync.run(con, root, log=lines.append)
    assert con.execute("SELECT retired FROM config WHERE name = 'beta'").fetchone()[0] == 1
    assert {k: v for k, v in dump(con).items() if k != "support"} == \
           {k: v for k, v in before.items() if k != "support"}
    assert any("beta" in l and "stays retired" in l for l in lines)
    yml.write_text(keep)
    sync.run(con, root, **QUIET)
    assert con.execute("SELECT retired FROM config WHERE name = 'beta'").fetchone()[0] == 0


def test_a_deleted_suite_file_retires_its_suite_and_restoring_it_brings_it_back(history, tmp_path):
    root, con = history
    before = dump(con)
    for name in ("everything", "speed"):   # everything lists speed: both go
        shutil.move(root / "suites" / f"{name}.yaml", tmp_path / f"{name}.yaml")
    sync.run(con, root, **QUIET)
    after = dump(con)
    assert after["state"] == before["state"] and after["suites"] == before["suites"]   # versions kept
    assert {r[0] for r in con.execute("SELECT name FROM suite WHERE retired")} == {"everything", "speed"}
    for view in ("dim_scope_member", "scope_slot", "leaderboard"):   # not offered
        assert con.execute(f"SELECT COUNT(*) FROM {view} WHERE scope IN ('speed', 'everything')").fetchone()[0] == 0
    assert estimate.plan("speed", "alpha", con=con)["retired"] is True
    refused(lambda: runner.run(con, root, "speed", "alpha", auto_grade=False),
            "suite speed is retired: its file was deleted")
    refused(lambda: runner.run(con, root, "speed", "alpha", dry_run=True), "suite speed is retired")
    refused(lambda: catalog.refuse_retired(con, root, suite="everything"), "suite everything is retired")

    for name in ("everything", "speed"):
        shutil.move(tmp_path / f"{name}.yaml", root / "suites" / f"{name}.yaml")
    sync.run(con, root, **QUIET)
    assert dump(con) == before
    assert con.execute("SELECT SUM(retired) FROM suite").fetchone()[0] == 0
    assert {r[0] for r in con.execute("SELECT DISTINCT scope FROM dim_scope_member")} >= {"speed", "everything"}


def test_the_cli_refuses_a_retired_config_or_suite_without_a_traceback(history, monkeypatch, capsys):
    root, con = history
    (root / "configs" / "beta.yaml").unlink()
    sync.run(con, root, **QUIET)
    monkeypatch.setenv("EVALKIT_ROOT", str(root))
    with pytest.raises(SystemExit) as e:
        cli.main(["run", "-s", "extra", "-c", "beta", "--dry-run"])
    assert "config beta is retired: its yaml was deleted" in str(e.value.code)


def test_deleting_a_file_another_file_lists_stops_the_sync_with_a_message(history, monkeypatch):
    """A suite a collection lists, or a config a study builds on: the sync names the file still referring to it,
    the CLI prints that and exits non-zero, and nothing is written."""
    root, con = history
    monkeypatch.setenv("EVALKIT_ROOT", str(root))
    (root / "configs" / "local.yaml").write_text(yaml.safe_dump(
        {"engine": "llama-server", "build": "/none/llama-server", "model": {"file": "/none/m.gguf"}}))
    (root / "explore").mkdir()
    (root / "explore" / "speedup.yaml").write_text(yaml.safe_dump(
        {"description": "d", "groups": {"g": {"base": "local"}}}))
    sync.run(con, root, **QUIET)
    con.commit()
    path = db.db_path(con)
    for gone, names in ((root / "suites" / "speed.yaml", "suites/everything.yaml"),
                        (root / "configs" / "local.yaml", "study speedup")):
        keep = gone.read_text()
        gone.unlink()
        before = sqlite3.connect(path).execute("SELECT value FROM meta WHERE key = 'sync_inputs'").fetchone()
        with pytest.raises(specs.SpecError, match=re.escape(names)):
            sync.run(con, root, **QUIET)
        with pytest.raises(SystemExit) as e:
            cli.main(["sync"])
        assert names in str(e.value.code)
        assert sqlite3.connect(path).execute("SELECT value FROM meta WHERE key = 'sync_inputs'").fetchone() == before
        gone.write_text(keep)


def test_named_exceptions_for_hashes_made_by_another_rule(history, tmp_path, monkeypatch):
    _, con = history
    spec = json.loads(con.execute("SELECT spec FROM config_version WHERE id = 4").fetchone()[0])   # beta v1
    con.execute("UPDATE config SET name = 'zeta' WHERE name = 'beta'")   # renamed by hand: the hash says beta
    with pytest.raises(db.HashNotByRule, match="config version 4 of zeta"):
        db.upsert_config_version(con, "beta", spec, label="B")

# ---------- provenance ----------

def test_new_versions_are_native_and_provenance_is_not_part_of_the_identity(history):
    root, con = history
    httpd = stub(lambda n: reply("ANSWER: 4"))
    point_alpha_at(root, httpd.server_port)
    sync.run(con, root, **QUIET)
    try:
        runner.run(con, root, "extra", "alpha", auto_grade=False)
    finally:
        httpd.shutdown()
    row = con.execute("SELECT cv.id, cv.hash, cv.spec, cv.provenance FROM config_version cv"
                      " JOIN run r ON r.config_version_id = cv.id ORDER BY r.id DESC LIMIT 1").fetchone()
    assert row["provenance"] == "native"
    assert row["hash"] == db.config_hash("alpha", json.loads(row["spec"]))
    imp = db.upsert_config_version(con, "gamma", {"name": "gamma", "endpoint": {"type": "imported"}, "note": "n"},
                                   provenance="imported:elsewhere", label="G")
    assert con.execute("SELECT provenance FROM config_version WHERE id = ?", (imp,)).fetchone()[0] == "imported:elsewhere"
    with pytest.raises(ValueError, match="provenance"):
        db.upsert_config_version(con, "gamma", {"name": "gamma", "endpoint": {"type": "x"}}, provenance="elsewhere", label="G")


def test_models_yaml_imported_configs_no_longer_write_engine_imported(history):
    root, con = history
    m = yaml.safe_load((root / "models.yaml").read_text())
    m["imported_configs"] = {"gamma": {"model": "textm", "quant": "Q2"}}
    (root / "models.yaml").write_text(yaml.safe_dump(m))
    catalog.sync_models(con, root)
    rows = con.execute("SELECT ci.engine, cv.provenance FROM config_version_info ci JOIN config_version cv"
                       " ON cv.id = ci.config_version_id WHERE cv.id = 5").fetchone()
    assert rows["engine"] != "imported" and rows["provenance"] != "native"


def test_explore_still_matches_its_candidates_by_setup_alone(history):
    """A study's candidate renamed in the study file keeps its row and measurements: explore keys candidates by the
    setup without the name (db.setup_hash), not by a config version's identity."""
    from evalkit import explore
    _, con = history
    run_id = con.execute("INSERT INTO explore_run(study, study_hash, spec, started_at, status) VALUES"
                         " ('s', 'h', '{}', 0, 'running')").lastrowid
    cfg = {"name": "base", "engine": "external", "url": "http://127.0.0.1:9/v1", "served_model": "m"}
    study = {"groups": {"g": {"base": "base"}}}
    cand = lambda name: {"group": "g", "name": name, "axes": {}, "is_reference": 1, "cfg": {**cfg, "name": name}}
    first = explore._register(con, run_id, study, [cand("kv-f16")], 1)
    again = explore._register(con, run_id, study, [cand("kv-default")], 1)
    assert first[("g", "kv-f16")][0] == again[("g", "kv-default")][0]
    assert con.execute("SELECT hash FROM explore_candidate").fetchone()[0] == \
        db.setup_hash(configs.resolve(con, cfg))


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
