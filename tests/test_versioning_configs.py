"""One versioning rule for configs, suites and imported data (RECON-2026-12-15-FOLLOW-UP.md §4.3):
- a config version's identity is the config's name + its resolved setup, so two config yamls never share a version
  or take versions from each other (bug #10); migration step 6 re-keys the stored versions in place;
- a deleted config yaml retires its config and a deleted suite file its suite (bug #9), and restoring the file
  brings it back;
- one provenance field, `native | imported:<source>`, in place of the four labels imported data had.
On the fixture history (tests/test_ledger_fixture.py) against a stub server: no GPU, no live database."""
import json
import re
import shutil
import sqlite3
from pathlib import Path

import pytest
import yaml

from evalkit import catalog, cli, configs, db, estimate, migrations, runner, specs, sync, views
from test_ledger_errors import stub
from test_ledger_fixture import build
from test_ledger_rules import point_alpha_at, reply

QUIET = dict(log=lambda *a: None)


@pytest.fixture
def history(tmp_path):
    root, path = build(tmp_path)
    con = migrations.migrated(path)
    sync.run(con, root, **QUIET)
    yield root, con
    con.close()


def versions(con):
    """{config version id: (config, version, is_current)}"""
    return {r[0]: tuple(r[1:]) for r in con.execute(
        "SELECT cv.id, c.name, cv.version, cv.is_current FROM config_version cv JOIN config c ON c.id = cv.config_id")}


# ---------- identity: name + resolved setup (#10) ----------

def test_the_identity_of_a_config_version_is_its_name_and_its_setup():
    spec = {"name": "a", "endpoint": {"type": "openai", "url": "u", "model": "m"}, "sampling": {}}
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


def test_step_4_hashes_config_versions_as_it_did_before(tmp_path, monkeypatch):
    """Step 4 on a database from before schema 4 (test_lifecycle_migrate.SCHEMA_3) gives the hashes evalkit at
    7f2ea60 gave; step 6 then re-keys them."""
    from test_lifecycle_migrate import SCHEMA_3
    path = tmp_path / "old.sqlite"
    sqlite3.connect(path).executescript(SCHEMA_3)
    with monkeypatch.context() as m:
        for v in [v for v in migrations.STEPS if v > 4]:
            m.delitem(migrations.STEPS, v)
        m.setattr(views, "stored_current", lambda con: True)
        con = db.open_raw(path)
        migrations.migrate(con, **QUIET)
    assert [tuple(r) for r in con.execute("SELECT id, hash FROM config_version ORDER BY id")] == [
        (1, "48bac83dccb3d81eaee3aabed7081ea4db693565956281b26aa3aa4a567e4b88"),
        (2, "2330243e19d26b6eb0564a876ba2b60f67605a814685bc9fd27ff5d10a8d431a"),
        (3, "506ffaaf30af78539f3e24bc742251777663fd885ee0e54fc8137c1b21a36499")]
    con.close()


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


def _at_schema_5(root, path, monkeypatch):
    """The fixture as the code before step 6 left it: migrated with the steps up to 5 only, and the current version
    of each config marked by that code's rule (the setup's hash, without the name). Its views are not stored: the
    views of this code read step 6's columns."""
    with monkeypatch.context() as m:
        for v in [v for v in migrations.STEPS if v > 5]:
            m.delitem(migrations.STEPS, v)
        m.setattr(migrations, "LATEST", 5)
        m.setattr(views, "stored_current", lambda con: True)
        con = db.open_raw(path)
        migrations.migrate(con, **QUIET)
    for name, c in configs.load_all(root).items():
        con.execute("UPDATE config_version SET is_current = (hash = ?) WHERE config_id = (SELECT id FROM config"
                    " WHERE name = ?)", (db.setup_hash(configs.resolve(con, c)), name))
    con.commit()
    return con


# imported and out of date by config, by the rule before step 6 (config_version_info.imported)
OLD_STATE = """SELECT s.id, COALESCE(ci.imported, 0),
  (COALESCE(cv.is_current, 1) = 0 AND COALESCE(ci.imported, 0) = 0)
  FROM sample s JOIN config_version cv ON cv.id = s.config_version_id
  LEFT JOIN config_version_info ci ON ci.config_version_id = cv.id ORDER BY s.id"""
NEW_STATE = "SELECT sample_id, imported, outdated_config FROM answer_state ORDER BY sample_id"


