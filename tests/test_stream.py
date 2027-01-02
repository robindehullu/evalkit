"""Replies read as they are written (evalkit/stream.py): put together, cut when they loop or take too long, and how each
answer ended (sample.ended_by), in the runner, in the harness tasks and for the answers from before schema 21."""
import json
import random
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import AGENT, AGENT_COMPACT, PROGRAM, PROGRAM_FITTED, harness_task, serve
from evalkit import db, engines, harness, migrations, runner, stream, sync
from test_fixture import synced
from test_views import history, point_alpha_at  # noqa: F401 (a fixture)

ROOT = Path(__file__).resolve().parent.parent
LOOP = "and the churches of the and "


class Stub:
    """A model server whose reply is what `script(send, n)` sends: send(delta, finish=None, **top) writes a chunk.
    `left` is set when a write fails because evalkit has closed the connection."""

    def __init__(self, script, status=200):
        self.bodies, self.left = [], threading.Event()
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if not self.path.endswith("/chat/completions"):   # the token routes of a harness: it falls back to an estimate
                    return self.send_error(404)
                stub.bodies.append(body)
                self.send_response(status)
                self.send_header("Content-Type", "text/event-stream" if status == 200 else "application/json")
                self.end_headers()
                if status != 200:
                    return self.wfile.write(json.dumps({"error": {"message": "stub"}}).encode())

                def send(delta=None, finish=None, raw=None, **top):
                    choices = [] if delta is None else [{"index": 0, "delta": delta, "finish_reason": finish}]
                    self.wfile.write(raw or b"data: " + json.dumps({"id": "x", "choices": choices, **top}).encode() + b"\n\n")
                try:
                    if script(send, len(stub.bodies)) is not False:
                        self.wfile.write(b"data: [DONE]\n\n")
                except OSError:
                    stub.left.set()

        self.httpd = serve(ThreadingHTTPServer(("127.0.0.1", 0), H))
        self.httpd.daemon_threads = True
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"
        self.url = self.base + "/v1/chat/completions"


@pytest.fixture
def server():
    made = []

    def make(script, status=200):
        made.append(Stub(script, status))
        return made[-1]
    yield make
    for s in made:
        s.httpd.shutdown()
        s.httpd.server_close()


def ask(stub, seconds=10.0, **kw):
    return stream.ask(stub.url, {"messages": []}, time.monotonic() + seconds, **kw)


def forever(send, n, text=LOOP, timings=True):
    k = 0
    while True:
        k += 1
        send({"content": text}, **({"timings": {"predicted_n": 7 * k, "predicted_ms": 70.0 * k,
                                                "predicted_per_second": 100.0, "prompt_n": 5}} if timings else {}))


# ---------- the loop rule ----------

def cut_at(text, sizes):
    """How many characters a LoopWatch had when it said stop, for chunks of these sizes; None if it never did."""
    watch, at = stream.LoopWatch(), 0
    while at < len(text):
        n = next(sizes)
        at += n
        if watch.add(text[at - n:at]):
            return min(at, len(text))
    return None


def test_a_loop_is_cut_once_it_has_gone_on():
    start = "".join(random.Random(1).choices("abcdefgh ", k=5000))
    at = cut_at(start + LOOP * 500, iter(lambda: 1, None))
    assert 5000 + stream.LOOP_MORE < at <= 5000 + stream.LOOP_TAIL + stream.LOOP_MORE + 2 * stream.LOOP_STEP
    assert cut_at(start + LOOP * 60 + start, iter(lambda: 1, None)) is None   # it found its way out
    assert cut_at(start * 3, iter(lambda: 1, None)) is None


def test_a_loop_is_cut_at_the_same_look_however_the_text_arrives():
    text = "x" * 137 + "".join(random.Random(2).choices("abc ", k=3000)) + LOOP * 500
    looks = {cut_at(text, iter(lambda: 1, None))}
    for size in (7, 199, 200, 201, 1700):
        at = cut_at(text, iter(lambda: size, None))
        looks.add((at - at % stream.LOOP_STEP) if size < stream.LOOP_STEP else min(looks))
        assert min(looks) <= at < min(looks) + max(size, 1)
    assert len(looks) == 1


