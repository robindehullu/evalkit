"""The dashboard's HTTP layer: real status codes (no {"error": ...} with 200), a token for every POST, local-only
access, static files. Runs the server in a thread against a temporary evalkit root (the fixture history of
test_fixture.py), a temporary queue and no live database."""
import http.client
import importlib
import json
import os
import socket
import stat
import sys
import types
from pathlib import Path

import pytest

from conftest import free_port, serve
from evalkit import estimate, hw, migrations, runqueue, telemetry

sys.path.insert(0, str(Path(__file__).parent))
import test_fixture as F  # noqa: E402

DASHBOARD = Path(__file__).resolve().parents[1] / "dashboard"


@pytest.fixture
def dash(tmp_path, monkeypatch):
    """The dashboard's server module pointed at a temporary root: its database (migrated and synced), its queue."""
    root, path = F.synced(tmp_path)
    con = migrations.migrated(path)
    con.close()
    monkeypatch.syspath_prepend(str(DASHBOARD.parent))
    server = importlib.import_module("dashboard.server")
    monkeypatch.setattr(server, "ROOT", root)
    monkeypatch.setattr(server, "DB", path)
    monkeypatch.setattr(runqueue, "ROOT", root)
    monkeypatch.setattr(runqueue, "LOGDIR", root / "data" / "logs")
    monkeypatch.setattr(estimate, "_cache", {})   # answer times of an earlier test's database
    return server


class Client:
    """A browser's view of a running dashboard: call(method, path, body, headers) -> (status, parsed body)."""

    def __init__(self, httpd, token):
        self.port, self.token = httpd.server_port, token

    def call(self, method, path, body=None, headers=None, authed=True):
        h = {"Host": f"127.0.0.1:{self.port}", **(headers or {})}
        if method == "POST":
            h.setdefault("Content-Type", "application/json")
            if authed:
                h.setdefault("X-Evalkit", "1")
                h.setdefault("X-Evalkit-Token", self.token)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        conn.request(method, path, body=body if isinstance(body, (bytes, type(None))) else json.dumps(body), headers=h)
        r = conn.getresponse()
        raw = r.read()
        conn.close()
        ctype = r.getheader("Content-Type", "")
        return r.status, (json.loads(raw) if ctype.startswith("application/json") else raw.decode()), ctype

    def get(self, path, **kw):
        return self.call("GET", path, **kw)[:2]

    def post(self, path, body=None, **kw):
        return self.call("POST", path, body, **kw)[:2]


@pytest.fixture
def client(dash):
    httpd = serve(dash.make_server(0))
    token = (dash.ROOT / "data" / "dashboard-token").read_text().strip()
    yield Client(httpd, token)
    httpd.shutdown()
    httpd.server_close()


# ---------- status codes ----------

def test_an_unknown_suite_is_404(client):
    status, body = client.get("/api/leaderboard?suite=no-such-suite")
    assert status == 404 and "no-such-suite" in body["error"]


def test_a_leaderboard_needs_a_suite(client):
    status, body = client.get("/api/leaderboard")
    assert status == 400 and "suite" in body["error"]


@pytest.mark.parametrize("minutes", ["abc", "-5", "0", "99999999"])
def test_a_bad_history_range_is_400(client, minutes):
    status, body = client.get(f"/api/history?minutes={minutes}")
    assert status == 400 and "minutes" in body["error"]


