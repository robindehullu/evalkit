"""The dashboard's HTTP layer: real status codes (no {"error": ...} with 200), a token for every POST, local-only
access, static files. Runs the server in a thread against a temporary evalkit root (the fixture history of
test_ledger_fixture.py), a temporary queue and no live database."""
import http.client
import importlib
import json
import os
import socket
import stat
import sys
import threading
from pathlib import Path

import pytest

from evalkit import catalog, db, estimate, runqueue

sys.path.insert(0, str(Path(__file__).parent))
import test_ledger_fixture as F  # noqa: E402

DASHBOARD = Path(__file__).resolve().parents[1] / "dashboard"


@pytest.fixture
def dash(tmp_path, monkeypatch):
    """The dashboard's server module pointed at a temporary root: its database (migrated and synced), its queue."""
    root, path = F.build(tmp_path)
    con = db.connect(path)
    catalog.sync_all(con, root)
    con.close()
    monkeypatch.syspath_prepend(str(DASHBOARD))
    server = importlib.import_module("server")
    monkeypatch.setattr(server, "ROOT", root)
    monkeypatch.setattr(server, "DB", path)
    monkeypatch.setattr(server, "METRICS", root / "data" / "dashboard-metrics.jsonl")
    monkeypatch.setattr(runqueue, "ROOT", root)
    monkeypatch.setattr(runqueue, "QFILE", root / "data" / "run-queue.json")
    monkeypatch.setattr(runqueue, "LOCK", root / "data" / "run-queue.lock")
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
    httpd = dash.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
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
    status, body = client.post("/api/queue/pause", {}, headers={"X-Evalkit": ""})
    assert status == 403


def test_a_post_needs_the_token(client):
    status, body = client.post("/api/queue/pause", {}, authed=False, headers={"X-Evalkit": "1"})
    assert status == 401 and "token" in body["error"]
    status, body = client.post("/api/queue/pause", {}, headers={"X-Evalkit-Token": "wrong"})
    assert status == 401


def test_a_post_with_the_token_works(client):
    status, body = client.post("/api/queue/add", {"suite": "core", "config": "alpha", "notes": "from a test"})
    assert status == 200 and body["ok"]
    status, q = client.get("/api/queue")
    assert status == 200 and [(x["suite"], x["config"], x["state"]) for x in q["items"]] == [("core", "alpha", "waiting")]


def test_a_post_from_another_site_is_refused(client):
    status, _ = client.post("/api/queue/pause", {}, headers={"Origin": "http://evil.example"})
    assert status == 403
    status, _ = client.post("/api/queue/pause", {}, headers={"Origin": f"http://127.0.0.1:{client.port}"})
    assert status == 200


def test_a_domain_error_is_a_4xx_with_a_message(client):
    status, body = client.post("/api/queue/add", {"suite": "no-such-suite", "config": "alpha"})
    assert status == 400 and "no-such-suite" in body["error"]
    status, body = client.post("/api/queue/remove", {"id": 999})
    assert status == 400 and "999" in body["error"]


def test_a_malformed_post_is_400(client):
    assert client.post("/api/queue/add", b"{not json")[0] == 400
    assert client.post("/api/queue/add", {"suite": "core"})[0] == 400          # config missing
    assert client.post("/api/queue/move", {"id": "x", "step": 1})[0] == 400     # id is not a number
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


def test_a_queue_of_another_root_is_refused_not_shown(client, dash, monkeypatch, tmp_path):
    """EVALKIT_ROOT moves the dashboard's database; the queue module has its own root. Writing a run to a queue of
    another root than the one on the page would be silent: say so instead."""
    monkeypatch.setattr(runqueue, "ROOT", tmp_path)
    status, body = client.get("/api/queue")
    assert status == 500 and "root" in body["error"]
    status, body = client.post("/api/queue/add", {"suite": "core", "config": "alpha"})
    assert status == 500 and "root" in body["error"]
    assert not (tmp_path / "data" / "run-queue.json").exists()


def test_the_dashboard_and_its_queue_module_share_one_root(tmp_path):
    import subprocess
    out = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import server, queue_api,"
                          " paths; print(paths.ROOT, server.ROOT, queue_api.ROOT)", str(DASHBOARD)],
                         env={**os.environ, "EVALKIT_ROOT": str(tmp_path)}, capture_output=True, text=True, check=True)
    assert out.stdout.split() == [str(tmp_path)] * 3