def test_step_6_rekeys_the_versions_in_place_and_changes_no_answer(tmp_path, monkeypatch):
    root, path = build(tmp_path)
    raw = _at_schema_5(root, path, monkeypatch)
    old = {r["id"]: dict(r) for r in raw.execute("SELECT * FROM config_version")}
    before = [tuple(r) for r in raw.execute(OLD_STATE)]
    assert sorted(i for i, r in old.items() if r["is_current"]) == [3, 4]   # alpha v3, beta v1
    raw.close()

    con = migrations.migrated(path)
    assert db.schema_version(con) == migrations.LATEST   # step 6 and every later one ran
    new = {r["id"]: dict(r) for r in con.execute("SELECT * FROM config_version")}
    assert new.keys() == old.keys()
    names = dict(con.execute("SELECT id, name FROM config").fetchall())
    for i, r in new.items():
        assert (r["config_id"], r["version"], r["spec"], r["is_current"]) == \
               (old[i]["config_id"], old[i]["version"], old[i]["spec"], old[i]["is_current"])
        assert r["hash"] == db.config_hash(names[r["config_id"]], json.loads(r["spec"])) != old[i]["hash"]
    assert [tuple(r) for r in con.execute(NEW_STATE)] == before
    # the sync finds the same current versions under the new hashes
    sync.run(con, root, force=True, **QUIET)
    assert {i: r[2] for i, r in versions(con).items()} == {i: r["is_current"] for i, r in old.items()}
    assert [tuple(r) for r in con.execute(NEW_STATE)] == before
    con.close()
    # a second migrate writes nothing
    raw = db.open_raw(path)
    changes = raw.total_changes
    assert migrations.migrate(raw, **QUIET) == [] and raw.total_changes == changes


def test_step_6_rekeys_a_hash_an_earlier_rehash_suffixed(tmp_path, monkeypatch):
    """An earlier rehash (migrations.rehash) gave a version that hashed like another a -superseded-<id> suffix. Under
    the new rule no two versions hash the same (each had a distinct setup within its config), so it gets the plain
    hash."""
    root, path = build(tmp_path)
    raw = _at_schema_5(root, path, monkeypatch)
    raw.execute("UPDATE config_version SET hash = hash || '-superseded-2' WHERE id = 2")
    raw.commit()
    raw.close()
    con = migrations.migrated(path)
    h = con.execute("SELECT hash FROM config_version WHERE id = 2").fetchone()[0]
    spec = json.loads(con.execute("SELECT spec FROM config_version WHERE id = 2").fetchone()[0])
    assert h == db.config_hash("alpha", spec)
    con.close()


def test_step_6_is_checked_by_state(tmp_path, monkeypatch):
    """Run on a database already in the new shape (columns there, hashes re-keyed), step 6 changes nothing."""
    _, path = build(tmp_path)
    con = migrations.migrated(path)
    con.close()
    raw = db.open_raw(path)
    raw.execute("BEGIN IMMEDIATE")
    assert migrations.STEPS[6].apply(raw) == {}
    raw.execute("ROLLBACK")


# ---------- retiring deleted configs and suites (#9) ----------

def dump(con):
    """What retiring and restoring must leave as it was: every answer's state, the leaderboards, coverage, n/a."""
    q = lambda sql: [tuple(r) for r in con.execute(sql)]
    return {"state": q("SELECT * FROM answer_state ORDER BY sample_id"),
            "versions": q("SELECT id, config_id, version, hash, is_current FROM config_version ORDER BY id"),
            "support": q("SELECT * FROM config_support ORDER BY name"),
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
    ro = views.with_yaml_support(db.connect(Path(db.db_path(con)), readonly=True), root)
    assert ro.execute("SELECT * FROM config_support WHERE name = 'beta'").fetchall() != []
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
    yml.write_text(yaml.safe_dump({"endpoint": {"type": "llama-server", "binary": str(tmp_path / "no-server"),
                                                "model": str(tmp_path / "no-model.gguf")}}))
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
        {"endpoint": {"type": "llama-server", "binary": "/none/llama-server", "model": "/none/m.gguf"}}))
    (root / "explore").mkdir()
    (root / "explore" / "speedup.yaml").write_text(yaml.safe_dump(
        {"description": "d", "groups": {"g": {"base": "local"}}, "axes": {"kv": {"f16": None}}}))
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
    con.close()
    (tmp_path / "b").mkdir()
    root, path = build(tmp_path / "b")
    raw = _at_schema_5(root, path, monkeypatch)   # a second alpha version with alpha v3's setup
    raw.execute("INSERT INTO config_version(id, config_id, version, hash, spec, created_at) SELECT 50, config_id, 9,"
                " 'other', spec, 0 FROM config_version WHERE id = 3")
    raw.commit()
    raw.close()
    with pytest.raises(migrations.HashCollision, match=r"\[3, 50\]"):
        migrations.migrated(path)


