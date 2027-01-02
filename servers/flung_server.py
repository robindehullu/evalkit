#!/usr/bin/env python3
"""OpenAI-compatible chat endpoint for FLUNG 8B (a flow / block-diffusion LM that runs only via transformers).

Run with the venv in ~/bench/flung:  python flung_server.py --model ~/models/flung-8b --port 5910
Loads the repo's own modeling code from the local folder (trust_remote_code; reviewed at revision 38e2406).
Single request at a time. Returns llama.cpp-style `timings` so evalkit records tokens and tok/s, plus
`flung` (nfe_per_block, settings) in the stored response.

The prompt is written here and not by the model's generate_chat, which takes no tools and no tool results. For a conversation
without them it is the same prompt. Tool calls are read from the reply as the chat template asks for them: JSON in <tool_call>
tags. /apply-template and /tokenize are llama.cpp's, without the tools, for a harness that counts tokens.

torch and the model are loaded in main(), so that tests/test_flung_server.py can import the rest."""
import argparse
import json
import re
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

CONTEXT = 16384                          # prompt and reply together: MAX_CONTEXT of the model's generation_flung.py
REPLY_TOKENS = 2048                      # the model's own max_new_tokens, for a request without max_tokens
EMPTY_THINK = "<think>\n\n</think>\n\n"   # left out of the prompt, as the model's render() does
CALL = re.compile(r"<tool_call>(.*?)(?:</tool_call>|\Z)", re.S)   # the end tag may be missing at the end of the reply


def prompt_text(tok, messages: list, tools: list | None = None) -> str:
    keep = ("role", "content", "tool_calls")
    msgs = [{**{k: m[k] for k in keep if m.get(k)}, "content": m.get("content") or ""} for m in messages]
    return tok.apply_chat_template(msgs, tools=tools or None, tokenize=False, add_generation_prompt=True).replace(EMPTY_THINK, "")


def token_ids(tok, text: str) -> list[int]:
    return tok(text, add_special_tokens=False)["input_ids"]


def tool_calls(text: str) -> tuple[str, list[dict]]:
    """(the text before the first call, the calls in OpenAI's form). A reply with a call that is not JSON with a name has no
    calls: it stays text, as vLLM's parser for this format leaves it."""
    calls = []
    for n, found in enumerate(CALL.findall(text)):
        try:
            call = json.loads(found)
        except ValueError:
            return text, []
        if not isinstance(call, dict) or not isinstance(call.get("name"), str):
            return text, []
        args = call.get("arguments", {})
        calls.append({"id": f"call_{n}", "type": "function", "function": {
            "name": call["name"], "arguments": args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)}})
    return (text[:text.index("<tool_call>")].strip() if calls else text), calls


def chat(tok, generate, body: dict, steps: int | None = None) -> tuple[int, dict]:
    """(HTTP status, reply) to a chat request. generate(ids, **settings): the model's own, with `text` and `seconds` added."""
    settings = {k: body[k] for k in ("temperature", "top_p", "seed") if body.get(k) is not None}
    settings["max_new_tokens"] = int(body.get("max_tokens") or REPLY_TOKENS)
    if steps:
        settings["steps"] = steps
    tools = body.get("tools")
    ids = token_ids(tok, prompt_text(tok, body["messages"], tools))
    if len(ids) >= CONTEXT:
        return 400, {"error": {"type": "exceed_context_size_error", "message": f"the prompt has {len(ids)} tokens, the context {CONTEXT}"}}
    r = generate(ids, **settings)
    n, dt = int(r["n_tokens"]), r["seconds"]
    content, calls = tool_calls(r["text"]) if tools else (r["text"], [])
    full = n >= min(settings["max_new_tokens"], CONTEXT - len(ids))
    return 200, {
        "object": "chat.completion", "model": "flung-8b",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content, **({"tool_calls": calls} if calls else {})},
                     "finish_reason": "length" if full else "tool_calls" if calls else "stop"}],
        "usage": {"prompt_tokens": len(ids), "completion_tokens": n},
        "timings": {"prompt_n": len(ids), "predicted_n": n, "predicted_ms": dt * 1000, "predicted_per_second": n / dt if dt else None},
        "flung": {k: r[k] for k in ("nfe_per_block", "settings") if k in r},
    }


def server(host: str, port: int, tok, generate, steps: int | None = None) -> HTTPServer:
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
                if self.path == "/apply-template":
                    code, reply = 200, {"prompt": prompt_text(tok, body["messages"])}
                elif self.path == "/tokenize":
                    code, reply = 200, {"tokens": token_ids(tok, body["content"])}
                else:
                    code, reply = chat(tok, generate, body, steps)
            except Exception as e:
                code, reply = 500, {"error": {"message": f"{type(e).__name__}: {e}"}}
            self._send(reply, code)

    return HTTPServer((host, port), H)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5910)
    ap.add_argument("--steps", type=int, help="denoising steps per 128-token block (model default 64)")
    a = ap.parse_args()

    import torch
    from transformers import AutoModel, AutoTokenizer
    tok = AutoTokenizer.from_pretrained(a.model, trust_remote_code=True, local_files_only=True)
    model = AutoModel.from_pretrained(a.model, trust_remote_code=True, local_files_only=True,
                                      dtype=torch.bfloat16).to("cuda").eval()
    print(f"loaded {a.model}; VRAM {torch.cuda.memory_allocated() / 2**20:.0f} MiB", flush=True)

    def generate(ids, **settings):
        torch.cuda.synchronize()
        t0 = time.time()
        with torch.inference_mode():
            r = model.generate(torch.tensor(ids, dtype=torch.long), **settings)
        torch.cuda.synchronize()
        return {**r, "text": tok.decode(r["reply_ids"], skip_special_tokens=True).strip(), "seconds": time.time() - t0}

    server(a.host, a.port, tok, generate, a.steps).serve_forever()


if __name__ == "__main__":
    main()
