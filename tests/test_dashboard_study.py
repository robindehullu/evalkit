"""The dashboard's study endpoints (/api/studies, /api/study): explore.summary as JSON, with a made-up study run
(built as in test_explore_score.py) in the temporary database."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_dashboard_http import client, dash  # noqa: E402,F401  (fixtures)
import test_explore_score as S  # noqa: E402
from evalkit import explore, migrations  # noqa: E402

KV8 = {**S.SPEC, "settings": {**S.SPEC["settings"], "kv": "q8_0"}}


def make_study(path, anchor=False):
    """A run with a reference, a candidate that holds, one that differs and one not scored, with prefill depths (int
    keys in summary()), a recall result and an objective; optionally an anchor group with its own pick."""
    con = migrations.migrated(path)
    spec = {"objective": {"decode": 1.0, "prefill": {"4096": 0.5}}, **({"anchor": "a"} if anchor else {})}
    run = S.Run(con, spec)
    run.add("ref", ref=True, prefill={4096: 1000.0}, recall=True)
    run.add("good", 150, prefill={4096: 1200.0}, spec=KV8, recall=True)
    run.add("bad", 160, prefill={4096: 1200.0})
    run.add("new", 170)
    run.score("ref", S.SURE)
    run.score("good", S.SURE)
    run.score("bad", S.WORSE)
    if anchor:
        run.add("aref", ref=True, group="a", prefill={4096: 900.0})
        run.score("aref", S.SURE, group="a")
    con.close()
    return run.run_id


def test_studies_lists_runs_newest_first(client, dash):
    first = make_study(dash.DB)
    con = migrations.migrated(dash.DB)
    second = con.execute("INSERT INTO explore_run(study, study_hash, spec, rounds, started_at, status)"
                         " VALUES ('other', 'h', '{\"variant\": \"M-8B Q4_K_M\"}', 2, 5, 'done')").lastrowid
    con.commit()
    con.close()
    status, body = client.get("/api/studies")
    assert status == 200
    assert [r["id"] for r in body] == [second, first]
    assert body[0] == {"id": second, "study": "other", "variant": "M-8B Q4_K_M", "status": "done", "rounds": 2, "started_at": 5.0,
                       "finished_at": None, "live": 0}


def test_a_study_is_summary_as_json(client, dash):
    run_id = make_study(dash.DB)
    status, body = client.get(f"/api/study?run={run_id}")
    assert status == 200
    con = dash.con()
    want = json.loads(json.dumps(explore.summary(con, run_id), default=str))   # what the server says, by one rule
    assert body == want
    rows = {r["name"]: r for r in body["groups"]["g"]["rows"]}
    assert rows["good"]["quality"] == "holds" and rows["bad"]["quality"] == "differs"
    assert rows["new"]["pending"] is True
    assert rows["good"]["score"]["margin"] == 0 and rows["good"]["merit"] is not None
    assert rows["ref"]["prefill"]["4096"]["prompt_tps"] == 1000.0   # int depths are strings in JSON
    assert body["groups"]["g"]["pick"]["name"] == "good"
    assert "anchor" not in body


def test_an_anchor_comes_with_the_study(client, dash):
    run_id = make_study(dash.DB, anchor=True)
    status, body = client.get(f"/api/study?run={run_id}")
    assert status == 200 and body["anchor"]["group"] == "a"
    assert body["anchor"]["pick"] == "aref" and body["anchor"]["groups"]["g"]["pick"] == "good"
    assert body["anchor"]["groups"]["g"]["score"]["margin"] == 0


@pytest.mark.parametrize("query,status", [("run=999", 404), ("run=abc", 400), ("", 400)])
def test_a_bad_study_request_is_an_http_error(client, query, status):
    code, body = client.get("/api/study?" + query)
    assert code == status and "error" in body


def _strict(raw):
    def refuse(name):
        raise ValueError(f"not JSON: {name}")
    return json.loads(raw, parse_constant=refuse)


def test_non_finite_numbers_are_null_so_a_browser_can_parse_the_body(client, dash, monkeypatch):
    import http.client
    monkeypatch.setattr(dash.explore, "summary", lambda con, run_id: {
        "run": {"id": run_id}, "groups": {"g": {"rows": [{"score": {"margin": float("inf"), "x": [float("nan"), 1.5]}}]}}})
    run_id = make_study(dash.DB)
    conn = http.client.HTTPConnection("127.0.0.1", client.port, timeout=30)
    conn.request("GET", f"/api/study?run={run_id}", headers={"Host": f"127.0.0.1:{client.port}"})
    r = conn.getresponse()
    body = _strict(r.read())
    assert r.status == 200
    assert body["groups"]["g"]["rows"][0]["score"] == {"margin": None, "x": [None, 1.5]}
