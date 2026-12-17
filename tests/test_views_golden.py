"""The dashboard API's numbers on the fixture history (test_ledger_fixture.py), pinned in tests/golden/dashboard_api.json.
A change to a rule shows here as a changed number: say why in the commit and update the golden file by hand."""
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from conftest import hold_lease  # noqa: E402
from evalkit import runqueue  # noqa: E402
from test_dashboard_http import client, dash  # noqa: E402,F401  (fixtures)

GOLDEN = Path(__file__).parent / "golden" / "dashboard_api.json"
LB = ("core", "everything", "speed")


def settle(x, nd=9):
    """JSON-able and comparable: floats rounded, keys sorted by the JSON dump."""
    if isinstance(x, float):
        return round(x, nd)
    if isinstance(x, dict):
        return {k: settle(v, nd) for k, v in x.items()}
    if isinstance(x, list):
        return [settle(v, nd) for v in x]
    return x


@pytest.fixture
def running(dash, monkeypatch):
    """alpha's current version is running the core suite now: it resumes the answers earlier runs left."""
    import sqlite3
    c = sqlite3.connect(dash.DB)
    now = time.time()
    cv = c.execute("SELECT cv.id FROM config_version cv JOIN config c ON c.id = cv.config_id"
                   " WHERE c.name = 'alpha' AND cv.is_current = 1").fetchone()[0]
    sv, ph, env = c.execute("SELECT id, params_hash, (SELECT MIN(id) FROM environment) FROM suite_version"
                            " WHERE suite = 'core'").fetchone()
    rid = c.execute("INSERT INTO run (suite, suite_spec, config_version_id, environment_id, params_hash, started_at,"
                    " status, suite_version_id) VALUES ('core', '{}', ?, ?, ?, ?, 'running', ?)",
                    (cv, env, ph, now, sv)).lastrowid
    c.commit()
    c.close()
    hold_lease(runqueue, "gpu", "run", run_id=rid)   # the run is live: the GPU lease is held for it
    monkeypatch.setattr(dash, "run_eta", lambda r: None)
    monkeypatch.setattr(dash, "machine", lambda light=False: None)
    monkeypatch.setattr(dash, "explorations", lambda: [])
    return now


def snapshot(client):
    out = {}
    for path in ("/api/usage", "/api/suites", "/api/labels", *(f"/api/leaderboard?suite={s}" for s in LB)):
        status, body = client.get(path)
        assert status == 200, path
        out[path] = body
    return out


def test_the_api_numbers_are_the_pinned_ones(client):
    got = settle(snapshot(client))
    want = json.loads(GOLDEN.read_text())["static"]
    assert got == want


def test_the_live_run_numbers_are_the_pinned_ones(client, running):
    status, live = client.get("/api/live")
    assert status == 200
    run = live["active"][0]
    got = settle({"progress": run["progress"], "recent": run["recent"], "state": run["state"]})
    got["recent"] = [{k: v for k, v in a.items() if k != "started_at"} for a in got["recent"]]
    got["progress"]["last"] = got["progress"]["last"] is not None
    want = json.loads(GOLDEN.read_text())["live"]
    assert got == want


COMBINED = Path(__file__).parent / "golden" / "combined.json"


def query(q):
    from urllib.parse import urlencode
    return urlencode({k: ",".join(v) if isinstance(v, list) else v for k, v in q.items()})


@pytest.mark.parametrize("key", sorted(json.loads(COMBINED.read_text())))
def test_the_combined_board_numbers_are_the_pinned_ones(client, key):
    """tests/golden/combined.json: what the board computed in the browser before the rule moved to
    evalkit/combined.py (a line-by-line port of that script run on the fixture's /api/overall)."""
    want = json.loads(COMBINED.read_text())[key]
    status, got = client.get("/api/combined?" + query(want["query"]))
    assert status == 200
    got = settle(got)
    want = settle(want)
    assert got["common"] == want["common"] and got["pool"] == want["pool"] and got["categories"] == want["categories"]
    assert {m["config"]: {k: m[k] for k in ("score", "categories", "wall", "tokens", "n", "of", "need_all", "done", "reps")}
            for m in got["models"]} == want["models"]
    assert sorted(c["config"] for c in got["configs"] if c["selected"]) == want["selected"]
    assert {c["config"]: c["out_of_date"] for c in got["configs"]} == want["out_of_date"]
    assert {c["config"]: c["complete"] for c in got["configs"]} == want["complete"]
    assert {c["config"]: c["name"] for c in got["configs"]} == want["names"]