@pytest.mark.parametrize("minutes", [1, 10, 60, 1440])
def test_time_without_readings_keeps_its_width_in_the_history(client, monkeypatch, minutes):
    """The machine was off for the middle half of the range: those points are there, empty."""
    now, span = 1_800_000_000.123, minutes * 60
    monkeypatch.setattr(telemetry, "time", types.SimpleNamespace(time=lambda: now))

    def victoria(params):
        """What VictoriaMetrics answers: a value at every step but those of the middle half, times cut to ms."""
        step = int(params["step"].removesuffix("ms")) / 1000
        ts = [round(params["start"] + i * step, 3) for i in range(round((params["end"] - params["start"]) / step) + 1)]
        on = [t for t in ts if not span / 4 < params["end"] - t < span * 3 / 4]
        return [{"metric": {"__name__": name}, "values": [[t, str(v)] for t in on]}
                for name, v in (("util", 50), ("mem_gib", 1), ("ram_gib", 2.5))]
    monkeypatch.setattr(telemetry, "_ask", victoria)
    points = client.get(f"/api/history?minutes={minutes}")[1]["points"]
    steps = [b["t"] - a["t"] for a, b in zip(points, points[1:])]
    assert max(steps) - min(steps) < 0.01 and sum(steps) + steps[0] == pytest.approx(span)
    assert steps[0] >= 2 * telemetry.EVERY_S
    off = [i for i, p in enumerate(points) if p["util"] is None]
    assert off == list(range(off[0], off[-1] + 1)) and len(off) == pytest.approx(len(points) / 2, abs=2)
    assert off[0] == pytest.approx(len(points) / 4, abs=2)
    assert set(points[off[0]]) == {"t", *telemetry.FIELDS}
    assert (points[0]["util"], points[-1]["mem_gib"], points[-1]["ram_gib"], points[0]["cpu_t"]) == (50, 1, 2.5, None)


def test_a_history_without_any_reading_has_no_points(client, monkeypatch):
    monkeypatch.setattr(telemetry, "_ask", lambda params: [])
    assert client.get("/api/history?minutes=10") == (200, {"minutes": 10, "bucket_s": 2, "points": []})


def test_the_history_is_503_while_its_service_is_off_and_the_readings_of_now_still_come(client, dash, monkeypatch):
    (dash.ROOT / "site.toml").write_text((DASHBOARD.parent / "site.toml").read_text().replace(
        "http://127.0.0.1:8428", f"http://127.0.0.1:{free_port()}"))
    monkeypatch.setenv("EVALKIT_ROOT", str(dash.ROOT))
    status, body = client.get("/api/history?minutes=10")
    assert status == 503 and "no hardware history" in body["error"]
    assert client.get("/api/hardware")[0] == 200


def test_an_unknown_path_is_404_json(client):
    status, body = client.get("/api/nothing-here")
    assert status == 404 and "error" in body


def test_a_bug_is_a_500_not_data_with_200(client, dash, monkeypatch):
    def boom():
        raise RuntimeError("a bug")
    monkeypatch.setattr(dash, "usage", boom)
    status, body = client.get("/api/usage")
    assert status == 500 and "RuntimeError" in body["error"]


def test_the_database_is_opened_read_only(dash):
    import sqlite3
    with dash.con() as c, pytest.raises(sqlite3.OperationalError):
        c.execute("CREATE TABLE oops (a)")


# ---------- POST: header, token, body ----------

def test_a_post_needs_the_evalkit_header(client):
    status, body = client.post("/api/queue/postpone", {}, headers={"X-Evalkit": ""})
    assert status == 403


def test_a_post_needs_the_token(client):
    status, body = client.post("/api/queue/postpone", {}, authed=False, headers={"X-Evalkit": "1"})
    assert status == 401 and "token" in body["error"]
    status, body = client.post("/api/queue/postpone", {}, headers={"X-Evalkit-Token": "wrong"})
    assert status == 401


def test_a_post_with_the_token_works(client):
    status, body = client.post("/api/queue/add", {"suite": "core", "config": "alpha", "notes": "from a test"})
    assert status == 200 and body["ok"]
    status, q = client.get("/api/queue")
    assert status == 200 and [(x["suite"], x["config"], x["state"]) for x in q["items"]] == [("core", "alpha", "waiting")]


