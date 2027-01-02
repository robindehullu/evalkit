"""Chat replies read as they are written, so that evalkit can end one that repeats itself or takes too long.

`ask` sends a request and reads its reply: the assembled reply, in the form the server gives without `stream`, and why
evalkit cut it (LOOP, TIME_LIMIT) or None. Closing the connection is what stops the server: llama.cpp, vLLM, QEngine
and Strata all end a request whose client has left. A server that ignores `stream` and answers in one piece (Flung's)
is read as it is: only the time limit can end that, and then there is no text to keep.

It also owns the loop rules (`loops`, `LoopWatch` for a text, `repeats_calls` for an agent's tool calls) and how an
answer ended (`ended_by`, the codes of db.ENDED_BY)."""
import http.client
import io
import json
import time
import urllib.error
from typing import NamedTuple
from urllib.parse import urlsplit

from . import runner

TIME_LIMIT_S = 3600   # s for one answer; for an agent task, over the whole task
CONNECT_S = 60        # s to reach the server
STALL_S = 600         # s without a byte up to the time limit: the server hangs (an error), the model is not slow
LOOP_TAIL, LOOP_REPS = 600, 4   # a text loops when its last LOOP_TAIL characters repeat a block LOOP_REPS+ times
LOOP_MORE = 2000      # characters a text must go on looping before it is cut
LOOP_STEP = 200       # characters between two looks
CALL_BLOCK, CALL_REPS = 4, 5    # an agent loops when it makes the calls of up to CALL_BLOCK replies CALL_REPS times in a row
CONTEXT_SLACK = 1024  # tokens a reply may end before its context and still have filled it (cached or reserved ones)

MODEL, CONTEXT, TOKEN_CAP, LOOP, TIME_LIMIT, AGENT_LIMIT = (
    "model", "context", "token_cap", "loop", "time_limit", "agent_limit")   # db.ENDED_BY says what each means
TEXT_KEYS = ("content", "reasoning_content", "reasoning")   # where a chunk's delta carries generated text


# ---------- loops ----------

