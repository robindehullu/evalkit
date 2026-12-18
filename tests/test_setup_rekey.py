"""Migration step 10: stored setups in the format of evalkit/engines, re-keyed in place. A converted setup has to hash
like the same config written in the new format, or its answers would wrongly go out of date (or wrongly stay)."""
import json

import pytest

from evalkit import configs, db, migrations, views
from test_engines import HASHES
from test_ledger_fixture import CONFIGS, build, stored_spec

QUIET = dict(log=lambda *a: None)


@pytest.fixture
def setup(tmp_path):
    """(a llama-server spec as stored before schema 10, the same config in the new format)"""
    for name in ("m-00001-of-00002", "m-00002-of-00002", "vision", "table"):
        (tmp_path / f"{name}.gguf").write_bytes(name.encode())
    binary = tmp_path / "llama-server"
    binary.write_text("#!/bin/sh\necho 'version: 1 (abc)'\necho 'built with gcc'\n")
    binary.chmod(0o755)
    d = str(tmp_path)
    args = ["-ngl", "auto", "--jinja", "--ctx-size", "8192", "--mmproj", f"{d}/vision.gguf", "--no-mmproj-offload", "--spec-type",
            "draft-mtp", "--spec-draft-n-max", "2", "--cache-type-k", "q8_0", "-ctv", "q8_0", "--ple", f"{d}/table.gguf"]
    paths = [f"{d}/m-00001-of-00002.gguf", f"{d}/m-00002-of-00002.gguf", f"{d}/vision.gguf", f"{d}/table.gguf"]
    old = {"name": "c", "description": "d",
           "endpoint": {"type": "llama-server", "binary": str(binary), "model": paths[0], "args": args, "port": 5910},
           "sampling": {"temperature": 1.0}, "request_extra": {},
           "files": [configs.file_sha256(HASHES, p, False) for p in paths],
           "server": {"binary": str(binary), "version": ["version: 1 (abc)", "built with gcc"]},
           "argv": [str(binary), "-m", paths[0], *args, "--host", "127.0.0.1", "--port", "5910"]}
    new = {"name": "c", "engine": "llama-server", "build": str(binary), "model": {"file": paths[0], "vision": f"{d}/vision.gguf"},
           "settings": {"context": 8192, "vision": "cpu", "drafter": {"type": "mtp", "max_tokens": 2}, "kv": "q8_0"},
           "args": ["--ple", f"{d}/table.gguf", "--jinja", "-ngl", "auto"], "sampling": {"temperature": 1.0}}
    return old, new


def with_args(old, fn):
    old = json.loads(json.dumps(old))
    old["endpoint"]["args"] = fn(old["endpoint"]["args"])
    return old


def test_a_converted_setup_is_the_setup_the_new_format_resolves_to(setup):
    old, new = setup
    spec, want = migrations.engine_spec(old), configs.resolve(HASHES, new, store=False)
    assert {k: v for k, v in spec.items() if k != "launch"} == {k: v for k, v in want.items() if k != "launch"}
    assert db.setup_hash(spec) == db.setup_hash(want)
    assert spec["launch"]["argv"] == old["argv"]             # what was started then
    assert migrations.engine_spec(spec) is None              # already converted


def test_a_converted_setup_keeps_what_differs(setup):
    old, new = setup
    h = lambda s: db.setup_hash(migrations.engine_spec(s))
    assert h(with_args(old, lambda a: [x if x != "8192" else "4096" for x in a])) != h(old)
    assert h(with_args(old, lambda a: [x for x in a if x != "--jinja"])) != h(old)


@pytest.mark.parametrize("change, message", [
    (lambda a: [x if x != "draft-mtp" else "draft-new" for x in a], "--spec-type draft-new"),
    (lambda a: [x for x in a if x not in ("-ctv",)] , "c"),
    (lambda a: a[:a.index("--mmproj")] + a[a.index("--mmproj") + 2:], "--no-mmproj-offload without --mmproj"),
    (lambda a: ["stray", *a], "stray"),
])
def test_a_setup_that_cannot_be_converted_without_guessing_stops_the_step(setup, change, message):
    with pytest.raises(migrations.SetupNotConverted, match=message):
        migrations.engine_spec(with_args(setup[0], change))


def at_schema_9(path, monkeypatch):
    with monkeypatch.context() as m:
        for v in [v for v in migrations.STEPS if v >= 10]:
            m.delitem(migrations.STEPS, v)
        m.setattr(migrations, "LATEST", 9)
        m.setattr(views, "stored_current", lambda con: True)
        con = db.open_raw(path)
        migrations.migrate(con, **QUIET)
    return con