def test_an_item_moves_to_a_place(client):
    for _ in range(3):
        client.post("/api/queue/add", {"suite": "core", "config": "alpha"})
    assert client.post("/api/queue/move", {"id": 3, "place": 1})[0] == 200
    assert [x["id"] for x in client.get("/api/queue")[1]["items"]] == [3, 1, 2]
    assert client.post("/api/queue/move", {"id": 3, "place": 0})[0] == 400


def test_a_post_from_another_site_is_refused(client):
    status, _ = client.post("/api/queue/pause", {}, headers={"Origin": "http://evil.example"})
    assert status == 403
    status, _ = client.post("/api/queue/pause", {}, headers={"Origin": f"http://127.0.0.1:{client.port}"})
    assert status == 200


def test_a_domain_error_is_a_4xx_with_a_message(client):
    status, body = client.post("/api/queue/add", {"suite": "no-such-suite", "config": "alpha"})
    assert status == 400 and "no-such-suite" in body["error"]
    status, body = client.post("/api/queue/cancel", {"id": 999})
    assert status == 400 and "999" in body["error"]


def test_a_malformed_post_is_400(client):
    assert client.post("/api/queue/add", b"{not json")[0] == 400
    assert client.post("/api/queue/add", {"suite": "core"})[0] == 400          # config missing
    assert client.post("/api/queue/move", {"id": "x", "place": 1})[0] == 400    # id is not a number
    assert client.post("/api/queue/add", b"[1, 2]")[0] == 400                   # not an object


def test_an_unknown_queue_action_is_404(client):
    assert client.post("/api/queue/explode", {})[0] == 404
    assert client.post("/api/leaderboard", {})[0] == 404


# ---------- the token file ----------

def test_the_token_is_created_once_with_mode_0600(dash):
    f = dash.ROOT / "data" / "dashboard-token"
    assert not f.exists()
    first = dash.make_server(0)
    first.server_close()
    assert stat.S_IMODE(f.stat().st_mode) == 0o600 and len(f.read_text().strip()) >= 32
    token = f.read_text()
    dash.make_server(0).server_close()
    assert f.read_text() == token


def test_a_token_file_left_open_is_closed(dash):
    f = dash.ROOT / "data" / "dashboard-token"
    f.write_text("a-token-someone-else-could-read\n")
    os.chmod(f, 0o644)
    dash.make_server(0).server_close()
    assert stat.S_IMODE(f.stat().st_mode) == 0o600 and f.read_text().strip() == "a-token-someone-else-could-read"


# ---------- local only ----------

def test_only_local_host_names_are_served(client):
    assert client.get("/api/suites", headers={"Host": "evil.example"})[0] == 403
    assert client.get("/api/suites", headers={"Host": f"localhost:{client.port}"})[0] == 200


def test_the_server_listens_on_127_0_0_1_only(dash):
    httpd = dash.make_server(0)
    try:
        assert httpd.server_address[0] == "127.0.0.1"
    finally:
        httpd.server_close()


# ---------- the page and its files ----------

def test_the_page_has_one_runs_tab_and_no_hidden_run_history(client):
    status, html, ctype = client.call("GET", "/")
    assert status == 200 and ctype.startswith("text/html")
    assert 'id="runs"' in html and 'data-k="runs"' in html
    assert "Run history" not in html and 'id="queue"' not in html and "display:none" not in html


def test_what_is_running_is_on_the_runs_tab_only(client):
    html = client.call("GET", "/")[1]
    assert 'id="live"' not in html and 'data-k="live"' not in html and html.count('id="qnow"') == 1
    assert client.get("/static/live.js")[0] == 404
    assert 'live: "runs"' in client.call("GET", "/static/main.js")[1]   # links to the old Live tab open Runs


def test_the_hardware_bar_is_on_every_page(client):
    html = client.call("GET", "/")[1]
    assert html.count('id="hw"') == 1 and html.index('id="hw"') > html.index("</main>")   # in no tab's section


