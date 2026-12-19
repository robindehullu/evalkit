"""Exploration studies: a dry run lists what would run and touches nothing (no server stopped, no tool started)."""
import pytest
import yaml

from evalkit import explore, explore_plan, migrations, runner


@pytest.fixture
def planned_root(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "explore").mkdir()
    (tmp_path / "configs" / "base.yaml").write_text(yaml.safe_dump(
        {"engine": "llama-server", "build": "/nonexistent/llama-server", "model": {"file": "/nonexistent/m.gguf"},
         "settings": {"context": 8192}}))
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
    monkeypatch.setattr(explore_plan, "plan",
                        lambda study, cfgs, facts, root: {"candidates": [], "notes": {},
                                                          "options": {"g": {}}})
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

    def candidate(con, root, spec, cid, rnd, params, label, recall=False, **k):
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


# ---------- no write lock held while a server starts or a model answers ----------

def others_can_write(path):
    """True when another connection (the queue, a lease renewal) gets the write lock at once."""
    import sqlite3
    c = sqlite3.connect(path, timeout=0.2, isolation_level=None)
    try:
        c.execute("UPDATE queue_control SET on_hold = 1 - on_hold")
        return True
    except sqlite3.OperationalError as e:
        if e.sqlite_errorcode != sqlite3.SQLITE_BUSY:
            raise
        return False
    finally:
        c.close()


def test_pass_2_holds_no_write_lock_while_a_server_starts(queue_root, monkeypatch):
    rq = queue_root
    con = migrations.db.connect(rq.db_file())
    rid, ids, _ = a_study_run(con, names=("ref", "c2"))
    for cid, _ in ids.values():
        con.execute("UPDATE explore_candidate SET spec = '{\"engine\": \"llama-server\"}' WHERE id = ?", (cid,))
        con.execute("INSERT INTO explore_measure(candidate_id, round, probe, status) VALUES (?, 1, 'end', 'ok')", (cid,))
        con.execute("INSERT INTO explore_measure(candidate_id, round, probe, status, gen_tps) VALUES (?, 1, 'long', 'ok', 10)",
                    (cid,))
    con.commit()
    seen = []

    class Server:
        engine = type("E", (), {"distributions": True})()

        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            seen.append(others_can_write(rq.db_file()))
            return self

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(runner, "Server", Server)
    monkeypatch.setattr(explore, "measure_dist", lambda *a: None)
    monkeypatch.setattr(explore, "long_text", lambda root: "text")
    cands = [{"group": "g", "name": n, "cfg": {"engine": "llama-server"}, "recall": False} for n in ("ref", "c2")]
    explore._pass2(con, rq.ROOT, rid, {"objective": {"decode": 1.0}}, cands, {**explore.PROBE, "depths": []})
    assert seen and all(seen)


def test_registering_candidates_holds_no_write_lock_while_a_setup_resolves(queue_root, monkeypatch):
    """Resolving a setup can hash a model file for minutes: nothing of the run's may hold the write lock meanwhile."""
    rq = queue_root
    con = migrations.db.connect(rq.db_file())
    rid, _, _ = a_study_run(con, names=())
    seen = []

    def resolve(con, cfg, store=True):
        seen.append(others_can_write(rq.db_file()))
        return {"name": cfg["name"]}
    monkeypatch.setattr(explore.configs, "resolve", resolve)
    cands = [{"group": "g", "name": n, "cfg": {"name": n}, "axes": {}, "is_reference": n == "a"} for n in "abc"]
    explore._register(con, rid, {"groups": {"g": {"base": "base"}}}, cands, 1)
    assert seen == [True, True, True]


def test_a_study_that_lost_the_gpu_stops_at_its_next_candidate(queue_root, monkeypatch):
    import os
    from conftest import queue_db
    rq = queue_root
    con = migrations.db.connect(rq.db_file())
    rid, ids, cands = a_study_run(con)
    monkeypatch.setattr(explore, "_register", lambda *a: ids)
    ran = []

    def candidate(con, root, spec, cid, rnd, params, label, recall=False, **k):
        ran.append(label)
        c = queue_db(rq)                        # this process was stopped past its lease; another took the GPU
        c.execute("UPDATE lease SET expires_at = 0 WHERE resource = 'gpu'")
        c.close()
        assert rq.Lease(rq.db_file(), "gpu", "run", pid=os.getppid()).take()
        return "ok"
    monkeypatch.setattr(explore, "run_candidate", candidate)
    with rq.gpu_lease(rq.db_file(), "study") as lease:
        with pytest.raises(rq.LeaseLost):
            explore._run_stage(con, rq.ROOT, rid, {"race": False}, cands, 1, 1, {}, lease=lease)
    assert ran == ["g/c1"]


def test_a_study_run_records_the_model_variant_it_covers(queue_root, monkeypatch):
    """The Studies tab and the report name the variant (model, quant, mode) a study tunes, as it was when it ran."""
    rq = queue_root
    base = yaml.safe_load((rq.ROOT / "configs" / "base.yaml").read_text())
    (rq.ROOT / "configs" / "base.yaml").write_text(yaml.safe_dump({**base, "info": {"model": "m-8b", "quant": "UD-Q4_K_M"}}))

    class Started(Exception):
        pass

    def stage(*a, **k):
        raise Started
    monkeypatch.setattr(explore, "_run_stage", stage)
    monkeypatch.setattr(explore, "_register", lambda *a, **k: [])
    con = migrations.db.connect(rq.db_file())
    with pytest.raises(Started):
        explore.run(con, rq.ROOT, "grid", rounds=1)
    rid = con.execute("SELECT id FROM explore_run WHERE study = 'grid'").fetchone()["id"]
    assert explore.summary(con, rid)["variant"] == "M-8B Q4_K_M"
