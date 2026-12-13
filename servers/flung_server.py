#!/usr/bin/env python3
"""OpenAI-compatible chat endpoint for FLUNG 8B (a flow / block-diffusion LM that runs only via transformers).

Run with the venv in ~/bench/flung:  python flung_server.py --model ~/models/flung-8b --port 5910
Loads the repo's own modeling code from the local folder (trust_remote_code; reviewed at revision 38e2406).
Single request at a time. Returns llama.cpp-style `timings` so evalkit records tokens and tok/s, plus
`flung` (nfe_per_block, settings) in the stored response.
"""
import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import torch
from transformers import AutoModel, AutoTokenizer

ap = argparse.ArgumentParser()
ap.add_argument("--model", required=True)
ap.add_argument("--host", default="127.0.0.1")
ap.add_argument("--port", type=int, default=5910)
ap.add_argument("--steps", type=int, help="denoising steps per 128-token block (model default 64)")
a = ap.parse_args()

tok = AutoTokenizer.from_pretrained(a.model, trust_remote_code=True, local_files_only=True)
model = AutoModel.from_pretrained(a.model, trust_remote_code=True, local_files_only=True,
                                  dtype=torch.bfloat16).to("cuda").eval()
print(f"loaded {a.model}; VRAM {torch.cuda.memory_allocated() / 2**20:.0f} MiB", flush=True)


class H(BaseHTTPRequestHandler):
    def log_message(self, *x):
        pass

    def _send(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        self._send({"status": "ok"} if self.path == "/health" else {"data": [{"id": "flung-8b"}]})

    def do_POST(self):
        try:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            ov = {k: body[k] for k in ("temperature", "top_p", "seed") if body.get(k) is not None}
            if body.get("max_tokens"):
                ov["max_new_tokens"] = int(body["max_tokens"])
            if a.steps:
                ov["steps"] = a.steps
            msgs = [{"role": m["role"], "content": m["content"]} for m in body["messages"]]
            n_prompt = len(tok.apply_chat_template(msgs, tokenize=True, add_generation_prompt=True))
            torch.cuda.synchronize()
            t0 = time.time()
            with torch.inference_mode():
                r = model.generate_chat(msgs, tok, **ov)
            torch.cuda.synchronize()
            dt = time.time() - t0
            n = int(r["n_tokens"])
            finish = "length" if n >= ov.get("max_new_tokens", 2048) else "stop"
            self._send({
                "object": "chat.completion", "model": "flung-8b",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": r["text"]}, "finish_reason": finish}],
                "usage": {"prompt_tokens": n_prompt, "completion_tokens": n},
                "timings": {"prompt_n": n_prompt, "predicted_n": n, "predicted_ms": dt * 1000,
                            "predicted_per_second": n / dt if dt else None},
                "flung": {k: v for k, v in r.items() if k not in ("text", "reply_ids")},
            })
        except Exception as e:
            self._send({"error": {"message": f"{type(e).__name__}: {e}"}}, 500)


HTTPServer((a.host, a.port), H).serve_forever()