def test_the_hardware_bar_gets_the_readings_and_the_runs_tab_does_not(client, monkeypatch):
    gpu = dict(name="A GPU", util="97", mem_used="18432", mem_total="24576", power="250.5", power_limit="370",
               temp="61", clock="1695", fan="[N/A]")
    monkeypatch.setattr(hw, "gpu_status", lambda timeout: [dict(gpu)])
    monkeypatch.setattr(hw, "temperatures", lambda: {"cpu": 55.0, "ssd": None, "ram": 41.0})
    status, got = client.get("/api/hardware")
    assert status == 200
    g = got["gpus"][0]
    assert (g["util"], g["mem_used_gib"], g["mem_total_gib"], g["temp"], g["fan"]) == (97, 18, 24, 61, None)
    assert got["temps"] == {"cpu": 55.0, "ssd": None, "ram": 41.0}
    assert got["ram"]["total_gib"] >= got["ram"]["used_gib"] > 0 and got["disks"][0]["path"] == "/"
    assert set(client.get("/api/live")[1]) == {"active", "studies", "parallels"}


def test_static_files_are_served_with_their_type(client):
    status, js, ctype = client.call("GET", "/static/main.js")
    assert status == 200 and ctype.startswith("text/javascript") and "import " in js
    assert client.call("GET", "/static/style.css")[2].startswith("text/css")
    assert client.call("GET", "/favicon.svg")[2].startswith("image/svg")


def test_static_paths_cannot_leave_the_static_folder(client):
    assert client.get("/static/../server.py")[0] == 404
    assert client.get("/static/%2e%2e/server.py")[0] == 404
    assert client.get("/static/nothing.js")[0] == 404
    assert client.get("/queue.js")[0] == 404   # folded into the modules


# ---------- review findings ----------

@pytest.mark.parametrize("content", ["", "\n", "  \n\t"])
def test_an_empty_token_file_does_not_turn_the_check_off(dash, content):
    f = dash.ROOT / "data" / "dashboard-token"
    f.write_text(content)
    os.chmod(f, 0o600)
    httpd = dash.make_server(0)
    httpd.server_close()
    token = f.read_text().strip()
    assert len(token) >= 32 and httpd.RequestHandlerClass.token == token


@pytest.mark.parametrize("length", ["-1", "-100", "abc", "1.5"])
def test_a_bad_content_length_is_400(client, length):
    s = socket.create_connection(("127.0.0.1", client.port), timeout=5)
    try:
        s.sendall((f"POST /api/queue/add HTTP/1.1\r\nHost: 127.0.0.1:{client.port}\r\nX-Evalkit: 1\r\n"
                   f"X-Evalkit-Token: {client.token}\r\nContent-Length: {length}\r\n\r\n").encode())
        assert s.recv(64).split(b" ")[1] == b"400"
    finally:
        s.close()


@pytest.mark.parametrize("path", ["/static/a%00.js", "/static/%00", "/favicon.svg%00"])
def test_a_nul_byte_in_a_path_is_404(client, path):
    assert client.get(path)[0] == 404


def test_the_dashboard_and_its_queue_module_share_one_root(tmp_path):
    import subprocess
    """The dashboard, the queue and the estimates take the root from one rule (evalkit/paths.py)."""
    out = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); from dashboard import server;"
                          " from evalkit import estimate, runqueue; print(server.ROOT, runqueue.ROOT, estimate.ROOT,"
                          " server.DB.parent.parent)", str(DASHBOARD.parent)],
                         env={**os.environ, "EVALKIT_ROOT": str(tmp_path)}, capture_output=True, text=True, check=True)
    assert out.stdout.split() == [str(tmp_path)] * 4


# ---------- running or stalled: the GPU lease says (fact_run.live, study_run.live), no process lookup ----------

