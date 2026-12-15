#!/usr/bin/env python3
"""Stub OpenAI-compatible server for testing evalkit without a GPU: python3 tests/fake_server.py [port | --port N]"""
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer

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

def answer(prompt):
    if "parse_duration" in prompt:
        return CODE
    if "divisible by 3 or by 5" in prompt:
        return "Inclusion-exclusion gives 4096.\nANSWER: 4096"   # deliberately wrong: tests a failing grade
    if "mod 7 = 3" in prompt:
        return "ANSWER: 213"
    return "A refrigerator moves heat using a refrigerant that evaporates inside and condenses outside."

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, obj):
        b = json.dumps(obj).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        self._send({"status": "ok"})
    def do_POST(self):
        time.sleep(float(os.environ.get("FAKE_SERVER_DELAY", 0)))   # lets a test pause a run mid-way
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        text = answer(body["messages"][-1]["content"])
        n = len(text.split())
        self._send({"choices": [{"message": {"role": "assistant", "content": text, "reasoning_content": "thinking..."},
                                 "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": n},
                    "timings": {"prompt_n": 50, "predicted_n": n, "prompt_per_second": 1000.0,
                                "predicted_per_second": 100.0, "draft_n": 10, "draft_n_accepted": 7}})

# port: first argument, or --port N (how evalkit starts a `command` endpoint)
a = sys.argv[1:]
port = int(a[a.index("--port") + 1]) if "--port" in a else int(a[0]) if a else 5999
HTTPServer(("127.0.0.1", port), H).serve_forever()