# ---------- how a reply ended ----------

@pytest.mark.parametrize("finish, tokens, cap, prompt, context, end", [
    ("stop", 10, 100, 5, 1000, "model"), ("tool_calls", 10, 100, 5, 1000, "model"),
    ("length", 100, 100, 5, 65536, "token_cap"), ("length", 28525, 28672, 147, 28672, "context"),
    ("length", 28486, 28672, 122, 28672, "context"),       # part of the prompt came from the cache
    ("length", 10775, 64000, 225, 65536, None),            # neither: the server had a reason of its own
    ("length", None, 100, 5, 1000, None), (None, 10, 100, 5, 1000, None), ("length", 50, None, 5, None, None)])
def test_which_limit_ended_a_reply(finish, tokens, cap, prompt, context, end):
    assert stream.ended_by(finish, tokens, cap, prompt, context) == end


def test_every_end_has_a_code_and_words_on_the_page():
    page = (ROOT / "dashboard" / "static" / "labels.js").read_text().split("ended: {")[1].split("}")[0]
    assert all(f"{code}: " in page for code in db.ENDED_BY)
    codes = {stream.MODEL, stream.CONTEXT, stream.TOKEN_CAP, stream.LOOP, stream.TIME_LIMIT, stream.AGENT_LIMIT}
    assert codes == set(db.ENDED_BY) and set(harness.ENDS.values()) <= codes


# ---------- reading ----------

def test_a_stream_is_put_together_as_the_whole_reply(server):
    def script(send, n):
        send({"role": "assistant", "content": None})
        send(raw=b": keep-alive\n\n")
        send({"reasoning_content": "two "})
        send({"reasoning_content": "and two"})
        send({"content": "It is "})
        send({"content": "4"})
        for i, part in enumerate(['{"path":', ' "a.py"}']):
            send({"tool_calls": [{"index": 0, **({"id": "c1", "type": "function"} if not i else {}),
                                  "function": {**({"name": "read_file"} if not i else {}), "arguments": part}}]})
        send({"tool_calls": [{"index": 1, "id": "c2", "type": "function", "function": {"name": "finish", "arguments": "{}"}}]})
        send({}, "tool_calls")
        send(usage={"completion_tokens": 9}, timings={"predicted_n": 9})
    got = ask(server(script))
    assert got.cut is None and got.start <= got.first <= got.last
    assert got.reply == {"id": "x", "object": "chat.completion", "usage": {"completion_tokens": 9},
                         "timings": {"predicted_n": 9}, "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                             "role": "assistant", "content": "It is 4", "reasoning_content": "two and two", "tool_calls": [
                                 {"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "a.py"}'}},
                                 {"id": "c2", "type": "function", "function": {"name": "finish", "arguments": "{}"}}]}}]}


def test_a_looping_reply_is_cut_and_its_server_is_left(server):
    s = server(forever)
    got = ask(s)
    text = got.reply["choices"][0]["message"]["content"]
    assert got.cut == "loop" and text.startswith(LOOP * 90) and len(text) < 4000
    assert s.left.wait(10)   # its next write failed: this is what makes a real server stop


def test_at_the_time_limit_the_text_so_far_is_the_answer(server):
    def script(send, n):
        send({"content": "still "})
        send({"content": "going"})
        time.sleep(0.6)
    got = ask(server(script), seconds=0.3)
    assert (got.cut, got.reply["choices"][0]["message"]["content"]) == ("time_limit", "still going")