def a_run(dash, status="running"):
    """A run row of alpha's current version on the core suite, as `evalkit run` leaves it."""
    import sqlite3
    import time
    c = sqlite3.connect(dash.DB)
    cv = c.execute("SELECT cv.id FROM config_version cv JOIN config c ON c.id = cv.config_id"
                   " WHERE c.name = 'alpha' AND cv.is_current = 1").fetchone()[0]
    sv, ph, env = c.execute("SELECT id, params_hash, (SELECT MIN(id) FROM environment) FROM suite_version"
                            " WHERE suite = 'core'").fetchone()
    rid = c.execute("INSERT INTO run (suite, config_version_id, environment_id, params_hash, started_at,"
                    " status, suite_version_id) VALUES ('core', ?, ?, ?, ?, ?, ?)",
                    (cv, env, ph, time.time(), status, sv)).lastrowid
    c.commit()
    c.close()
    return rid


def a_study(dash, status="running"):
    import sqlite3
    c = sqlite3.connect(dash.DB)
    sid = c.execute("INSERT INTO explore_run(study, study_hash, spec, rounds, started_at, status)"
                    " VALUES ('grid', 'h', '{}', 1, 0, ?)", (status,)).lastrowid
    c.commit()
    c.close()
    return sid


def state_of(client, rid):
    status, rows_ = client.get("/api/runs")
    assert status == 200
    return next(r["state"] for r in rows_ if r["run_id"] == rid)


def test_a_running_run_without_a_lease_is_stalled(client, dash):
    assert state_of(client, a_run(dash)) == "stalled"


def test_a_running_run_with_an_expired_lease_is_stalled(client, dash):
    from conftest import hold_lease
    rid = a_run(dash)
    hold_lease(runqueue, "gpu", "run", run_id=rid, expires_in=-1)
    assert state_of(client, rid) == "stalled"


def test_a_running_run_with_a_live_lease_is_running(client, dash):
    from conftest import hold_lease
    rid = a_run(dash)
    hold_lease(runqueue, "gpu", "run", run_id=rid)
    assert state_of(client, rid) == "running"


def test_a_lease_held_for_another_run_does_not_make_this_one_running(client, dash):
    from conftest import hold_lease
    mine, other = a_run(dash), a_run(dash)
    hold_lease(runqueue, "gpu", "run", run_id=other)
    assert (state_of(client, mine), state_of(client, other)) == ("stalled", "running")


def test_a_finished_run_keeps_its_status_whatever_the_lease_says(client, dash):
    from conftest import hold_lease
    rid = a_run(dash, "done")
    hold_lease(runqueue, "gpu", "run", run_id=rid)
    assert state_of(client, rid) == "done"


def test_a_study_run_is_listed_while_its_lease_is_live_and_not_when_it_is_not(dash):
    from conftest import hold_lease
    sid = a_study(dash)
    assert dash.live_studies() == []                                   # no lease: stalled, not listed as running
    hold_lease(runqueue, "gpu", "study", explore_run_id=sid, expires_in=-1)
    assert dash.live_studies() == []                                   # lease expired
    hold_lease(runqueue, "gpu", "study", explore_run_id=sid)
    assert [e["id"] for e in dash.live_studies()] == [sid]


def test_the_dashboard_has_no_process_lookup_for_liveness(dash):
    assert not hasattr(dash.host, "run_alive") and not hasattr(dash.host, "explore_alive")


# ---------- the queue-wide actions: pause, resume, stop now ----------

def paused(client):
    return client.get("/api/queue")[1]["paused"]


def test_pause_and_resume_round_trip(client):
    assert paused(client) is False
    status, body = client.post("/api/queue/pause", {})
    assert status == 200 and body["ok"] and paused(client) is True
    status, body = client.post("/api/queue/resume", {})
    assert status == 200 and body["ok"] and paused(client) is False


