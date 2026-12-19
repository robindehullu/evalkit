"""A config's model variant has one owner, configs.display_name: every path that makes a config row stores its
label from it, and the views read that label as it is. On the fixture history
(tests/test_ledger_fixture.py) against a stub server: no GPU, no live database."""
import shutil

import pytest

from evalkit import configs, db, migrations, runner, sync
from test_ledger_errors import stub
from test_ledger_fixture import synced
from test_ledger_rules import point_alpha_at, reply

QUIET = dict(log=lambda *a: None)


@pytest.fixture
def history(tmp_path):
    root, path = synced(tmp_path)
    con = migrations.migrated(path)
    yield root, con
    con.close()


def variant(con, name):
    return con.execute("SELECT label FROM config WHERE name = ?", (name,)).fetchone()[0]


def test_sync_stores_a_config_row_before_its_first_run(history):
    """delta gets a config row at sync, with the label display_name gives, before it has run."""
    root, con = history
    httpd = stub(lambda n: reply("ANSWER: 4"))
    point_alpha_at(root, httpd.server_port)
    shutil.copy(root / "configs" / "alpha.yaml", root / "configs" / "delta.yaml")
    sync.run(con, root, **QUIET)
    want = configs.display_name(configs.load_all(root)["delta"], configs.load_models(root))
    assert want != "delta"
    assert con.execute("SELECT label FROM config WHERE name = 'delta'").fetchone()[0] == want
    try:
        runner.run(con, root, "extra", "delta", auto_grade=False)
    finally:
        httpd.shutdown()
    assert variant(con, "delta") == want


def test_a_config_row_needs_a_label(history):
    _, con = history
    spec = {"name": "epsilon", "engine": "external", "url": "u", "served_model": "m"}
    with pytest.raises(ValueError):
        db.upsert_config_version(con, "epsilon", spec, label="")
    assert con.execute("SELECT 1 FROM config WHERE name = 'epsilon'").fetchone() is None
    db.upsert_config_version(con, "epsilon", spec, label="Epsilon Q4")
    assert variant(con, "epsilon") == "Epsilon Q4"


def test_every_config_yaml_has_the_stored_label(history):
    """sync stores display_name for every config with a yaml."""
    root, con = history
    yamls, models = configs.load_all(root), configs.load_models(root)
    got = {r[0]: r[1] for r in con.execute("SELECT name, label FROM config")}
    assert got == {name: configs.display_name(yamls[name], models) for name in yamls}