def test_a_server_that_sends_nothing_is_a_timeout(server, monkeypatch):
    s = server(lambda send, n: time.sleep(0.5))
    with pytest.raises(runner.AnswerTimeout):
        ask(s, seconds=0.2)
    got = ask(s, seconds=0.2, worked=True)   # a later reply of an agent task whose time runs out
    assert got.cut == "time_limit" and got.reply["choices"][0]["message"]["content"] == ""
    monkeypatch.setattr(stream, "STALL_S", 0.1)   # silent for long: it hangs, also in the middle of a reply
    with pytest.raises(runner.AnswerTimeout):
        ask(s, seconds=0.2, worked=True)

    def hangs(send, n):
        send({"content": "Once"})
        time.sleep(0.5)
    with pytest.raises(runner.AnswerTimeout):
        ask(server(hangs), seconds=0.3)


@pytest.mark.parametrize("last, kind", [
    (dict(error={"code": 500, "type": "server_error", "message": "unreadable"}), "server_error"),
    (dict(error={"code": 400, "type": "exceed_context_size_error"}), "token_limit"), (None, "server_down")])
def test_a_stream_that_fails_is_the_error_it_is(server, last, kind):
    def script(send, n):
        send({"content": "Once"})
        if last:
            send(**last)
        return False   # no [DONE]
    with pytest.raises(runner.AnswerError) as e:
        ask(server(script))
    assert e.value.kind == kind


def test_the_figures_of_a_cut_reply(server):
    """llama.cpp says them on every chunk; else the usage so far, or the engine's tokenizer, and the clock here."""
    got = ask(server(forever))
    llama = engines.get("llama-server")
    assert stream.timed(llama, "", got.reply, got) is got.reply and got.reply["timings"]["predicted_per_second"] == 100.0
    got = stream.Read({"choices": [{"message": {"content": "abc"}}], "usage": {"completion_tokens": 101, "prompt_tokens": 7}},
                      "loop", 0.0, 1.0, 3.0)
    assert stream.timed(engines.get("vllm"), "", got.reply, got)["timings"] == {
        "prompt_n": 7, "predicted_n": 101, "predicted_per_second": 50.0, "predicted_ms": 2020.0}
    counting = types.SimpleNamespace(count_text=lambda base, text: len(text))
    assert stream.timed(counting, "", {"choices": got.reply["choices"]}, got)["timings"]["predicted_n"] == 3
    whole = got._replace(cut=None)
    assert "timings" not in stream.timed(counting, "", whole.reply, whole)


def test_an_engine_counts_a_text_with_its_own_tokenizer(monkeypatch):
    engine = engines.get("strata")
    monkeypatch.setattr(type(engine), "count_tokens", lambda self, base, m: 10 + len(m[0]["content"].split()))
    assert engine.count_text("http://x", "a b c") == 3

    def refuses(*a):
        raise OSError
    monkeypatch.setattr(type(engine), "count_tokens", refuses)
    assert engine.count_text("http://x", "a b c") is None
    assert engines.get("llama-server").count_text("http://x", "a") is None


# ---------- the runner ----------

def test_a_cut_answer_is_stored_and_graded(history, server):
    root, con = history

    def script(send, n):
        send({"reasoning_content": "hm"})
        forever(send, n)
    s = server(script)
    point_alpha_at(root, s.httpd.server_port)
    sync.run(con, root, log=lambda *a: None)
    run_id = runner.run(con, root, "extra", "alpha", reps=1)
    rows = con.execute("SELECT * FROM sample WHERE run_id = ?", (run_id,)).fetchall()
    assert rows
    for r in rows:
        assert (r["status"], r["ended_by"], r["finish_reason"], r["reasoning"]) == ("ok", "loop", None, "hm")
        assert r["content"].startswith(LOOP.strip()) and r["gen_tokens"] > 100 and r["gen_tps"] == 100.0
        assert json.loads(r["response"])["choices"][0]["message"]["content"] == r["content"]
        assert con.execute("SELECT ended_by FROM fact_answer WHERE sample_id = ?", (r["id"],)).fetchone()[0] == "loop"
    assert all(b["stream"] for b in s.bodies)


# ---------- the harness tasks ----------

