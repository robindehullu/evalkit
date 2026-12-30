"""A stub vLLM for testing its adapter without a GPU: in a test (`make_server(0)`, then conftest.serve), or as the
program evalkit starts (`fake_vllm.py serve <checkpoint> ... --host H --port P`), which prints its variables as JSON.

`server.chat` names the saved reply (tests/vllm_replies/) it gives to every chat request, except one whose max_tokens is
more than `context`, which it refuses as vLLM does. `health` is the status of /health, `drop` a position it leaves out
of a score; `seen` lists the requests it got."""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import fake_model

REPLIES = Path(__file__).with_name("vllm_replies")


def saved(name) -> dict:
    return json.loads((REPLIES / f"{name}.json").read_text())


def streamed(body) -> list[str]:
    """A saved whole reply as the events vLLM would stream it in (docs/vllm.md, Stream)."""
    choice, top = body["choices"][0], {k: v for k, v in body.items() if k not in ("choices", "usage", "metrics")}
    message = choice["message"]
    deltas = [{"role": "assistant", "content": ""}]
    deltas += [{k: message[k][i:i + 40]} for k in ("reasoning", "content") if message.get(k)
               for i in range(0, len(message[k]), 40)]
    deltas += [{"content": None, "tool_calls": [{**c, "index": i}]} for i, c in enumerate(message.get("tool_calls") or [])]
    out = [{**top, "choices": [{"index": 0, "delta": d, "finish_reason": None}]} for d in deltas]
    out.append({**top, "choices": [{"index": 0, "delta": {}, "finish_reason": choice["finish_reason"]}]})
    out.append({**top, "choices": [], "usage": body["usage"], "metrics": body.get("metrics")})
    return ["data: " + json.dumps(c) for c in out] + ["data: [DONE]"]


class Handler(BaseHTTPRequestHandler):
    """Answers like vLLM: a saved chat reply (`chat`), the saved model list, and tokens and scores of fake_model."""
    def log_message(self, *a):
        pass

    def send(self, status, body, kind="application/json"):
        out = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):
        models = saved("models")["body"]
        models["data"][0]["max_model_len"] = self.server.context
        self.send(*({"/health": (self.server.health, b""), "/v1/models": (200, models)}[self.path]))

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.path, body))
        if self.path == "/v1/chat/completions":
            too_many = (body.get("max_tokens") or 0) > self.server.context
            reply = saved("error_max_tokens_over_context" if too_many else self.server.chat)
            if too_many:
                return self.send(reply["status"], reply["body"])
            if body.get("stream"):
                events = reply["first"] + reply["middle"] + reply["last"] if "first" in reply else streamed(reply["body"])
                return self.send(200, "".join(e + "\n\n" for e in events).encode(), "text/event-stream")
            return self.send(reply["status"], reply["body"])
        if self.path == "/tokenize":
            ids = fake_model.tokenize(body.get("prompt") or json.dumps(body["messages"]))
            return self.send(200, {"count": len(ids), "tokens": ids, "max_model_len": self.server.context, "token_strs": None})
        assert self.path == "/inference/v1/generate"
        ids, s = body["token_ids"], body["sampling_params"]
        if s["prompt_logprob_start"] >= len(ids) - 1:
            reply = saved("score_error_start")
            return self.send(reply["status"], reply["body"])
        rows = [None] * (s["prompt_logprob_start"] + 1)
        for k in range(len(rows), len(ids)):
            lps = fake_model.logsoftmax(ids[:k])
            order = fake_model.ranked(lps)
            rows.append({str(v): {"logprob": lps[v], "rank": order.index(v) + 1, "decoded_token": "x"}
                         for v in {ids[k], *order[:s["prompt_logprobs"]]}})
        if self.server.drop is not None:
            rows[self.server.drop] = None
        self.send(200, {"prompt_logprobs": rows})


def make_server(port, host="127.0.0.1", context=28672):
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.seen, httpd.chat, httpd.health, httpd.drop, httpd.context = [], "chat_think", 200, None, context
    httpd.base = f"http://{host}:{httpd.server_port}"
    return httpd


if __name__ == "__main__":
    args = sys.argv[1:]
    assert args[0] == "serve" and Path(args[1]).is_dir()
    value = lambda flag: args[args.index(flag) + 1]
    httpd = make_server(int(value("--port")), value("--host"),
                        int(os.environ.get("STUB_CONTEXT") or value("--max-model-len")))
    print(json.dumps({"env": {k: v for k, v in sorted(os.environ.items()) if k.startswith(("VLLM_", "HF_", "CUDA_HOME"))}}),
          flush=True)
    httpd.serve_forever()
