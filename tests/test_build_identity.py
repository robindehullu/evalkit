"""A newer engine build does not put answers out of date: the build is no part of a config version's identity
(db.config_hash). Answers made with a build that is shown to be wrong are set aside by name (db.set_aside)."""
import json

import pytest

from evalkit import cli, db, migrations
from test_fixture import synced

QUIET = dict(log=lambda *a: None)
OLD, NEW = "a" * 40, "b" * 40


def spec(commit, library="11", model="ff"):
    return {"name": "a", "engine": "strata", "build": {"commit": commit},
            "files": [{"role": "library/strata", "size": 1, "sha256": library},
                      {"role": "model", "size": 1, "sha256": model}], "sampling": {}}


def test_a_new_build_is_the_same_config_version_but_another_setup():
    assert db.config_hash("a", spec(OLD)) == db.config_hash("a", spec(NEW, library="22"))
    assert db.config_hash("a", spec(OLD)) != db.config_hash("a", spec(OLD, model="ee"))
    assert db.setup_hash(spec(OLD)) != db.setup_hash(spec(NEW))   # a study still compares builds


@pytest.fixture
def history(tmp_path):
    _, path = synced(tmp_path)
    con = migrations.migrated(path)
    yield path, con
    con.close()


def test_migrating_keeps_the_current_version_current_without_the_build(history):
    path, con = history
    cid = con.execute("SELECT id FROM config WHERE name = 'alpha'").fetchone()[0]
    ids = []
    for n, commit in ((90, OLD), (91, NEW)):   # two versions that differ in the build alone, hashed the old way
        s = spec(commit)
        old_hash = db.sha({"config": "alpha", "setup": {k: v for k, v in s.items() if k not in db.NOT_SETUP}})
        ids.append(con.execute(
            "INSERT INTO config_version(config_id, version, hash, spec, created_at, provenance, is_current)"
            " VALUES (?,?,?,?,0,'native',?)", (cid, n, old_hash, db.jdump(s), int(commit == NEW))).lastrowid)
    con.execute("UPDATE meta SET value = '13' WHERE key = 'schema_version'")
    con.commit()
    con.close()
    con = migrations.migrated(path)
    assert db.version_for(con, db.config_hash("alpha", spec("c" * 40))) == ids[1]
    rows = [tuple(r) for r in con.execute("SELECT id, hash, is_current FROM config_version ORDER BY id")]
    assert [r[0] for r in rows if r[0] in ids] == ids   # both are kept
    con.execute("UPDATE meta SET value = '13' WHERE key = 'schema_version'")
    con.commit()
    con.close()
    con = migrations.migrated(path)   # a second time changes nothing
    assert [tuple(r) for r in con.execute("SELECT id, hash, is_current FROM config_version ORDER BY id")] == rows
    con.close()


def test_answers_of_one_build_are_set_aside_and_run_again(history):
    _, con = history
    config, run = con.execute("SELECT config, run_id FROM fact_answer WHERE done ORDER BY sample_id").fetchone()
    con.execute("UPDATE run SET engine_build = ? WHERE id = ?", (json.dumps({"commit": OLD}), run))
    con.commit()
    ids = [r[0] for r in con.execute("SELECT sample_id FROM fact_answer WHERE run_id = ? AND valid ORDER BY 1", (run,))]
    todo = lambda: con.execute("SELECT COUNT(*) FROM to_run WHERE config = ?", (config,)).fetchone()[0]
    before = todo()

    assert db.set_aside(con, config, OLD[:9], "wrong tool calls", dry_run=True) == ids
    assert todo() == before
    assert db.set_aside(con, config, NEW[:9], "another build") == []
    assert db.set_aside(con, config, OLD[:9], "wrong tool calls") == ids
    got = con.execute("SELECT DISTINCT invalid_code, invalid_note FROM sample WHERE id IN"
                      " (SELECT value FROM json_each(?))", (json.dumps(ids),)).fetchall()
    assert [tuple(r) for r in got] == [("build_unrepresentative", f"build {OLD[:9]}: wrong tool calls")]
    assert todo() > before


def test_answers_of_chosen_runs_are_set_aside_for_their_speed_and_run_again(history):
    """A slow answer grammar gave 18 answers of a run a wrong speed: the build was fine, and so was the rest."""
    _, con = history
    config, run = con.execute("SELECT config, run_id FROM fact_answer WHERE done ORDER BY sample_id").fetchone()
    valid = lambda: {r[0] for r in con.execute("SELECT sample_id FROM fact_answer WHERE valid")}
    ids = [r[0] for r in con.execute("SELECT sample_id FROM fact_answer WHERE run_id = ? AND valid ORDER BY 1", (run,))]
    todo = lambda: con.execute("SELECT COUNT(*) FROM to_run WHERE config = ?", (config,)).fetchone()[0]
    before, others = todo(), valid() - set(ids)

    assert db.set_aside_runs(con, config, [run], "slow grammar", dry_run=True) == ids
    assert todo() == before
    assert db.set_aside_runs(con, config, [run], "slow grammar") == ids
    got = con.execute("SELECT DISTINCT invalid_code, invalid_note FROM sample WHERE id IN"
                      " (SELECT value FROM json_each(?))", (json.dumps(ids),)).fetchall()
    assert [tuple(r) for r in got] == [("speed_unrepresentative", "slow grammar")]
    assert valid() == others
    assert todo() > before


def test_a_run_of_another_config_sets_nothing_aside(history):
    _, con = history
    config, run = con.execute("SELECT config, run_id FROM fact_answer WHERE done ORDER BY sample_id").fetchone()
    other = con.execute("SELECT run_id FROM fact_answer WHERE config <> ?", (config,)).fetchone()[0]
    count = lambda: con.execute("SELECT COUNT(*) FROM fact_answer WHERE valid").fetchone()[0]
    before = count()
    for runs in ([run, other], [run, 10**6], []):
        with pytest.raises(db.SetAsideError):
            db.set_aside_runs(con, config, runs, "slow grammar")
    with pytest.raises(db.SetAsideError):
        db.set_aside_runs(con, config, [run], " ")
    assert count() == before


def test_the_command_takes_runs_or_a_build(capsys):
    for which in ([], ["--build", "a" * 9, "--run", "1"]):
        with pytest.raises(SystemExit) as stop:
            cli.main(["set-aside", "-c", "a", "--reason", "r", *which])
        assert stop.value.code == 2