def loops(text) -> bool:
    """The end of a text repeats one block of up to LOOP_TAIL / LOOP_REPS characters, LOOP_REPS times or more."""
    t = (text or "")[-LOOP_TAIL:]
    return len(t) == LOOP_TAIL and any(t[p:] == t[:-p] for p in range(1, LOOP_TAIL // LOOP_REPS + 1))


class LoopWatch:
    """Looks at a growing text every LOOP_STEP characters, however it is cut into chunks. add() is True once the text
    has looped at every look over LOOP_MORE characters."""

    def __init__(self):
        self.tail, self.n, self.since = "", 0, None   # n: characters looked at; since: where the loop was first seen

    def add(self, text: str) -> bool:
        self.tail += text
        # tail starts LOOP_TAIL characters (or all there are) before the last look
        while len(self.tail) - min(self.n, LOOP_TAIL) >= LOOP_STEP:
            end = min(self.n, LOOP_TAIL) + LOOP_STEP
            seen, self.n = self.tail[:end], self.n + LOOP_STEP
            if not loops(seen):
                self.since = None
            elif self.since is None:
                self.since = self.n
            elif self.n - self.since >= LOOP_MORE:
                return True
            self.tail = seen[-LOOP_TAIL:] + self.tail[end:]
        return False


def repeats_calls(messages: list) -> bool:
    """An agent's last replies repeat the tool calls of up to CALL_BLOCK replies, CALL_REPS times. The results need no
    look: a harness's tools depend only on the calls before them, so the same round of calls gets the same answers."""
    made = [[(c["function"].get("name"), c["function"].get("arguments")) for c in m.get("tool_calls") or []]
            for m in messages[-CALL_BLOCK * CALL_REPS:]]
    return any(len(made) >= p * CALL_REPS and made[-p * CALL_REPS:-p] == made[-p * (CALL_REPS - 1):]
               for p in range(1, CALL_BLOCK + 1))


# ---------- how an answer ended ----------

def ended_by(finish_reason, tokens, cap, prompt_tokens, context) -> str | None:
    """How a reply the server ended itself ended. `finish_reason` is the chat API's own code: `length` for any limit,
    which the counts tell apart (cap: the max_tokens that was sent). None: they don't say."""
    if finish_reason is None:
        return None
    if finish_reason != "length":
        return MODEL
    if tokens is None:
        return None
    if cap is not None and tokens >= cap:
        return TOKEN_CAP
    if context is not None and (prompt_tokens or 0) + tokens >= context - CONTEXT_SLACK:
        return CONTEXT
    return None


# ---------- reading ----------

def _error(url: str, error) -> Exception:
    """The AnswerError for an error a server sends inside a stream it has started: classified like the HTTP error
    the same message would have been before the stream began."""
    error = error if isinstance(error, dict) else {"message": str(error)}
    code = error.get("code")
    code = code if isinstance(code, int) and 400 <= code < 600 else 500
    return runner.answer_error(urllib.error.HTTPError(url, code, "in the stream", {},
                                                      io.BytesIO(json.dumps({"error": error}).encode())))


def chunks(url: str, lines):
    """The chunks of a streamed chat reply up to its [DONE], and None for a line that carries none (a keep-alive, the
    blank line between events). An error in the stream and one that ends early raise the AnswerError they are."""
    for raw in lines:
        line = raw.strip()
        if not line.startswith(b"data:"):
            yield None
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            return
        try:
            chunk = json.loads(data)
        except ValueError:
            raise runner.RequestRefused(f"a chunk of the stream is not JSON: {data[:200]!r}") from None
        if chunk.get("error"):
            raise _error(url, chunk["error"])
        yield chunk
    raise runner.ServerUnavailable("the stream ended before its [DONE]")


def text_of(chunk) -> str:
    """The text a chunk adds, reasoning and answer alike."""
    return "".join((c.get("delta") or {}).get(k) or "" for c in chunk.get("choices") or [] for k in TEXT_KEYS)


class Assembled:
    """The chat reply that a stream's chunks add up to."""

    def __init__(self):
        self.top, self.choice, self.message, self.calls = {}, {}, {"role": "assistant", "content": ""}, {}

    def add(self, chunk: dict):
        self.top.update({k: v for k, v in chunk.items() if k not in ("choices", "object") and v is not None})
        for c in (chunk.get("choices") or [])[:1]:   # one reply is asked for
            self.choice.update({k: v for k, v in c.items() if k not in ("delta", "index") and v is not None})
            for k, v in (c.get("delta") or {}).items():
                if k == "tool_calls":
                    self._calls(v or [])
                elif k in TEXT_KEYS:
                    if v is not None:
                        self.message[k] = self.message.get(k, "") + v
                elif v is not None:
                    self.message[k] = v

    def _calls(self, parts):
        for at, part in enumerate(parts):
            call = self.calls.setdefault(part.get("index", at), {"type": "function", "function": {"name": "", "arguments": ""}})
            call.update({k: v for k, v in part.items() if k not in ("index", "function") and v is not None})
            for k, v in (part.get("function") or {}).items():
                if v is not None:
                    call["function"][k] = call["function"].get(k, "") + v

    def reply(self) -> dict:
        message = dict(self.message)
        if self.calls:
            message["tool_calls"] = [self.calls[i] for i in sorted(self.calls)]
        return {**self.top, "object": "chat.completion",
                "choices": [{"index": 0, "finish_reason": None, **self.choice, "message": message}]}


class Read(NamedTuple):
    reply: dict
    cut: str | None = None       # LOOP or TIME_LIMIT when evalkit ended it
    start: float = 0.0           # clock() when it was sent, and at its first and its last text (None without any)
    first: float | None = None
    last: float | None = None


def _lines(response, sock, clock, deadline, heard):
    """The response's lines, waiting for each no longer than the deadline. heard[0]: when the last one came."""
    while True:
        sock.settimeout(max(deadline - clock(), 0.001))
        line = response.readline()
        if not line:
            return
        heard[0] = clock()
        yield line


def ask(url: str, body: dict, deadline: float, worked=False, clock=time.monotonic) -> Read:
    """POST a chat request and read its reply until it ends, loops or `deadline` (on `clock`) passes. What fails raises
    what urllib raises for it (urllib.error.HTTPError, URLError) or the AnswerError it is (runner.answer_error reads
    both). At the deadline what came so far is the answer. It is an AnswerTimeout when the server sent nothing for the
    last STALL_S seconds, or nothing at all, unless the model has already `worked` (an agent task's earlier replies)."""
    at = urlsplit(url)
    connection = http.client.HTTPSConnection if at.scheme == "https" else http.client.HTTPConnection
    start = clock()
    if worked and start >= deadline:
        return Read(Assembled().reply(), TIME_LIMIT, start)
    conn = connection(at.hostname, at.port, timeout=CONNECT_S)
    response = None
    heard, first, last, watch, got = [start], None, None, LoopWatch(), Assembled()
    cut = None
    try:
        try:
            conn.connect()
            sock = conn.sock   # the response keeps it when the connection lets it go
            conn.request("POST", at.path + (f"?{at.query}" if at.query else ""), json.dumps(body).encode(),
                         {"Content-Type": "application/json", "Connection": "close"})
        except OSError as e:
            raise urllib.error.URLError(e) from e
        sock.settimeout(max(deadline - clock(), 0.001))
        try:
            response = conn.getresponse()
            if response.status != 200:
                raise urllib.error.HTTPError(url, response.status, response.reason, response.headers,
                                             io.BytesIO(response.read()))
            if response.headers.get_content_type() != "text/event-stream":
                raw = response.read()
                try:
                    return Read(json.loads(raw), None, start)
                except ValueError:
                    raise runner.RequestRefused(f"the reply is not JSON: {raw[:200]!r}") from None
            for chunk in chunks(url, _lines(response, sock, clock, deadline, heard)):
                if chunk is not None:
                    got.add(chunk)
                    if text := text_of(chunk):
                        last = clock()
                        first = last if first is None else first
                        if watch.add(text):
                            cut = LOOP
                            break
                if clock() >= deadline:
                    raise TimeoutError
        except TimeoutError as e:
            silent = clock() - heard[0]
            if silent >= STALL_S or (heard[0] == start and not worked):
                raise runner.AnswerTimeout(f"no complete reply after {clock() - start:.0f} s, the last sign of the"
                                           f" server {silent:.0f} s ago") from e
            cut = TIME_LIMIT
        return Read(got.reply(), cut, start, first, last)
    finally:
        if response is not None:
            response.close()
        conn.close()


def timed(engine, base: str, reply: dict, read: Read) -> dict:
    """`reply` (read.reply in evalkit's form, Engine.common_reply) with `timings` when evalkit cut it: a server gives
    its figures at the end of a reply, which a cut one never reaches. The tokens come from the last chunk's running
    usage, else from the engine's tokenizer (Engine.count_text); the speeds from when the text arrived here."""
    if read.cut is None or (reply.get("timings") or {}).get("predicted_n") is not None:
        return reply
    message, usage = reply["choices"][0]["message"], reply.get("usage") or {}
    n = usage.get("completion_tokens")
    if n is None and read.first is not None:
        n = engine.count_text(base, (message.get("reasoning_content") or "") + (message.get("content") or ""))
    out = {}
    if usage.get("prompt_tokens") is not None:
        out["prompt_n"] = usage["prompt_tokens"]
    if n is not None:
        out["predicted_n"] = n
        if n > 1 and read.first is not None and read.last > read.first:
            tps = (n - 1) / (read.last - read.first)
            out.update(predicted_per_second=tps, predicted_ms=1000 * n / tps)
    return {**reply, "timings": out}
