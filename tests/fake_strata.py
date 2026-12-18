#!/usr/bin/env python3
"""Stub of Strata's server (`terminal/serve/server.py --engine strata --config <json> ...`) for the adapter's tests.

It does what evalkit relies on in the real one (measured on 2026-12-18, explore/LEARNINGS.md):
  - it reads its run config (--config) when it starts, so the file must be there before the start;
  - it starts its engine as a child in a process group of its own (Strata's `strata-host`), in the server's session;
  - its port opens only once the model is loaded (STUB_LOAD_S seconds, default 0.3), and /health then says
    {"status": "ok", "loaded": true, "max_context": <the engine's --max-context>, ...};
  - --ready-file gets a JSON record once it listens; a relative path is an error (exit 2), as in the real one.
/health also gives the engine's pid (`engine_pid`) and the run config it read (`config`), which the real one does not.
STUB_IGNORE_TERM=1: the server ignores SIGTERM, so only SIGKILL stops it."""
import argparse
import json
import os
import signal
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

ap = argparse.ArgumentParser()
ap.add_argument("--engine", required=True)
ap.add_argument("--config", required=True)
ap.add_argument("--ready-file")
ap.add_argument("--host", default="127.0.0.1")
ap.add_argument("--port", type=int, required=True)
ap.add_argument("--parallel", type=int)
ap.add_argument("--offline", action="store_true")
ap.add_argument("--no-fit-max-tokens", action="store_true")
a = ap.parse_args()
if a.ready_file and not os.path.isabs(a.ready_file):
    ap.error("--ready-file must be an absolute path")

with open(a.config) as f:   # relative: the server runs in the directory that holds it
    cfg = json.load(f)
if os.environ.get("STUB_IGNORE_TERM") == "1":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
engine = subprocess.Popen([sys.executable, "-c", "import os, time; os.setpgid(0, 0); time.sleep(600)"])
time.sleep(float(os.environ.get("STUB_LOAD_S", "0.3")))
args = cfg["args"]
ctx = int(args[args.index("--max-context") + 1]) if "--max-context" in args else 4096
health = {"status": "ok", "loaded": True, "max_context": ctx, "service": "strata", "engine_pid": engine.pid,
          "config": cfg}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        b = json.dumps(health).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


httpd = HTTPServer((a.host, a.port), H)
if a.ready_file:
    with open(a.ready_file, "w") as f:
        json.dump({"model_state": "ready", "pid": os.getpid(), "port": a.port}, f)
httpd.serve_forever()
