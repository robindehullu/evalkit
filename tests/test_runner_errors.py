"""Failed answers are classified where they happen (runner.AnswerError and its kinds, stored in sample.error_kind),
not by reading error text afterwards. A stub server answers each request with what the test asks for."""
import json
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import free_port, serve
from evalkit import db, harness, runner

ROOT = Path(__file__).resolve().parents[1]
TURN = {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [
            {"id": "1", "type": "function", "function": {"name": "list_files", "arguments": "{}"}}]},
            "finish_reason": "tool_calls"}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 9},
        "timings": {"prompt_n": 50, "predicted_n": 9, "prompt_ms": 10, "predicted_ms": 90}}

# llama-server's reply when it made the whole answer and could not read it: a tool call with an undeclared parameter
# (Muse Glimmer 1.5, 8 agent answers of 2026-12-19).
UNREADABLE = {"error": {"code": 500, "type": "server_error", "message":
                        "The model produced output that does not match the expected peg-native format"}}


def stub(replies):
    """A server on a free port; replies(n) gives the n-th reply (from 1): an (HTTP code, body) pair, "drop" (close
    the connection without answering) or ("sleep", seconds)."""
    n = [0]

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            n[0] += 1
            r = replies(n[0])
            if r == "drop":
                self.close_connection = True
                return
            if r[0] == "sleep":
                time.sleep(r[1])
                r = (200, TURN)
            code, body = r
            b = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    return serve(ThreadingHTTPServer(("127.0.0.1", 0), H))


@pytest.mark.parametrize("reply, kind", [
    ((500, {"error": {"message": "model failed to load"}}), "server_down"),
    ((500, UNREADABLE), "server_error"),
    ((500, {"error": {"code": 500, "type": "server_error", "message": "any other words"}}), "server_error"),
    ((500, b"Internal Server Error"), "server_down"),
    ((500, b"[1]"), "server_down"),
    ((503, {"error": {"code": 503, "type": "unavailable_error", "message": "Loading model"}}), "server_down"),
    ((503, b"Service Unavailable"), "server_down"),
    ("drop", "server_down"),
    ((400, {"error": {"type": "exceed_context_size_error", "message": "too long"}}), "token_limit"),
    ((400, {"error": {"type": "invalid_request_error", "message": "bad"}}), "request"),
    # vLLM: the parameter that is too long, in error.param
    ((400, {"error": {"type": "BadRequestError", "param": "input_tokens", "code": 400, "message": "x"}}), "token_limit"),
    ((400, {"error": {"type": "BadRequestError", "param": "input_text", "code": 400, "message": "x"}}), "token_limit"),
    ((400, {"error": {"type": "BadRequestError", "param": "temperature", "message": "input_tokens"}}), "request"),
    ((400, {"error": {"type": "BadRequestError", "param": None, "message": "maximum context length"}}), "request"),
    ((422, {"error": {"type": "BadRequestError", "param": "input_tokens", "message": "x"}}), "request"),
    ((500, {"error": {"type": "InternalServerError", "param": None, "code": 500, "message": "x"}}), "server_error"),
    ((503, {"error": {"type": "InternalServerError", "code": 503, "message": "x"}}), "server_down"),
    ((200, b"<html>not json</html>"), "request"),
    (("sleep", 1.0), "timeout"),
])
def test_post_classifies_the_failure(reply, kind):
    httpd = stub(lambda n: reply)
    try:
        with pytest.raises(runner.AnswerError) as e:
            runner._post(f"http://127.0.0.1:{httpd.server_port}/v1/chat/completions", {"messages": []}, timeout=0.3)
    finally:
        httpd.shutdown()
    assert e.value.kind == kind


def test_post_to_a_server_that_is_down():
    with pytest.raises(runner.ServerUnavailable):
        runner._post(f"http://127.0.0.1:{free_port()}/v1/chat/completions", {"messages": []}, timeout=2)


def test_the_server_error_message_keeps_the_servers_explanation():
    httpd = stub(lambda n: (500, {"error": {"message": "out of VRAM"}}))
    try:
        with pytest.raises(runner.ServerUnavailable, match="out of VRAM"):
            runner._post(f"http://127.0.0.1:{httpd.server_port}/x", {}, timeout=2)
    finally:
        httpd.shutdown()


