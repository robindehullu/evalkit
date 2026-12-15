"""Exploration studies: a dry run lists what would run and touches nothing (no server stopped, no tool started)."""
import pytest
import yaml

from evalkit import explore, explore_plan, migrations, runner


@pytest.fixture
def planned_root(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "explore").mkdir()
    (tmp_path / "configs" / "base.yaml").write_text(yaml.safe_dump(
        {"endpoint": {"type": "llama-server", "binary": "/nonexistent/llama-server", "model": "/nonexistent/m.gguf",
                      "args": ["-c", "8192"]}}))
    (tmp_path / "explore" / "plan.yaml").write_text(yaml.safe_dump(
        {"description": "a planned study", "groups": {"g": {"base": "base"}}, "consider": ["kv_quant"], "rounds": 1}))
    return tmp_path


def test_dry_run_of_a_planned_study_stops_nothing_and_surveys_nothing(planned_root, monkeypatch, capsys):
    def forbidden(*a, **k):
        raise AssertionError("a dry run must not do this")
    monkeypatch.setattr(runner, "stop_kept", forbidden)
    monkeypatch.setattr(explore_plan, "survey", forbidden)
    con = migrations.migrated(planned_root / "data" / "e.sqlite")
    assert explore.run(con, planned_root, "plan", dry_run=True) is None
    assert con.execute("SELECT COUNT(*) FROM explore_run").fetchone()[0] == 0
    assert "survey" in capsys.readouterr().out


def test_survey_shows_the_plan_and_writes_nothing(planned_root, monkeypatch):
    stopped = []
    monkeypatch.setattr(runner, "stop_kept", stopped.append)
    monkeypatch.setattr(explore_plan, "survey", lambda study, cfgs, root: {"g": {}})
    monkeypatch.setattr(explore_plan, "plan", lambda study, cfgs, facts, root: {"candidates": [], "notes": {}})
    monkeypatch.setattr(explore_plan, "describe", lambda facts, notes: [])
    con = migrations.migrated(planned_root / "data" / "e.sqlite")
    assert explore.run(con, planned_root, "plan", dry_run=True, survey=True) is None
    assert stopped == [planned_root / "data"]
    assert con.execute("SELECT COUNT(*) FROM explore_run").fetchone()[0] == 0
