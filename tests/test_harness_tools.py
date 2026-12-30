"""A model may send any JSON as a tool argument. A path that is no text is the model's mistake: it gets the harness's
own error as the tool's result and goes on. It never ends the run."""
import json
import types
from pathlib import Path

import pytest

from conftest import answer_harness
from evalkit import harness

ROOT = Path(__file__).resolve().parent.parent


def reply(name, args):
    call = {"id": "c1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
    return {"choices": [{"finish_reason": "tool_calls", "message": {"content": "", "tool_calls": [call]}}]}


def run_with(monkeypatch, module, name, args):
    """harness.run on an agent task whose model makes one tool call, then finishes: (the record, that call's result)."""
    mod = harness._module(ROOT, module)
    replies, seen = [reply(name, args), reply("finish", {})], []

    def post(*a, **kw):
        body = next(x for x in a if isinstance(x, dict))
        if not body.get("tools"):   # h2h3 counts the tokens of its conversation
            return {"prompt": "", "tokens": []}
        seen[:] = [m["content"] for m in body["messages"] if m["role"] == "tool"]
        return replies.pop(0)

    answer_harness(monkeypatch, mod, post)
    srv = types.SimpleNamespace(base="http://127.0.0.1:9", url="http://127.0.0.1:9/v1/chat/completions")
    task = next(t["id"] for t in mod.all_tasks() if t.get("cat") == "agent")
    spec = {"name": "stub", "engine": "external", "url": srv.url, "served_model": "stub"}
    rec = harness.run(ROOT, srv, spec, {"harness": {"module": module, "task": task}}, {"seed": 1}, 1)[1]
    return rec, seen[0]


@pytest.mark.parametrize("module", ["h2h2", "h2h3"])
@pytest.mark.parametrize("name,path", [("read_file", True), ("read_file", None), ("write_file", 3),
                                       ("write_file", ["a.py"]), ("read_file", {"path": "a.py"})])
def test_a_path_that_is_no_text_is_a_tool_error(monkeypatch, module, name, path):
    rec, result = run_with(monkeypatch, module, name, {"path": path, "content": "x"})
    assert result == "error: path must be a plain file name in the project directory"
    assert (rec["stop"], rec["tool_errors"]) == ("finish", 1)


@pytest.mark.parametrize("module", ["h2h2", "h2h3"])
def test_a_good_call_reaches_the_tool_unchanged(monkeypatch, module):
    rec, result = run_with(monkeypatch, module, "write_file", {"path": "notes.md", "content": "hello"})
    assert result == "wrote 5 characters to notes.md"
    assert (rec["stop"], rec["tool_errors"]) == ("finish", 0)