def agent_record(turns, then):
    """(record, failure) of a real agent task of agent-small-repos when the server answers `turns` requests and then
    fails with `then`: an HTTP code, an (HTTP code, body) pair, "drop", or "down" (no server at all)."""
    if then == "down":
        base = f"http://127.0.0.1:{free_port()}"
        httpd = None
    else:
        httpd = stub(lambda n: (200, TURN) if n <= turns else
                     then if then == "drop" or isinstance(then, tuple) else (then, {"error": {"message": "stub"}}))
        base = f"http://127.0.0.1:{httpd.server_port}"
    srv = types.SimpleNamespace(base=base, url=base + "/v1/chat/completions")
    mod = harness._module(ROOT, "h2h2")
    task = next(t["id"] for t in mod.all_tasks() if t.get("cat") == "agent")
    try:
        _, rec, failure = harness.run(ROOT, srv, {"name": "stub", "engine": "external", "url": srv.url, "served_model": "stub"},
                                      {"harness": {"module": "h2h2", "task": task}}, {"seed": 1}, 1)
    finally:
        if httpd:
            httpd.shutdown()
    return rec, failure


@pytest.mark.parametrize("what, turns, then, status, kind", [
    ("server down from the start", 0, "down", "error", "server_down"),
    ("connection dropped mid-task", 2, "drop", "error", "server_down"),
    ("HTTP 500 mid-task", 2, 500, "error", "server_down"),
    ("the server could not read the model's first reply", 0, (500, UNREADABLE), "error", "server_error"),
    ("the server could not read a later reply", 2, (500, UNREADABLE), "error", "server_error"),
    ("HTTP 400 on the first request", 0, 400, "error", "request"),
    ("prompt too long on the first request", 0, (400, {"error": {"type": "exceed_context_size_error"}}), "error",
     "token_limit"),
    ("HTTP 400 after the model worked (context full)", 2, 400, "ok", None),
])
def test_an_agent_task_whose_server_fails_is_an_error(what, turns, then, status, kind):
    # an agent task always has results (the harness grades the files as they are): a lost server must still be an
    # error, to be run again, and not an answer
    rec, failure = agent_record(turns, then)
    assert rec["results"]
    row = runner.harness_row(rec, failure)
    assert (row["status"], row["error_kind"]) == (status, kind), what
    assert (row["error_detail"] is None) == (status == "ok")


def test_the_harness_still_reads_the_servers_explanation():
    """Classifying an HTTP error reads its body; the harness reads it afterwards, for its record's `stop`."""
    rec, _ = agent_record(0, (500, UNREADABLE))
    assert rec["stop"].startswith("http 500: ") and "peg-native" in rec["stop"]


@pytest.mark.parametrize("stop, results, status, kind", [
    ("finish", [1], "ok", None),
    ("token limit", [1], "ok", None),
    ("http 500: upstream gone", [1], "error", "server_down"),
    ("http 400: too long", [], "error", "request"),
    ("http 400: too long", [1], "ok", None),
    ("error: <urlopen error [Errno 111] Connection refused>", [1], "error", "server_down"),
    ("error: The read operation timed out", [1], "error", "timeout"),
    ("error: list index out of range", [1], "error", "harness"),
])
def test_a_record_without_a_watched_request(stop, results, status, kind):
    """The November records (tools/history/port_hard_coding.py) carry only the harness's own words for how a task ended."""
    row = runner.harness_row({"stop": stop, "results": results, "tokens": 100})
    assert (row["status"], row["error_kind"]) == (status, kind)


def test_harness_texts_get_the_kind_the_migration_gives_them():
    """One rule for an error known only as text (db.legacy_error_kind): the five live harness errors of
    2026-12-15 are server_down in the migrated rows and in harness_row alike."""
    text = "error: <urlopen error [Errno 111] Connection refused>"
    assert db.legacy_error_kind(text) == "server_down"
    assert runner.harness_row({"stop": text, "results": [1], "tokens": 5})["error_kind"] == "server_down"


@pytest.mark.parametrize("failure", [runner.AnswerTimeout("timed out"), runner.ServerUnavailable("HTTP 500")])
def test_a_harness_task_that_timed_out_after_working_is_an_error(failure):
    """Its files are what the model left when the request failed, not its answer: it is run again."""
    rec = {"stop": f"error: {failure}", "results": [1, 0], "tokens": 5000}
    row = runner.harness_row(rec, failure)
    assert (row["status"], row["error_kind"]) == ("error", failure.kind)


def test_answer_error_leaves_bugs_alone():
    assert runner.answer_error(KeyError("choices")) is None
    assert runner.answer_error(ConnectionResetError()).kind == "server_down"
    assert runner.answer_error(TimeoutError()).kind == "timeout"


def test_error_kinds_match_the_schema():
    from evalkit import db
    kinds = {c.kind for c in (runner.ServerUnavailable, runner.ServerError, runner.AnswerTimeout, runner.ContextFull,
                              runner.RequestRefused, runner.HarnessError)}
    assert kinds == set(db.ERROR_KINDS)
