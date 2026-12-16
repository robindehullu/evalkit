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


# ---------- the queue's hold ----------

def a_study_run(con, names=("c1", "c2", "c3")):
    rid = con.execute("INSERT INTO explore_run(study, study_hash, spec, rounds, started_at, status)"
                      " VALUES ('grid', 'h', '{}', 1, 0, 'running')").lastrowid
    ids = {("g", n): (con.execute("INSERT INTO explore_candidate(explore_run_id, grp, name) VALUES (?, 'g', ?)",
                                  (rid, n)).lastrowid, {}) for n in names}
    con.commit()
    return rid, ids, [{"group": "g", "name": n} for n in names]


@pytest.mark.parametrize("queued", [True, False])
def test_the_hold_stops_a_queued_study_between_candidates(queue_root, monkeypatch, queued):
    rq = queue_root
    con = migrations.db.connect(rq.db_file())
    rid, ids, cands = a_study_run(con)
    monkeypatch.setattr(explore, "_register", lambda *a: ids)
    ran = []

    def candidate(con, root, spec, cid, rnd, params, label):
        ran.append(label)
        rq.hold()                                    # put on hold while the first candidate runs
        return "ok"
    monkeypatch.setattr(explore, "run_candidate", candidate)
    if queued:
        monkeypatch.setenv(rq.ITEM_ENV, "7")
        with pytest.raises(SystemExit) as e:
            explore._run_stage(con, rq.ROOT, rid, {"race": False}, cands, 1, 1, {})
        assert e.value.code == rq.HELD_RC and ran == ["g/c1"]
        assert con.execute("SELECT status FROM explore_run WHERE id = ?", (rid,)).fetchone()[0] == "interrupted"
    else:                                            # a study started by hand is not the queue's
        assert explore._run_stage(con, rq.ROOT, rid, {"race": False}, cands, 1, 1, {}) == "done"
        assert ran == ["g/c1", "g/c2", "g/c3"]
