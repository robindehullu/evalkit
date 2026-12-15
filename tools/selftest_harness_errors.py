"""Test that an agent task whose server goes away is stored as an error (and retried), not scored as an answer.

Runs real agent tasks of hard-coding-32k against a stub server on a free port; no GPU, no database:

  .venv/bin/python tools/selftest_harness_errors.py"""
import json
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from evalkit import harness, runner  # noqa: E402

TURN = {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [
            {"id": "1", "type": "function", "function": {"name": "list_files", "arguments": "{}"}}]},
            "finish_reason": "tool_calls"}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 9},
        "timings": {"prompt_n": 50, "predicted_n": 9, "prompt_ms": 10, "predicted_ms": 90}}
fails = []


def record(turns, then):
    """The harness record when the server answers `turns` requests and then fails with `then` (HTTP code or drop)."""
    n = [0]

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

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
    rec = harness.run(ROOT, srv, {"name": "stub", "endpoint": srv.ep},
                      {"harness": {"module": "h2h2", "task": task}}, {"seed": 1}, 1)[1]
    if then != "down":
        httpd.shutdown()
    return rec


for what, turns, then, status, trouble in (
        ("server down from the start", 0, "down", "error", True),
        ("connection dropped mid-task", 2, "drop", "error", True),
        ("HTTP 500 mid-task", 2, 500, "error", True),
        ("HTTP 400 on the first request", 0, 400, "error", False),
        ("HTTP 400 after the model worked (context full)", 2, 400, "ok", False)):
    rec = record(turns, then)
    row = runner.harness_row(rec)
    hit = any(t in (row["error"] or "") for t in runner.SERVER_TROUBLE)
    ok = row["status"] == status and hit == trouble and bool(rec["results"])
    print(("ok   " if ok else "FAIL ") + f"{what}: {row['status']}, {row['gen_tokens']} tok, {rec['stop'][:70]!r}", flush=True)
    if not ok:
        fails.append(what)
sys.exit(f"{len(fails)} failed" if fails else 0)
