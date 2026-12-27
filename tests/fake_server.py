#!/usr/bin/env python3
"""Stub OpenAI-compatible server for testing evalkit without a GPU.

  python3 tests/fake_server.py [port | --port N]      (how evalkit starts a `command` endpoint)

A request carries no task id, so the server finds the task by the prompt the task renders (evalkit's own
`tasks.discover` of EVALKIT_ROOT, the checkout by default), and answers by task id from REPLIES. Rewording a task
changes nothing here; a task REPLIES does not list gets the default reply.

Tests can also start one in-process: `server = make_server(0)` (port 0 picks a free port; `server.server_port`), then
`conftest.serve(server)`. FAKE_SERVER_DELAY (seconds, read per request)
slows every answer, so a test can pause a run in the middle. A request with `stream: true` is answered in chunks as the
real servers send them (the role, reasoning, text, the usage in a chunk of its own, [DONE]): its first text comes after
half the delay, its end after all of it. `make_server(threaded=False)` takes one request at a time.

For scoring a text (evalkit/scoring.py) it answers llama.cpp's /tokenize and /completion with `n_probs` from
fake_model, listing at most LISTED tokens, as llama.cpp lists at most n_probs."""
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CHECKOUT))   # the evalkit this file belongs to, not another install of it
sys.path.insert(0, str(CHECKOUT / "tests"))
import fake_model  # noqa: E402

LISTED = 20   # tokens a /completion reply lists at most
PARTIAL = frozenset()   # tokens whose text ends inside a UTF-8 character; a test sets it

CODE = '''Here is a solution.

```python
import re

def parse_duration(s):
    m = re.fullmatch(r"P(?:(\\d+)D)?(?:T(?:(\\d+)H)?(?:(\\d+)M)?(?:(\\d+)S)?)?", s or "")
    if not m or s in ("P", "PT") or s.endswith("T"):
        raise ValueError(s)
    d, h, mi, se = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + se
```'''

# task id -> reply. The wrong answer is deliberate: it tests a failing grade.
REPLIES = {
    "coding.iso8601_duration_parser": CODE,
    "math.divisible_3_or_5_not_7": "Inclusion-exclusion gives 4096.\nANSWER: 4096",
}
DEFAULT_REPLY = "A refrigerator moves heat using a refrigerant that evaporates inside and condenses outside."


def prompt_index(root: Path) -> dict[str, str]:
    """{the prompt a task sends: task id} for every task under root."""
    from evalkit import tasks
    return {t["prompt"].strip(): t["task_id"] for t in tasks.discover(root)}


def prompt_of(body: dict) -> str:
    """The user message of a chat request (the text part when it has an image too)."""
    content = body["messages"][-1]["content"]
    if isinstance(content, list):
        content = " ".join(p.get("text", "") for p in content if p.get("type") == "text")
    return content.strip()


def reply_for(task_id: str | None) -> str:
    return REPLIES.get(task_id, DEFAULT_REPLY)


def handler(index: dict[str, str], delay: float | None = None):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, obj):
            b = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            self._send({"status": "ok"})

        def _stream(self, text, wait):
            """The reply as server-sent events. Without a length the connection's end is the reply's."""
            def send(data):
                self.wfile.write(b"data: " + data + b"\n\n")

            def chunk(delta, finish=None):
                send(json.dumps({"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}).encode())
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunk({"role": "assistant", "content": ""})   # no text yet: not the first token
            time.sleep(wait / 2)
            chunk({"reasoning_content": "thinking..."})
            time.sleep(wait / 2)
            chunk({"content": text})
            chunk({}, "stop")
            send(json.dumps({"choices": [], "usage": {"prompt_tokens": 50, "completion_tokens": len(text.split()),
                                                      "prompt_tokens_details": {"cached_tokens": 0}}}).encode())
            send(b"[DONE]")

        def do_POST(self):
            wait = float(os.environ.get("FAKE_SERVER_DELAY", 0)) if delay is None else delay   # lets a test pause a run
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if body.get("stream"):
                return self._stream(reply_for(index.get(prompt_of(body))), wait)
            time.sleep(wait)
            if self.path == "/tokenize":
                return self._send({"tokens": fake_model.tokenize(body["content"])})
            if self.path == "/completion":
                return self._send(completion(body))
            text = reply_for(index.get(prompt_of(body)))
            n = len(text.split())
            self._send({"choices": [{"message": {"role": "assistant", "content": text,
                                                 "reasoning_content": "thinking..."}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 50, "completion_tokens": n},
                        "timings": {"prompt_n": 50, "predicted_n": n, "prompt_per_second": 1000.0,
                                    "predicted_per_second": 100.0, "draft_n": 10, "draft_n_accepted": 7}})
    return H


def completion(body: dict) -> dict:
    """llama.cpp's /completion reply to a prompt of token ids with n_probs: the most likely next tokens. logit_bias
    ([[text, bias]]) moves which token is chosen, not the listed log-probabilities. When the chosen token's text ends inside
    a character, llama.cpp holds it back for the rest, and the reply has no completion_probabilities."""
    lps = fake_model.logsoftmax(body["prompt"])
    bias = {t: b for text, b in body.get("logit_bias", []) for t in fake_model.tokenize(text)}
    if fake_model.ranked([lp + bias.get(v, 0) for v, lp in enumerate(lps)])[0] in PARTIAL:
        return {"content": " \ufffd", "tokens": []}
    top = [{"id": v, "token": "", "bytes": [], "logprob": lps[v]}
           for v in fake_model.ranked(lps)[:min(body.get("n_probs", 0), LISTED)]]
    return {"content": "", "tokens": [], "completion_probabilities": [{**top[0], "top_logprobs": top}]}


def make_server(port: int = 0, root: Path | None = None, delay: float | None = None, threaded=True) -> HTTPServer:
    """A server bound to 127.0.0.1:port, not yet serving. root: where the tasks are (default EVALKIT_ROOT or the
    checkout)."""
    root = Path(root or os.environ.get("EVALKIT_ROOT", CHECKOUT))
    cls = ThreadingHTTPServer if threaded else HTTPServer
    srv = cls(("127.0.0.1", port), handler(prompt_index(root), delay))
    srv.handle_error = lambda *a: None   # a paused run drops the answer in flight: a broken pipe here is expected
    return srv


def main(argv):
    port = int(argv[argv.index("--port") + 1]) if "--port" in argv else int(argv[0]) if argv else 5999
    make_server(port).serve_forever()


if __name__ == "__main__":
    main(sys.argv[1:])