def harness_run(stub, task_id, **params):
    srv = types.SimpleNamespace(base=stub.base, url=stub.url)
    spec = {"name": "s", "engine": "external", "url": stub.base + "/v1", "served_model": "m", "settings": {"context": 65536}}
    _, rec, failure = harness.run(ROOT, srv, spec, harness_task(task_id), {"seed": 1, **params}, 1)
    return runner.harness_row(rec, failure)


def call(send, name, **args):
    send({"reasoning_content": f"I {name}"})
    send({"tool_calls": [{"index": 0, "id": "c", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]})
    send({}, "tool_calls")
    send(usage={"prompt_tokens": 9, "completion_tokens": 5}, timings={"prompt_n": 9, "predicted_n": 5, "predicted_ms": 50})


@pytest.mark.parametrize("task_id", [PROGRAM, PROGRAM_FITTED])
def test_a_looping_reply_of_a_harness_task_is_cut_and_its_reasoning_kept(server, task_id):
    def script(send, n):
        forever(lambda d, **top: send({"reasoning_content": d["content"]}, **top), n)
    row = harness_run(server(script), task_id)
    assert (row["status"], row["ended_by"]) == ("ok", "loop") and row["reasoning"].startswith(LOOP * 90)
    record = json.loads(row["extra"])["harness_record"]
    assert "reasoning" not in record and record["results"] and row["gen_tokens"] > 100


@pytest.mark.parametrize("task_id", [AGENT, AGENT_COMPACT])
def test_an_agent_task_ends_by_itself(server, task_id):
    s = server(lambda send, n: call(send, "list_files" if n % 3 else "finish"))
    row = harness_run(s, task_id)
    assert (row["status"], row["ended_by"], row["finish_reason"]) == ("ok", "model", "finish")
    assert "--- reply 1 ---\nI list_files" in row["reasoning"] and "--- reply 3 ---\nI finish" in row["reasoning"]


@pytest.mark.parametrize("task_id", [AGENT, AGENT_COMPACT])
def test_an_agent_that_makes_the_same_calls_again_and_again_is_cut(server, task_id):
    s = server(lambda send, n: call(send, "read_file", path=f"f{n % 2}.py"))   # two calls in turn, without end
    row = harness_run(s, task_id)
    assert (row["status"], row["ended_by"], row["finish_reason"]) == ("ok", "loop", "repeated calls")
    record = json.loads(row["extra"])["harness_record"]
    assert record["results"] and record["turns"] == len(s.bodies) == 2 * stream.CALL_REPS


def test_an_agent_may_take_as_many_turns_as_it_needs(server):
    s = server(lambda send, n: call(send, "finish") if n == 150 else call(send, "read_file", path=f"f{n}.py"))
    row = harness_run(s, AGENT)
    assert (row["ended_by"], row["finish_reason"]) == ("model", "finish") and len(s.bodies) >= 150


TEST, READ, ODD = ("run_tests", "{}"), ("read_file", '{"path": "a.py"}'), ("read_file", "{not JSON")


@pytest.mark.parametrize("rounds, stuck", [
    ([], False), ([[TEST]] * 4, False), ([[TEST]] * 5, True), ([[ODD]] * 5, True),
    ([[READ]] + [[TEST]] * 5, True),                         # what came before does not matter
    ([[TEST]] * 5 + [[READ]], False),                        # it went on to something else
    ([[TEST, READ]] * 5, True), ([[TEST], [READ]] * 5, True), ([[TEST], [READ]] * 4, False),
    ([[("write_file", str(i))] if i % 2 else [TEST] for i in range(40)], False),   # tests after each new version
    ([[(c, "{}")] for c in "abcd"] * 5, True), ([[(c, "{}")] for c in "abcde"] * 5, False)])
def test_when_an_agent_repeats_its_calls(rounds, stuck):
    messages = [{"tool_calls": [{"id": str(n), "function": {"name": name, "arguments": args}} for name, args in calls]}
                for n, calls in enumerate(rounds)]
    assert stream.repeats_calls(messages) is stuck


def test_an_agent_task_has_one_time_limit_for_all_its_replies(server, monkeypatch):
    monkeypatch.setattr(stream, "TIME_LIMIT_S", 0.5)

    def script(send, n):
        if n == 3:
            time.sleep(1)   # still reading its prompt when the time is up
        call(send, "list_files")
    row = harness_run(server(script), AGENT)
    assert (row["status"], row["ended_by"], row["gen_tokens"]) == ("ok", "time_limit", 10)


@pytest.mark.parametrize("task_id", [PROGRAM, PROGRAM_FITTED])
def test_a_refused_single_reply_is_an_answer_error(server, task_id):
    """The harness does not catch it: it reaches the runner, which stores the answer as failed and goes on."""
    with pytest.raises(runner.AnswerError) as e:
        harness_run(server(None, status=503), task_id)
    assert e.value.kind == "server_down"


# ---------- the answers from before ----------

def old(finish, tokens, prompt=100, context=65536, request=None, record=None):
    return dict(finish_reason=finish, gen_tokens=tokens, prompt_tokens=prompt, context=context,
                request=json.dumps(request or {}), extra=json.dumps({"harness_record": record}) if record else None)


@pytest.mark.parametrize("row, end", [
    (old("stop", 50), "model"), (old("length", 512, request={"max_tokens": 512}), "token_cap"),
    (old("length", 28497, 47, 28672, {"max_tokens": 28672}), "context"), (old(None, 5), None),
    (old("finish", 900, record={"stop": "finish", "turns": 5}), "model"),
    (old("turn limit", 900, record={"stop": "turn limit", "turns": 40}), "agent_limit"),
    (old("time limit", 900, record={"stop": "time limit", "turns": 40}), "time_limit"),
    (old("length", 64000, record={"stop": "length", "turns": 1, "max_reply": 64000}), "token_cap"),
    (old("length", 28525, 147, 28672, {"settings": {"MAX_TOKENS": 64000}}, {"stop": "length", "turns": 1}), "context"),
    (old("length", 10775, 225, 65536, {"settings": {"MAX_TOKENS": 64000}}, {"stop": "length", "turns": 1}), None),
    (old("x", 40000, 9000, record={"stop": "reply hit token limit", "turns": 4}), "token_cap"),
    (old("x", 40000, 90000, record={"stop": "reply hit token limit", "turns": 4}), None),   # the context, or the cap
    (old("x", 90000, 90000, record={"stop": "reply hit token limit", "turns": 4, "max_reply": 48000}), "token_cap"),
    (old("x", 250000, 90000, record={"stop": "reply hit token limit", "turns": 9, "max_reply": 48000}), "agent_limit"),
    (old("x", 900, record={"stop": 'http 400: {"message": "request exceeds the context window"}', "turns": 9}), "context"),
    (old("x", 900, record={"stop": "http 400: bad", "turns": 9}), None)])
def test_how_an_old_answer_ended(row, end):
    assert migrations._old_end(row) == end


def test_step_21_fills_the_answers_once_and_leaves_errors_alone(tmp_path):
    _, path = synced(tmp_path)
    con = db.open_raw(path)   # without the TEMP views, which read the column
    migrations._drop_views(con)
    con.execute("DROP TRIGGER IF EXISTS sample_status_update")
    con.execute("ALTER TABLE sample DROP COLUMN ended_by")
    con.execute("DROP TABLE ended_by")
    migrations.stamp(con, 20)
    con.commit()
    done = dict(migrations.migrate(con, log=lambda *a: None))[21]
    ends = con.execute("SELECT status, finish_reason, ended_by FROM sample").fetchall()
    assert {r["ended_by"] for r in ends if r["status"] == "error"} == {None}
    assert {r["ended_by"] for r in ends if r["finish_reason"] == "stop" and r["status"] == "ok"} == {"model"}
    assert done["answers filled"] == sum(r["ended_by"] is not None for r in ends)
    migrations.stamp(con, 20)   # as if its stamp were lost
    con.commit()
    assert dict(migrations.migrate(con, log=lambda *a: None))[21] == {}
    con.close()
