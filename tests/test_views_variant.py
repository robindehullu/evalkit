"""A config's model variant has one owner, configs.display_name: every path that makes a config row stores its
label from it, and the views (config_variant) read that label as it is. On the fixture history
(tests/test_ledger_fixture.py) against a stub server: no GPU, no live database."""
import shutil

import pytest

from evalkit import configs, db, migrations, runner, sync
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


def variant(con, name):
    return con.execute("SELECT variant FROM config_variant WHERE config = ?", (name,)).fetchone()[0]


def test_a_configs_first_run_stores_its_model_variant(history):
    """delta has no config row until it first runs (sync only labels configs that have one): the run makes it, with
    the label display_name gives, not with the config's name."""
    root, con = history
    httpd = stub(lambda n: reply("ANSWER: 4"))
    point_alpha_at(root, httpd.server_port)
    shutil.copy(root / "configs" / "alpha.yaml", root / "configs" / "delta.yaml")
    sync.run(con, root, **QUIET)
    assert con.execute("SELECT 1 FROM config WHERE name = 'delta'").fetchone() is None
    try:
        runner.run(con, root, "extra", "delta", auto_grade=False)
    finally:
        httpd.shutdown()
    want = configs.display_name(configs.load_all(root)["delta"], configs.load_models(root))
    assert want != "delta"
    assert con.execute("SELECT label FROM config WHERE name = 'delta'").fetchone()[0] == want
    assert variant(con, "delta") == want


def test_a_config_row_needs_a_label(history):
    _, con = history
    spec = {"name": "epsilon", "endpoint": {"type": "openai", "url": "u", "model": "m"}}
    with pytest.raises(ValueError):
        db.upsert_config_version(con, "epsilon", spec, label="")
    assert con.execute("SELECT 1 FROM config WHERE name = 'epsilon'").fetchone() is None
    db.upsert_config_version(con, "epsilon", spec, label="Epsilon Q4")
    assert variant(con, "epsilon") == "Epsilon Q4"


def test_config_variant_shows_the_stored_label_of_every_config(history):
    """sync stores display_name for every config with a yaml; config_variant shows exactly that."""
    root, con = history
    yamls, models = configs.load_all(root), configs.load_models(root)
    got = {r[0]: r[1] for r in con.execute("SELECT config, variant FROM config_variant")}
    assert got == {name: configs.display_name(yamls[name], models) for name in got}
