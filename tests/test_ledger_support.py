"""Readers that do not sync (report, estimate, dashboard) use what the last sync stored. A yaml edited after that
does not change n/a until `evalkit sync`; a dry run and a report say when a sync is due."""
import sqlite3

import yaml

from evalkit import estimate, migrations, sync
from test_ledger_fixture import synced


def numbers(con, config):
    plan = estimate.plan("core", config, con=con, load=False)
    na = {(r["config"], r["task_id"]) for r in con.execute("SELECT config, task_id FROM config_task_na")}
    expected = {r["config"]: r["expected"] for r in con.execute(
        "SELECT config, expected FROM leaderboard WHERE scope = 'core'")}
    return plan["to_run"], plan["reused"], na, expected.get(config)


def test_sync_writes_a_config_row_with_vision_and_context(tmp_path):
    root, path = synced(tmp_path)
    con = migrations.migrated(path)
    rows = {r["name"]: (r["vision"], r["context"]) for r in con.execute("SELECT name, vision, context FROM config")}
    assert rows["alpha"] == (0, 4096)
    assert rows["beta"][0] == 1
    assert ("alpha", "vision.count") in {(r[0], r[1]) for r in con.execute("SELECT config, task_id FROM config_task_na")}
    con.close()


def test_a_yaml_edited_after_the_last_sync_does_not_change_n_a_until_sync(tmp_path):
    root, path = synced(tmp_path)
    con = migrations.migrated(path)
    before = numbers(con, "alpha")
    assert ("alpha", "long_context.doc") in before[2]
    f = root / "configs" / "alpha.yaml"
    cfg = yaml.safe_load(f.read_text())
    cfg["info"]["context"] = 16384
    f.write_text(yaml.safe_dump(cfg))
    assert numbers(con, "alpha") == before
    assert "configs" in sync.due(con, root)
    raw = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    assert dict(raw.execute("SELECT name, context FROM config"))["alpha"] == 4096
    sync.run(con, root, log=lambda *a: None)
    assert ("alpha", "long_context.doc") not in numbers(con, "alpha")[2]
    con.close()