# ---------- provenance ----------

def test_provenance_replaces_the_imported_labels_and_changes_no_state(tmp_path, monkeypatch):
    root, path = build(tmp_path)
    raw = sqlite3.connect(path)   # an answer of the first import: endpoint type legacy, its environment $.legacy
    raw.execute("INSERT INTO environment(id, hash, spec, created_at) VALUES (9, 'h1', ?, 0)",
                (json.dumps({"legacy": "h2h round 1", "hostname": "desktop"}),))
    raw.execute("INSERT INTO config_version(id, hash, spec, created_at, config_id, version) VALUES (9, 'x', ?, 0,"
                " (SELECT id FROM config WHERE name = 'gamma'), 2)",
                (json.dumps({"name": "legacy-r1-g", "legacy": "h2h round 1", "endpoint": {"type": "legacy"}}),))
    raw.execute("INSERT INTO config_version_info(config_version_id, engine, imported) VALUES (9, 'x', 1)")
    raw.execute("INSERT INTO run(id, suite, suite_spec, config_version_id, environment_id, params_hash, started_at,"
                " status) VALUES (99, 'core', '{}', 9, 9, 'p', 0, 'done')")
    raw.commit()
    raw.close()
    raw = _at_schema_5(root, path, monkeypatch)
    imported_before = dict(raw.execute("SELECT config_version_id, imported FROM config_version_info").fetchall())
    before = [tuple(r) for r in raw.execute(OLD_STATE)]
    raw.close()

    con = migrations.migrated(path)
    sync.run(con, root, **QUIET)
    prov = dict(con.execute("SELECT id, provenance FROM config_version").fetchall())
    assert prov == {1: "imported:h2h-rounds-2-3", 2: "native", 3: "native", 4: "native",
                    5: "imported:h2h-rounds-2-3", 9: "imported:h2h-round-1"}
    assert dict(con.execute("SELECT config_version_id, imported FROM dim_config_version").fetchall()) == imported_before
    assert dict(con.execute("SELECT config_version_id, provenance FROM dim_config_version").fetchall()) == prov
    assert [tuple(r) for r in con.execute(NEW_STATE)] == before
    assert {r[0]: r[1] for r in con.execute("SELECT sample_id, provenance FROM answer_state")}[40] == \
           "imported:h2h-rounds-2-3"
    env = {r["environment_id"]: (r["provenance"], r["imported_from"]) for r in con.execute("SELECT * FROM dim_environment")}
    assert env[9] == ("imported:h2h-round-1", "h2h round 1")
    # config_version_info.imported is derived from provenance, whatever the yaml or models.yaml say
    assert dict(con.execute("SELECT config_version_id, imported FROM config_version_info").fetchall()) == \
           {i: int(p != "native") for i, p in prov.items()}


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
    rows = con.execute("SELECT ci.engine, ci.imported FROM config_version_info ci JOIN config_version cv"
                       " ON cv.id = ci.config_version_id WHERE cv.id = 5").fetchone()
    assert rows["engine"] != "imported" and rows["imported"] == 1


def test_explore_still_matches_its_candidates_by_setup_alone(history):
    """A study's candidate renamed in the study file keeps its row and measurements: explore keys candidates by the
    setup without the name (db.setup_hash), not by a config version's identity."""
    from evalkit import explore
    _, con = history
    run_id = con.execute("INSERT INTO explore_run(study, study_hash, spec, started_at, status) VALUES"
                         " ('s', 'h', '{}', 0, 'running')").lastrowid
    cfg = {"name": "base", "endpoint": {"type": "openai", "url": "http://127.0.0.1:9/v1", "model": "m"}}
    study = {"groups": {"g": {"base": "base"}}}
    cand = lambda name: {"group": "g", "name": name, "axes": {}, "is_reference": 1, "cfg": {**cfg, "name": name}}
    first = explore._register(con, run_id, study, [cand("kv-f16")], 1)
    again = explore._register(con, run_id, study, [cand("kv-default")], 1)
    assert first[("g", "kv-f16")][0] == again[("g", "kv-default")][0]
    assert con.execute("SELECT hash FROM explore_candidate").fetchone()[0] == \
        db.setup_hash(configs.resolve(con, cfg))
