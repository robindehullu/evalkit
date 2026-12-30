"""Readers that do not sync (report, estimate, dashboard) use what the last sync stored. A yaml edited after that
does not change n/a until `evalkit sync`; a dry run and a report say when a sync is due."""
import sqlite3

import pytest
import yaml

from evalkit import configs, estimate, migrations, specs, support, sync
from test_fixture import synced


@pytest.mark.parametrize("cfg, thinks", [
    ({"engine": "llama-server"}, True),
    ({"engine": "llama-server", "args": ["--reasoning", "on", "--reasoning-budget", "512"]}, True),
    ({"engine": "llama-server", "args": ["--jinja", "-rea", "off"]}, False),
    ({"engine": "llama-server", "args": ["--reasoning-budget", "0"]}, False),
    ({"engine": "vllm", "args": ["--reasoning-parser", "qwen3"]}, True),
    ({"engine": "vllm", "request_extra": {"chat_template_kwargs": {"enable_thinking": False}}}, False),
    ({"engine": "llama-server", "request_extra": {"chat_template_kwargs": {"enable_thinking": True}}}, True),
    ({"engine": "command", "info": {"model": "plain"}}, False),
])
def test_whether_a_config_thinks(cfg, thinks):
    assert support.thinks(cfg, {"plain": {"thinking": False}}) is thinks


def numbers(con, config):
    plan = estimate.plan("core", config, con=con, load=False)
    na = {(r["config"], r["task_id"]) for r in con.execute("SELECT config, task_id FROM config_task_na")}
    expected = {r["config"]: r["expected"] for r in con.execute(
        "SELECT config, expected FROM leaderboard WHERE scope = 'core'")}
    return plan["to_run"], plan["reused"], na, expected.get(config)


def test_sync_writes_a_config_row_with_vision_context_and_thinking(tmp_path):
    root, path = synced(tmp_path)
    con = migrations.migrated(path)
    rows = {r["name"]: (r["vision"], r["context"]) for r in con.execute("SELECT name, vision, context FROM config")}
    assert rows["alpha"] == (0, 4096)
    assert rows["beta"][0] == 1
    assert dict(con.execute("SELECT name, thinking FROM config").fetchall()) == {"alpha": 1, "beta": 1, "gamma": 1}
    f = root / "configs" / "alpha.yaml"
    f.write_text(yaml.safe_dump({**yaml.safe_load(f.read_text()),
                                 "request_extra": {"chat_template_kwargs": {"enable_thinking": False}}}))
    sync.run(con, root, log=lambda *a: None)
    assert dict(con.execute("SELECT name, thinking FROM config").fetchall()) == {"alpha": 0, "beta": 1, "gamma": 1}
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


def test_a_question_in_a_language_the_maker_does_not_list_is_na_and_makes_no_new_version(tmp_path):
    """alpha and gamma run textm, whose list the test changes; beta's model has no list, so it is asked everything."""
    root, path = synced(tmp_path)
    con = migrations.migrated(path)

    def edit(f, change):
        d = yaml.safe_load(f.read_text())
        change(d)
        f.write_text(yaml.safe_dump(d))

    def state(languages):
        edit(root / "models.yaml", lambda d: d["models"]["textm"].update(languages=languages))
        sync.run(con, root, log=lambda *a: None)
        na = {(r["config"], r["na"]) for r in con.execute(
            "SELECT config, na FROM config_task_na WHERE task_id = 'knowledge.capital' AND na_kind = 'language'")}
        counted = {r[0] for r in con.execute(
            "SELECT DISTINCT config FROM fact_answer WHERE task_id = 'knowledge.capital' AND counts")}
        return na, counted

    versions = "SELECT id, version, is_current FROM task_version WHERE task_id = 'knowledge.capital'"
    before = [tuple(r) for r in con.execute(versions)]
    edit(root / "tasks" / "knowledge" / "capital" / "task.yaml", lambda d: d.update(language="nl"))
    everyone = state(["en", "nl"])
    assert everyone[0] == set() and {"alpha", "beta"} <= everyone[1]
    na, counted = state(["en"])
    assert na == {("alpha", "no Dutch"), ("gamma", "no Dutch")}
    assert counted == everyone[1] - {"alpha", "gamma"}
    assert state(["en", "nl"]) == everyone   # the answers were left out, not lost
    assert [tuple(r) for r in con.execute(versions)] == before
    con.close()


@pytest.mark.parametrize("languages", ["en", ["Dutch"], [False], []])   # yaml reads `no` (Norwegian) as false
def test_a_wrong_language_list_in_models_yaml_is_refused(tmp_path, languages):
    (tmp_path / "models.yaml").write_text(yaml.safe_dump({"models": {"m": {"languages": languages}}}))
    with pytest.raises(specs.SpecError, match="models.yaml: m.languages"):
        configs.load_models(tmp_path)
