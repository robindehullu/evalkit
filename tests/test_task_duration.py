"""A task's duration: the geometric mean over its reps, so one rep that runs away counts for less, then the plain mean
over the tasks, so a long task keeps its weight. An answer without a measured duration is left out, never counted as 0."""
import sqlite3

import pytest

from evalkit import combined, db
from test_dashboard_http import client, dash  # noqa: F401  (fixtures)
from test_fixture import synced

# beta's answers in the suite core: sample id -> duration; per task the geometric mean of its reps
SECONDS = {20: 1, 21: 100,       # math.add: 10
           22: 4, 23: 9,         # math.mul: 6
           27: 2, 28: 8,         # vision.count: 4
           24: 1, 25: 1,         # writing.essay: 1
           26: 20,               # knowledge.capital: 20
           29: None,             # long_context.doc: not measured
           31: 600}              # math.old: 600
TASKS = {"math.add": 10, "math.mul": 6, "vision.count": 4, "writing.essay": 1, "knowledge.capital": 20,
         "long_context.doc": None, "math.old": 600}
MEAN = 641 / 6


@pytest.fixture
def timed(tmp_path):
    root, path = synced(tmp_path)
    con = sqlite3.connect(path)
    con.executemany("UPDATE sample SET duration_s = ? WHERE id = ?", [(s, i) for i, s in SECONDS.items()])
    con.commit()
    con.close()
    con = db.connect(path)
    yield root, con
    con.close()


def test_reps_by_geometric_mean_then_tasks_by_mean(timed):
    _, con = timed
    r = con.execute("SELECT * FROM leaderboard WHERE scope = 'core' AND config = 'beta'").fetchone()
    assert r["task_duration_s"] == pytest.approx(MEAN)
    assert r["duration_per_solved_s"] == pytest.approx(MEAN / r["score"])
    got = {x["key"]: x["task_duration_s"] for x in con.execute(
        "SELECT key, task_duration_s FROM leaderboard_task WHERE scope = 'core' AND config = 'beta'")}
    assert got == {k: v if v is None else pytest.approx(v) for k, v in TASKS.items()}


def test_a_duration_that_rounded_to_zero_counts_as_the_shortest_one_stored(timed):
    _, con = timed
    con.execute("UPDATE sample SET duration_s = 0 WHERE id IN (20, 21)")
    got = con.execute("SELECT task_duration_s FROM leaderboard_task WHERE scope = 'core' AND config = 'beta'"
                      " AND key = 'math.add'").fetchone()[0]
    assert got == pytest.approx(0.01)


def test_the_combined_board_has_the_same_duration(timed):
    root, con = timed
    m, = combined.board(con, root, suites=["core"], configs=["beta"],
                        capabilities=["vision", "long_context"])["models"]
    assert m["task_duration_s"] == pytest.approx(MEAN)
    assert m["duration_per_solved_s"] == pytest.approx(MEAN / m["score"])


def test_a_model_without_a_measured_duration_has_none(timed):
    root, con = timed
    con.execute("UPDATE sample SET duration_s = NULL")
    m, = combined.board(con, root, suites=["core"], configs=["beta"],
                        capabilities=["vision", "long_context"])["models"]
    assert m["task_duration_s"] is None and m["duration_per_solved_s"] is None


def test_a_runs_progress_has_the_duration_of_its_answers_and_when_the_last_one_finished(timed):
    _, con = timed
    run = con.execute("SELECT run_id FROM sample WHERE id = 20").fetchone()[0]
    p = con.execute("SELECT * FROM run_progress WHERE run_id = ?", (run,)).fetchone()
    assert p["task_duration_s"] == pytest.approx(MEAN)
    end = con.execute("SELECT MAX(started_at + COALESCE(duration_s, 0)) FROM sample WHERE run_id = ?", (run,)).fetchone()[0]
    assert p["last"] == end
    assert con.execute("SELECT last FROM leaderboard WHERE scope = 'core' AND config = 'beta'").fetchone()[0] == end


def test_the_rep_being_worked_on_started_when_the_one_before_it_finished(timed):
    """The first rep of a run starts when its model has loaded; until then no rep has started."""
    _, con = timed
    started = "SELECT rep_started_at FROM run_progress WHERE run_id = ?"
    run = con.execute("SELECT run_id FROM sample WHERE id = 20").fetchone()[0]
    end = con.execute("SELECT MAX(started_at + COALESCE(duration_s, 0)) FROM sample WHERE run_id = ?", (run,)).fetchone()[0]
    assert con.execute(started, (run,)).fetchone()[0] == end
    new = con.execute("INSERT INTO run (suite, config_version_id, environment_id, params_hash, started_at, status, suite_version_id)"
                      " SELECT suite, config_version_id, environment_id, params_hash, 5000, 'running', suite_version_id FROM run"
                      " WHERE id = ?", (run,)).lastrowid
    assert con.execute(started, (new,)).fetchone()[0] is None
    con.execute("UPDATE run SET load_s = 12.5 WHERE id = ?", (new,))
    assert con.execute(started, (new,)).fetchone()[0] == 5012.5


def test_active_time_adds_up_and_has_the_failed_requests(client, dash):   # noqa: F811
    u = client.get("/api/usage")[1]
    c = sqlite3.connect(dash.DB)
    want = c.execute("SELECT SUM(duration_s) / 3600 FROM sample").fetchone()[0]
    failed = c.execute("SELECT SUM(duration_s) FROM sample WHERE status = 'error'").fetchone()[0]
    c.close()
    assert failed > 0
    for total in (u["total"]["active_hours"], *(sum(x["active_hours"] or 0 for x in u[k]) for k in ("days", "variants", "models"))):
        assert total == pytest.approx(want)
