"""How far a run is comes from the to_run view (what the runner counts), not from arithmetic of the dashboard's own."""
import sqlite3
import sys
from pathlib import Path

import pytest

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


def set_answers(dash, config, task, values):
    """Give config's counting answers to `task` in the suite core these (score, duration, generated tokens), by rep."""
    ids = [r["sample_id"] for r in dash.rows("SELECT sample_id FROM scope_answer WHERE scope = 'core' AND config = ?"
                                             " AND task_id = ? AND counts ORDER BY rep", (config, task))]
    assert len(ids) == len(values)
    con = sqlite3.connect(dash.DB)
    for sid, (score, duration, tokens) in zip(ids, values):
        con.execute("UPDATE sample SET duration_s = ?, gen_tokens = ? WHERE id = ?", (duration, tokens, sid))
        con.execute("UPDATE grade SET score = ? WHERE sample_id = ?", (score, sid))
    con.commit()
    con.close()


def set_config(dash, config, **cols):
    con = sqlite3.connect(dash.DB)
    for k, v in cols.items():
        con.execute(f"UPDATE config SET {k} = ? WHERE name = ?", (v, config))
    con.commit()
    con.close()


@pytest.fixture
def two_variants(dash):
    set_config(dash, "gamma", status="archived")   # leaves alpha and beta, two model variants


def test_a_runs_tasks_show_their_means_over_the_model_variants(dash, running, two_variants):
    """Each model variant weighs the same, whatever its number of answers; archived and test configs are left out."""
    run = dash.live()["active"][0]
    task = next(x["task_id"] for x in run["reps"] if x["status"] == "running")
    assert task == "math.mul"
    set_answers(dash, "alpha", task, [(1.0, 10, 100)])
    set_answers(dash, "beta", task, [(0.0, 4, 200), (0.5, 9, 400)])   # score 0.25, 6 s, 300 tokens
    means = dash.live()["active"][0]["task_means"]
    assert {"math.old", "knowledge.capital"} < set(means) <= {x["task_id"] for x in run["reps"]}   # not only the running one
    assert means[task] == {
        "variants": 2, "answers": 3, "score": pytest.approx(0.625),
        "task_duration_s": pytest.approx(8), "tokens": pytest.approx(200)}
    for status in ("archived", "test"):
        set_config(dash, "beta", status=status)
        m = dash.live()["active"][0]["task_means"]["math.mul"]
        assert (m["variants"], m["answers"], m["score"], m["tokens"]) == (1, 1, 1.0, 100), status
    set_config(dash, "alpha", status="archived")
    assert dash.live()["active"][0]["task_means"] == {}


def test_two_configs_of_a_model_variant_are_one_in_a_tasks_mean(dash, running, two_variants):
    label, vision = dash.rows("SELECT label, vision FROM config WHERE name = 'alpha'")[0].values()
    set_config(dash, "beta", label=label, vision=vision)
    m = dash.live()["active"][0]["task_means"]["math.mul"]
    assert (m["variants"], m["answers"]) == (1, 3)


def test_the_rep_being_asked_again_shows_as_running_not_as_its_old_answer(dash, running):
    """An answer held back by a reply limit still counts, and its rep is still to run."""
    con = sqlite3.connect(dash.DB)
    con.execute("UPDATE sample SET outdated_limit = 1 WHERE run_id = 3")
    con.commit()
    con.close()
    run = dash.live()["active"][0]
    todo = dash.rows("SELECT * FROM run_todo WHERE run_id = ? ORDER BY rep, task_id", (run["run_id"],))
    now, later = todo[0], next(t for t in todo[1:] if t["answered"])
    assert now["answered"]   # the case under test: the rep being worked on has an old answer
    rows_of = lambda t: [x for x in run["reps"] if (x["task_id"], x["rep"]) == (t["task_id"], t["rep"])]
    assert [x["status"] for x in rows_of(now)] == ["running"]
    assert [(x["status"], x["out_of_date"]) for x in rows_of(later)] == [("ok", 1)]
