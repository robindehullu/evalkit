"""An agent task whose server goes away is stored as an error (and retried), not scored as an answer.

Runs a real agent task of hard-coding-32k (harnesses/h2h) against a stub server on a free port: no GPU, no database."""
import json
import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from evalkit import harness, runner

ROOT = Path(__file__).resolve().parent.parent

TURN = {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [
            {"id": "1", "type": "function", "function": {"name": "list_files", "arguments": "{}"}}]},
            "finish_reason": "tool_calls"}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 9},
        "timings": {"prompt_n": 50, "predicted_n": 9, "prompt_ms": 10, "predicted_ms": 90}}


def record(turns, then):
    """The harness record when the server answers `turns` requests and then fails with `then` (an HTTP code, "drop"
    for a closed connection, or "down" for a server that never answers)."""
    n = [0]

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            n[0] += 1
            if n[0] > turns and then == "drop":
                self.close_connection = True
                return
            code = 200 if n[0] <= turns else then
            b = json.dumps(TURN if code == 200 else {"error": {"message": "stub"}}).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    httpd = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    if then == "down":
        httpd.shutdown()
        httpd.server_close()
    srv = types.SimpleNamespace(ep={"type": "openai", "model": "stub"}, base=base, url=base + "/v1/chat/completions")
    mod = harness._module(ROOT, "h2h2")
    task = next(t["id"] for t in mod.all_tasks() if t.get("cat") == "agent")
    try:
        return harness.run(ROOT, srv, {"name": "stub", "endpoint": srv.ep},
                           {"harness": {"module": "h2h2", "task": task}}, {"seed": 1}, 1)[1]
    finally:
        if then != "down":
            httpd.shutdown()
            httpd.server_close()


# what happened, turns answered, how it ended, the answer's status, whether the run should count it as server trouble
CASES = [
    pytest.param(0, "down", "error", True, id="server down from the start"),
    pytest.param(2, "drop", "error", True, id="connection dropped mid-task"),
    pytest.param(2, 500, "error", True, id="HTTP 500 mid-task"),
    pytest.param(0, 400, "error", False, id="HTTP 400 on the first request"),
    pytest.param(2, 400, "ok", False, id="HTTP 400 after the model worked (context full)"),
]


@pytest.mark.parametrize("turns, then, status, trouble", CASES)
def test_how_a_lost_server_is_stored(turns, then, status, trouble):
    rec = record(turns, then)
    assert rec["results"], "an agent task always has results: the harness grades the files as they are"
    assert runner.harness_row(rec)["status"] == status


@pytest.mark.parametrize("turns, then, status, trouble", CASES)
def test_which_lost_servers_stop_a_run(turns, then, status, trouble):
    names = getattr(runner, "SERVER_TROUBLE", None)
    if names is None:
        pytest.skip("runner.SERVER_TROUBLE is gone: the run stops on a typed error instead; test that where it lives")
    row = runner.harness_row(record(turns, then))
    assert any(t in (row["error"] or "") for t in names) == trouble
