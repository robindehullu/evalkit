"""servers/flung_server.py without its model: the tools reach the prompt, calls are read from the reply, and a whole
web_research task goes through it. The tokenizer and the model are stand-ins; a token is a word."""
import importlib.util
import json
import types
from pathlib import Path

import pytest

from conftest import harness_task, serve
from evalkit import harness, runner

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("flung_server", ROOT / "servers/flung_server.py")
flung = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(flung)

SEARCH = {"type": "function", "function": {"name": "search", "parameters": {}}}


class Tokenizer:
    def apply_chat_template(self, messages, tools=None, tokenize=True, add_generation_prompt=False):
        assert not tokenize and add_generation_prompt
        return "\n".join([*(f"tool {t['function']['name']}" for t in tools or []), *(json.dumps(m) for m in messages), "assistant"])

    def __call__(self, text, add_special_tokens=True):
        assert not add_special_tokens
        return {"input_ids": list(range(len(text.split())))}


def model(*texts):
    """A generate() that gives these replies in turn, and what it was asked."""
    asked, left = [], list(texts)

    def generate(ids, **settings):
        asked.append((len(ids), settings))
        text = left.pop(0)
        return {"text": text, "n_tokens": len(text.split()), "seconds": .5, "nfe_per_block": 9.0, "settings": settings, "reply_ids": []}
    return generate, asked


def call(name, **args):
    return f"<tool_call>\n{json.dumps({'name': name, 'arguments': args})}\n</tool_call>"


def test_the_tools_and_their_results_reach_the_prompt():
    asked = [{"role": "user", "content": "Find it"}, {"role": "assistant", "content": None, "tool_calls": [{"id": "call_0", "function": {"name": "search"}}]},
             {"role": "tool", "tool_call_id": "call_0", "content": "Results 1-8"}]
    text = flung.prompt_text(Tokenizer(), asked, [SEARCH])
    assert text.startswith("tool search\n") and '"tool_calls"' in text and '{"role": "tool", "content": "Results 1-8"}' in text
    assert "null" not in text


def test_calls_are_read_from_the_reply():
    text, calls = flung.tool_calls("Let me look.\n" + call("search", query="é") + "\n" + call("open_page", url="/a", part=2))
    assert text == "Let me look." and [c["id"] for c in calls] == ["call_0", "call_1"]
    assert [(c["function"]["name"], json.loads(c["function"]["arguments"])) for c in calls] == [("search", {"query": "é"}), ("open_page", {"url": "/a", "part": 2})]


def test_a_call_without_its_end_tag_or_arguments_counts():
    assert flung.tool_calls('<tool_call>{"name": "finish"}')[1][0]["function"] == {"name": "finish", "arguments": "{}"}


@pytest.mark.parametrize("text", ["finish()", "<tool_call>\nsearch(x)\n</tool_call>", "<tool_call>[1]</tool_call>", '<tool_call>{"name": 3}</tool_call>',
                                  "<tool_call>", call("search", query="a") + "<tool_call>{"])
def test_what_is_no_call_stays_text(text):
    assert flung.tool_calls(text) == (text, [])


def test_a_request_without_tools_gets_its_text_as_it_is():
    generate, asked = model(call("search", query="a"))
    code, reply = flung.chat(Tokenizer(), generate, {"messages": [{"role": "user", "content": "Write a call"}], "seed": 3, "temperature": .3})
    message = reply["choices"][0]["message"]
    assert code == 200 and "tool_calls" not in message and message["content"].startswith("<tool_call>")
    assert asked[0][1] == {"seed": 3, "temperature": .3, "max_new_tokens": flung.REPLY_TOKENS}


@pytest.mark.parametrize("words, max_tokens, ends", [(3, 10, "stop"), (10, 10, "length"), (40, 9999, "length")])
def test_a_reply_that_fills_its_limit_or_the_context_says_so(monkeypatch, words, max_tokens, ends):
    asked = {"messages": [{"role": "user", "content": "x"}], "max_tokens": max_tokens}
    monkeypatch.setattr(flung, "CONTEXT", 40 + len(flung.token_ids(Tokenizer(), flung.prompt_text(Tokenizer(), asked["messages"]))))
    assert flung.chat(Tokenizer(), model(" ".join(["a"] * words))[0], asked)[1]["choices"][0]["finish_reason"] == ends


def test_a_whole_task_goes_through_the_server():
    """A search, a page and the answer, as evalkit asks for them; then a prompt above the context, which it knows as that."""
    generate, asked = model(call("search", query="Dovrelund Storm 4"), call("open_page", url="/products/dovrelund-storm-4"), call("finish", answer="571.35"))
    srv = serve(flung.server("127.0.0.1", 0, Tokenizer(), generate))
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        cfg = {"name": "stub", "engine": "command", "command": ["x"]}
        _, rec, failure = harness.run(ROOT, types.SimpleNamespace(base=base, url=f"{base}/v1/chat/completions"), cfg,
                                      harness_task("web_research.shop_order_with_bulky_delivery"), {"seed": 1}, 1, flung.CONTEXT)
        with pytest.raises(runner.ContextFull):
            runner._post(f"{base}/v1/chat/completions", {"messages": [{"role": "user", "content": "x " * flung.CONTEXT}]}, 10)
    finally:
        srv.shutdown()
        srv.server_close()
    assert failure is None and (rec["content"], rec["stop"], rec["turns"], rec["tool_errors"]) == ("571.35", "finish", 3, 0)
    assert len(rec["searches"]) == len(rec["opened"]) == 1 and asked[2][0] > asked[1][0] > asked[0][0]
