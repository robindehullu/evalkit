"""How far a run is comes from the to_run view (what the runner counts), not from arithmetic of the dashboard's own."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from test_dashboard_http import client, dash  # noqa: E402,F401  (fixtures)
from test_views_golden import running  # noqa: E402,F401  (a run of alpha's current version is going)


def test_run_progress_is_the_runners_count(dash):
    runs = dash.rows("SELECT * FROM fact_run")
    assert len(runs) == 7
    for r in runs:
        p = dash.rows("SELECT * FROM run_progress WHERE run_id = ?", (r["run_id"],))[0]
        want_to_run = dash.rows("SELECT COUNT(*) AS n FROM to_run WHERE suite_version_id = ? AND config = ?",
                                (r["suite_version_id"], r["config"]))[0]["n"]
        asked = dash.rows("SELECT COUNT(*) AS n FROM suite_version_slot sl WHERE sl.suite_version_id = ? AND NOT EXISTS"
                          " (SELECT 1 FROM config_task_na n WHERE n.config = ? AND n.task_id = sl.task_id)",
                          (r["suite_version_id"], r["config"]))[0]["n"]
        assert (p["total"], p["to_run"], p["done"]) == (asked, want_to_run, asked - want_to_run), r["run_id"]


def test_a_resumed_run_shows_the_answers_earlier_runs_left(dash, running):
    run_id = dash.rows("SELECT id FROM run WHERE status = 'running'")[0]["id"]
    kept = dash.rows("SELECT * FROM run_answer WHERE for_run = ? AND kept", (run_id,))
    assert {a["run_id"] for a in kept} == {3}   # alpha's current version answered them in run 3
    assert len(kept) == 7 and sum(1 for a in kept if a["out_of_date"]) == 0
    p = dash.rows("SELECT * FROM run_progress WHERE run_id = ?", (run_id,))[0]
    assert (p["reused"], p["out_of_date"], p["done"], p["total"]) == (7, 0, 7, 10)


def test_a_run_todo_lists_what_the_to_run_view_lists(dash):
    for run_id, config, suite_version in ((3, "alpha", 1), (4, "beta", 1)):
        todo = {(t["task_id"], t["rep"]) for t in dash.rows("SELECT * FROM run_todo WHERE run_id = ?", (run_id,))}
        want = {(t["task_id"], t["rep"]) for t in dash.rows(
            "SELECT * FROM to_run WHERE config = ? AND suite_version_id = (SELECT suite_version_id FROM run WHERE id = ?)",
            (config, run_id))}
        assert todo == want and todo
