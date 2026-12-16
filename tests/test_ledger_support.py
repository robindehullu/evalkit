"""Readers that do not sync (report, estimate, dashboard) see what the config yamls say now: right after the
schema-5 migration (table config_support still empty) and for a config yaml added or edited after the last sync."""
import shutil
import sqlite3

import yaml

from evalkit import catalog, configs, estimate, migrations, sync, views
from test_ledger_fixture import build


def reader(path, root):
    """A read-only connection as estimate.connect and the dashboard open one."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return views.with_yaml_support(con, root)


def numbers(con, config):
    plan = estimate.plan("core", config, con=con, load=False)
    na = {(r["config"], r["task_id"]) for r in con.execute("SELECT config, task_id FROM config_task_na")}
    expected = {r["config"]: r["expected"] for r in con.execute(
        "SELECT config, expected FROM leaderboard WHERE scope = 'core'")}
    return plan["to_run"], plan["reused"], na, expected.get(config)


def test_right_after_the_migration(tmp_path):
    root, path = build(tmp_path)
    migrations.migrated(path).close()   # migrates; nothing has synced config_support
    synced = tmp_path / "synced.sqlite"
    shutil.copy(path, synced)
    con = migrations.migrated(synced)   # the same database with only config_support filled, as sync fills it
    models = configs.load_models(root)
    for name, c in configs.load_all(root).items():
        catalog.set_config_support(con, name, c, models)
    con.commit()
    con.close()
    raw = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    assert raw.execute("SELECT COUNT(*) FROM config_support").fetchone()[0] == 0
    raw.row_factory = sqlite3.Row
    for cfg in ("alpha", "beta", "gamma"):
        want = numbers(reader(synced, root), cfg)
        assert numbers(reader(path, root), cfg) == want
        assert want[2]   # the n/a list is not empty: the check means something
    assert numbers(raw, "alpha")[0] == 0   # what a reader saw from the stored table alone


def test_a_yaml_added_or_edited_after_the_last_sync(tmp_path):
    root, path = build(tmp_path)
    con = migrations.migrated(path)
    sync.run(con, root, log=lambda *a: None)
    con.close()
    before = numbers(reader(path, root), "alpha")
    assert ("alpha", "long_context.doc") in before[2]
    # alpha gets a larger context: long_context.doc fits (8192 tokens, the model's maximum)
    f = root / "configs" / "alpha.yaml"
    cfg = yaml.safe_load(f.read_text())
    cfg["info"]["context"] = 16384
    f.write_text(yaml.safe_dump(cfg))
    # delta is new: a text model with a 4k context, never synced, never run
    delta = yaml.safe_load((root / "configs" / "gamma.yaml").read_text())
    delta["info"]["context"] = 4096
    delta["endpoint"]["model"] = "d"
    (root / "configs" / "delta.yaml").write_text(yaml.safe_dump(delta))

    con = reader(path, root)
    n, _, na, _ = numbers(con, "delta")
    assert {t for c, t in na if c == "alpha"} == {"vision.count"}
    assert {t for c, t in na if c == "delta"} == {"vision.count", "long_context.doc"}
    slots = con.execute("SELECT COUNT(*) FROM suite_version_slot sl JOIN suite s ON s.current_version_id ="
                        " sl.suite_version_id WHERE sl.suite = 'core'").fetchone()[0]
    assert n == slots - 2 * 2   # every slot of core but the two n/a questions (2 reps each)
    # nothing was written: the stored table is as the last sync left it
    raw = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    assert dict(raw.execute("SELECT name, context FROM config_support")) == {"alpha": 4096, "beta": 32768,
                                                                              "gamma": 8192}