def table(con, name):
    return {r["id"]: dict(r) for r in con.execute(f"SELECT * FROM {name}")}


def test_step_10_rekeys_in_place_and_keeps_what_was_stored(tmp_path, monkeypatch):
    root, path = build(tmp_path)
    con = at_schema_9(path, monkeypatch)
    before, samples = table(con, "config_version"), table(con, "sample")
    done = migrations.migrate(con, **QUIET)
    assert done[0] == (10, {"tables added": 1, "columns added": 1, "config_version setups converted": 3})
    after = table(con, "config_version")
    assert table(con, "sample") == samples
    keep = lambda r: {k: v for k, v in r.items() if k not in ("hash", "spec")}
    assert {i: keep(r) for i, r in after.items()} == {i: keep(r) for i, r in before.items()}
    changed = [i for i in after if after[i] != before[i]]
    assert changed == [2, 3, 4]                              # the imported versions are as they were
    rekeyed = {r["row_id"]: dict(r) for r in con.execute("SELECT * FROM setup_rekey")}
    assert {i: (r["old_hash"], r["old_spec"], r["new_hash"]) for i, r in rekeyed.items()} == \
           {i: (before[i]["hash"], before[i]["spec"], after[i]["hash"]) for i in changed}
    # what the yamls resolve to now is the stored current version: no answer goes out of date
    cfgs = configs.load_all(root)
    assert after[3]["hash"] == db.config_hash("alpha", configs.resolve(con, cfgs["alpha"]))
    assert after[4]["hash"] == db.config_hash("beta", configs.resolve(con, cfgs["beta"]))
    changes = con.total_changes
    assert migrations.migrate(con, **QUIET) == [] and con.total_changes == changes
    assert migrations._engine_specs(con) == {}               # the step itself, run again
    con.close()


def test_a_step_10_cut_short_leaves_schema_9(tmp_path, monkeypatch):
    _, path = build(tmp_path)
    con = at_schema_9(path, monkeypatch)
    before = table(con, "config_version")
    real = migrations._rekey

    def cut_short(con, name, *a):
        real(con, name, *a)
        if name == "explore_candidate":
            raise KeyboardInterrupt
    monkeypatch.setattr(migrations, "_rekey", cut_short)
    with pytest.raises(KeyboardInterrupt):
        migrations.migrate(con, **QUIET)
    con.close()
    con = db.open_raw(path)
    assert db.schema_version(con) == 9 and table(con, "config_version") == before
    assert not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'setup_rekey'").fetchone()
    con.close()


def test_two_versions_that_become_one_setup_stop_the_step(tmp_path, monkeypatch):
    """Version 2 of alpha and one that differs only in a word the new identity leaves out."""
    _, path = build(tmp_path)
    con = at_schema_9(path, monkeypatch)
    spec = stored_spec("alpha")
    spec["endpoint"]["port"] = 1
    con.execute("INSERT INTO config_version(id, config_id, version, hash, spec, created_at, provenance)"
                " SELECT 90, config_id, 90, 'x', ?, 0, 'native' FROM config_version WHERE id = 3", (json.dumps(spec),))
    con.commit()
    with pytest.raises(migrations.HashCollision, match=r"\[3, 90\]"):
        migrations.migrate(con, **QUIET)
    assert db.schema_version(con) == 9
    con.close()


def test_a_study_candidate_is_converted_with_its_run(tmp_path, monkeypatch, setup):
    _, path = build(tmp_path)
    con = at_schema_9(path, monkeypatch)
    old, new = setup
    con.execute("INSERT INTO explore_run(id, study, study_hash, spec, started_at, status) VALUES (1, 's', 'h', '{}', 0, 'done')")
    con.execute("INSERT INTO explore_candidate(id, explore_run_id, grp, name, hash, spec) VALUES (1, 1, 'g', 'c', ?, ?)",
                (db.setup_hash(old), json.dumps(old)))
    con.execute("INSERT INTO explore_candidate(id, explore_run_id, grp, name) VALUES (2, 1, 'g', 'never resolved')")
    con.commit()
    assert migrations.migrate(con, **QUIET)[0][1]["explore_candidate setups converted"] == 1
    got = con.execute("SELECT hash FROM explore_candidate WHERE id = 1").fetchone()[0]
    assert got == db.setup_hash(configs.resolve(HASHES, new, store=False))
    con.close()


def test_the_fixture_still_stores_the_old_format():
    """The checks above mean something only while the fixture's specs are what schema 9 holds."""
    assert all("endpoint" in stored_spec(n) for n in CONFIGS)
