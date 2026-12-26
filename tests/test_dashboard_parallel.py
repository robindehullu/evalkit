"""The dashboard and parallel tests: the endpoints (/api/parallels, /api/parallel) as parallel.summary gives them, the
live run on /api/live, and queue items of kind parallel, with made-up runs in the temporary database."""
import json
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_dashboard_http import client, dash  # noqa: E402,F401  (fixtures)
from evalkit import db, migrations, parallel  # noqa: E402

SPEC = {"description": "two engines", "configs": ["alpha", "beta", "gamma"], "levels": [1, 2], "context": 2048,
        "seed": 42, "workloads": {"chat": {"max_tokens": 512, "text_hash": "h"}}, "requests": {"1": 24, "2": 24}}


def make_run(path, test="pair", status="done", started=100.0, queue_item_id=None):
    """A run of three configs: alpha ran both levels (level 2 gains), beta did not start, gamma has no level yet."""
    con = migrations.migrated(path)
    run = con.execute("INSERT INTO parallel_run (test, test_hash, spec, started_at, status, queue_item_id)"
                      " VALUES (?, 'h', ?, ?, ?, ?)", (test, json.dumps(SPEC), started, status, queue_item_id)).lastrowid
    for i, (config, outcome, detail) in enumerate((("alpha", "done" if status == "done" else None, None),
                                                   ("beta", "start_failed", "out of memory"), ("gamma", None, None))):
        sid = con.execute("INSERT INTO parallel_setup (parallel_run_id, position, config, spec, load_s, outcome, detail)"
                          " VALUES (?,?,?,?,?,?,?)", (run, i, config, json.dumps({"engine": "command"}), 2.5,
                                                      outcome, detail)).lastrowid
        if config != "alpha":
            continue
        for level in (1, 2):
            for n in range(24):
                con.execute(
                    "INSERT INTO parallel_request (parallel_setup_id, workload, level, n, client, started_at, ttft_s,"
                    " duration_s, prompt_tokens, cached_tokens, gen_tokens, vram_peak_mib, gpu_power_avg_w)"
                    " VALUES (?, 'chat', ?, ?, ?, ?, 0.5, 2.0, 100, 0, 61, 20480, 300)",
                    (sid, level, n, n % level, 1000 + 2.0 * (n // level)))
    con.commit()
    con.close()
    return run


def make_live(path, run, pid=None):
    con = db.connect(path)
    now = time.time()
    con.execute("INSERT OR REPLACE INTO lease (resource, holder_pid, purpose, parallel_run_id, acquired_at,"
                " renewed_at, expires_at) VALUES ('gpu', ?, 'parallel', ?, ?, ?, ?)",
                (pid or os.getpid(), run, now, now, now + 60))
    con.commit()
    con.close()


def queue_item(path, state="waiting", test="pair", **cols):
    con = migrations.migrated(path)
    row = {"kind": "parallel", "parallel": test, "state": state, "position": 0, "added_at": 1.0,
           "estimate": json.dumps({"eta_s": 600, "basis": "48 requests one after another"}), **cols}
    iid = con.execute(f"INSERT INTO queue_item ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                      list(row.values())).lastrowid
    con.commit()
    con.close()
    return iid


def test_no_runs_is_an_empty_list(client):
    assert client.get("/api/parallels") == (200, [])


def test_runs_are_listed_newest_first_with_their_state(client, dash):
    first = make_run(dash.DB)
    second = make_run(dash.DB, test="other", status="running", started=200.0)   # nothing holds the GPU for it
    status, body = client.get("/api/parallels")
    assert status == 200
    assert [(r["id"], r["test"], r["state"]) for r in body] == [(second, "other", "stalled"), (first, "pair", "done")]


def test_a_run_is_summary_as_json(client, dash):
    run = make_run(dash.DB)
    status, body = client.get(f"/api/parallel?run={run}")
    assert status == 200
    con = dash.con()
    want = json.loads(json.dumps(parallel.summary(con, run)))
    assert body.pop("state") == "done"
    assert body == want
    alpha, beta, gamma = body["setups"]
    assert alpha["levels"][1]["gain"] > 1 and alpha["levels"][0]["ttft_p95_s"] is not None
    assert beta["outcome_text"] and beta["detail"] == "out of memory" and beta["levels"] == []
    assert gamma["outcome_text"] is None


@pytest.mark.parametrize("query,status", [("run=999", 404), ("run=abc", 400), ("", 400)])
def test_a_bad_parallel_request_is_an_http_error(client, query, status):
    code, body = client.get("/api/parallel?" + query)
    assert code == status and "error" in body


def test_a_running_test_is_on_live_while_its_lease_is(client, dash):
    run = make_run(dash.DB, status="running")
    assert client.get("/api/live")[1]["parallels"] == []
    make_live(dash.DB, run)
    status, body = client.get("/api/live")
    assert status == 200 and body["active"] == []
    [x] = body["parallels"]
    assert (x["run"]["id"], x["state"], len(x["setups"])) == (run, "running", 3)
    assert x["progress"] == {"done": 4, "total": 6}   # alpha's two stored, beta's two no longer to come, gamma's two open


def test_the_queue_shows_parallel_items_with_the_estimate_they_were_queued_with(client, dash):
    """A parallel item has no suite or config to estimate from."""
    waiting = queue_item(dash.DB)
    postponed = queue_item(dash.DB, "postponed", position=1)
    running = queue_item(dash.DB, "running", position=2, started_at=2.0)
    status, q = client.get("/api/queue")
    assert status == 200, q
    assert [(x["id"], x["kind"], x["parallel"], x["state"]) for x in q["items"]] == [
        (waiting, "parallel", "pair", "waiting"), (postponed, "parallel", "pair", "postponed"),
        (running, "parallel", "pair", "running")]
    assert all(x["estimate"] == {"eta_s": 600, "basis": "48 requests one after another"} for x in q["items"])


def test_the_gpu_says_which_parallel_run_holds_it(client, dash):
    run = make_run(dash.DB, status="running")
    make_live(dash.DB, run)
    gpu = client.get("/api/queue")[1]["gpu"]
    assert gpu["parallel_run_id"] == run and f"parallel run {run}" in gpu["text"]


def test_a_postponed_parallel_item_can_be_requeued(client, dash):
    iid = queue_item(dash.DB, "postponed")
    status, body = client.post("/api/queue/requeue", {"id": iid})
    assert status == 200, body
    assert client.get("/api/queue")[1]["items"][0]["state"] == "waiting"


def test_the_process_list_knows_parallel_tests(dash, monkeypatch):
    from dashboard import machine
    patterns = []
    monkeypatch.setattr(machine, "_pgrep", lambda *a: patterns.append(a) or [])
    monkeypatch.setattr(machine.runner, "server_groups", lambda datadir: [])
    machine.evalkit_processes(dash.ROOT / "data")
    import re
    assert re.search(patterns[0][1], "python .venv/bin/evalkit parallel qwen4-35b-a3b-engines")


def test_the_tab_and_its_module_are_served(client):
    assert client.call("GET", "/static/parallel.js")[2].startswith("text/javascript")
    assert 'id="parallel"' in client.get("/")[1]