def test_stop_now_pauses_the_queue_and_asks_the_running_item_back_in_line(client, dash):
    import subprocess
    from conftest import queue_db, set_item
    item = runqueue.add("core", "alpha")["id"]
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])   # the item's process
    try:
        set_item(runqueue, item, state="running", pid=child.pid, started_at=1.0, starts=1)
        status, body = client.post("/api/queue/stop", {})
        assert status == 200 and body["result"] == item
        q = client.get("/api/queue")[1]
        assert q["paused"] is True
        assert next(x for x in q["items"] if x["id"] == item)["requeue"] is True
    finally:
        child.kill()
        child.wait()


def test_stop_now_with_nothing_running_only_pauses(client):
    status, body = client.post("/api/queue/stop", {})
    assert status == 200 and body["result"] is None and paused(client) is True


@pytest.mark.parametrize("action", ["pause", "resume", "stop"])
def test_a_queue_wide_action_needs_the_token_and_does_nothing_without_it(client, action):
    status, body = client.post(f"/api/queue/{action}", {}, authed=False, headers={"X-Evalkit": "1"})
    assert status == 401 and "token" in body["error"]
    status, _ = client.post(f"/api/queue/{action}", {}, headers={"X-Evalkit-Token": "wrong"})
    assert status == 401
    assert paused(client) is False


def test_a_pause_can_be_put_after_an_item(client):
    a, b = runqueue.add("core", "alpha")["id"], runqueue.add("core", "alpha")["id"]
    status, body = client.post("/api/queue/add_pause", {"after": a, "notes": "tonight"})
    assert status == 200 and body["result"]["kind"] == "pause"
    items = client.get("/api/queue")[1]["items"]
    assert [x["id"] for x in items] == [a, body["result"]["id"], b]
    assert client.post("/api/queue/add_pause", {})[0] == 400
    assert client.post("/api/queue/add_pause", {"after": 99})[0] == 400


def test_a_pause_gets_its_power_off_with_the_sudo_password(client, sudo, capfd):
    a = runqueue.add("core", "alpha")["id"]
    h = runqueue.add_pause()["id"]

    def pause():
        return next(x for x in client.get("/api/queue")[1]["items"] if x["id"] == h)
    status, body = client.post("/api/queue/poweroff", {"id": h, "password": "wrong horse"})
    assert status == 403 and "Sorry" in body["error"] and "wrong horse" not in body["error"]   # 401 is for the token
    assert "poweroff" not in pause()
    assert client.post("/api/queue/poweroff", {"id": h})[0] == 400
    assert client.post("/api/queue/poweroff", {"id": a, "password": "right horse"})[0] == 400   # not a pause
    assert client.post("/api/queue/poweroff", {"id": h, "password": "right horse"}, headers={"X-Evalkit-Token": "no"})[0] == 401
    assert not (sudo / "sudo-args").exists()
    status, body = client.post("/api/queue/poweroff", {"id": h, "password": "right horse"})
    assert status == 200 and pause()["poweroff"] == "authorized"
    assert "right horse" not in json.dumps(body) + "".join(capfd.readouterr())


def test_the_page_runs_only_the_dashboards_own_scripts(client, dash):
    """The page shows text models wrote and takes the sudo password: a script in that text must not run."""
    r = http.client.HTTPConnection("127.0.0.1", client.port, timeout=30)
    r.request("GET", "/", headers={"Host": f"127.0.0.1:{client.port}"})
    resp = r.getresponse()
    page, policy = resp.read().decode(), dict(p.strip().split(" ", 1) for p in
                                              resp.getheader("Content-Security-Policy").split(";"))
    r.close()
    assert policy["default-src"] == "'self'" and "script-src" not in policy   # scripts: only this server's files
    assert policy["frame-ancestors"] == policy["form-action"] == policy["base-uri"] == "'none'"
    import re
    assert all("src=" in tag and not body.strip() for tag, body in re.findall(r"<script([^>]*)>(.*?)</script>", page, re.S))
    assert not re.search(r"<[^>]+\son[a-z]+=", page)   # an inline handler would not run


def test_postpone_and_requeue_are_for_one_item_and_need_its_id(client):
    assert client.post("/api/queue/postpone", {})[0] == 400
    assert client.post("/api/queue/requeue", {})[0] == 400
    assert paused(client) is False


def test_a_queue_wide_action_refuses_an_items_id(client):
    """A page from before the queue's pause and an item's postpone had names of their own sends pause and resume with an
    id. They must not pause the whole queue, or start it."""
    status, body = client.post("/api/queue/pause", {"id": 1})
    assert status == 400 and "id" in body["error"] and paused(client) is False
    runqueue.pause()
    assert client.post("/api/queue/resume", {"id": 1})[0] == 400 and paused(client) is True


@pytest.mark.parametrize("state", ["failed", "interrupted"])
def test_a_queue_problem_can_be_removed_from_the_list(client, state):
    from conftest import set_item
    item = runqueue.add("core", "alpha")["id"]
    set_item(runqueue, item, state=state)
    assert client.post("/api/queue/cancel", {"id": item})[0] == 200
    assert item not in [x["id"] for x in client.get("/api/queue")[1]["items"]]


# ---------- /api/queue says who holds the GPU, from the lease ----------

def test_the_queue_names_no_gpu_holder_when_the_gpu_is_free(client):
    assert client.get("/api/queue")[1]["gpu"] is None


def test_the_queue_names_the_holder_of_a_direct_run(client, dash):
    from conftest import hold_lease
    rid = a_run(dash)
    hold_lease(runqueue, "gpu", "run", pid=os.getpid(), run_id=rid)
    gpu = client.get("/api/queue")[1]["gpu"]
    assert gpu["purpose"] == "run" and gpu["queue_item_id"] is None and gpu["run_id"] == rid
    assert gpu["explore_run_id"] is None and gpu["holder_pid"] == os.getpid() and gpu["acquired_at"] > 0
    assert "evalkit run" in gpu["text"] and f"pid {os.getpid()}" in gpu["text"]


def test_the_queue_names_the_item_the_gpu_is_reserved_for(client):
    from conftest import hold_lease
    item = runqueue.add("core", "alpha")["id"]
    hold_lease(runqueue, "gpu", "queue_item", pid=os.getpid(), queue_item_id=item)
    gpu = client.get("/api/queue")[1]["gpu"]
    assert gpu["purpose"] == "queue_item" and gpu["queue_item_id"] == item and gpu["run_id"] is None
    assert f"queue item {item}" in gpu["text"]


def test_the_queue_names_the_run_of_an_item_that_holds_the_gpu(client, dash):
    from conftest import hold_lease
    item, rid = runqueue.add("core", "alpha")["id"], a_run(dash)
    hold_lease(runqueue, "gpu", "run", pid=os.getpid(), queue_item_id=item, run_id=rid)
    gpu = client.get("/api/queue")[1]["gpu"]
    assert (gpu["purpose"], gpu["queue_item_id"], gpu["run_id"]) == ("run", item, rid)
    assert f"queue item {item}" in gpu["text"] and f"run {rid}" in gpu["text"]


def test_a_lease_that_expired_is_no_holder(client):
    from conftest import hold_lease
    hold_lease(runqueue, "gpu", "run", expires_in=-1)
    assert client.get("/api/queue")[1]["gpu"] is None


def test_an_item_running_between_its_lease_and_the_worker_marking_it_is_not_stalled(client):
    """An item can show state running with no GPU lease for up to one worker poll: the queue shows what the item says."""
    from conftest import set_item
    item = runqueue.add("core", "alpha")["id"]
    set_item(runqueue, item, state="running", pid=os.getpid(), started_at=1.0, starts=1)
    q = client.get("/api/queue")[1]
    run = next(x for x in q["items"] if x["id"] == item)
    assert q["gpu"] is None and run["state"] == "running" and "stalled" not in json.dumps(run)
