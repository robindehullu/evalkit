"""Tasks run by an external harness: the multi-turn agentic and large single-shot tasks of the November head-to-head
(harnesses/h2h/: h2h2.py and h2h3.py, the suites of the collection hard-tasks), with the changes noted in
harnesses/h2h/PATCHES.md.

task.yaml:
  harness: {module: h2h3, task: a_sql, files: [harnesses/h2h/*.py]}
  grader: {type: harness_cases}

The harness talks to the model itself (tool loop, workspace, hidden tests) and returns a record with per-case
results; the runner stores the record in sample.extra and the harness_cases grader scores it. The harness catches
the errors of its own requests and words them in the record's `stop`; run() also watches its requests, so the runner
learns which error ended the task (runner.answer_error) without reading that text.
Suite params: seed (rep 1), seed_step (added per rep; the harness used 100), harness_overrides (module settings).
Reply limits: a reply may fill the config's context, whatever caps the harness files name (REPLY_CAPS), and h2h3 shortens an
agent's history for that context (CTX). An agent task keeps its limits on turns and total tokens. A suite that overrides
a cap means it as part of the question. Suite max_tokens is not passed into the harness.
Structured output (evalkit/structured.py): the long-document recall tasks get the answer-line grammar added to the
harness's tool-free requests, for every config that enforces it.
Requests and replies: the engine's adapter makes a chat request one its server takes (Engine.chat_request) and gives
the reply in llama.cpp's form, which the harness reads (Engine.common_reply). Chat replies are read as they are written
(evalkit/stream.py) instead of by the harness's own post: one that loops is cut, and the whole task ends at
stream.TIME_LIMIT_S, whatever time limits the harness files name. The harness reads a cut reply as one that hit its token
limit; the record's `ended_by` says what it was, and `reasoning` has the reasoning of every reply, which the harness drops.
Tool calls: a `path` that is no text gets the harness's own error for a bad path (_text_path), in its record too.
"""
import importlib
import sys
import time
from pathlib import Path

from . import engines, stream

# The words a harness record's `stop` can have for an end that says it all -> how the answer ended (db.ENDED_BY). The
# others ("length", "reply hit token limit") are a reply's end, and that reply tells which limit it was.
ENDS = {"stop": stream.MODEL, "finish": stream.MODEL, "stopped without finish": stream.MODEL,
        "turn limit": stream.AGENT_LIMIT, "token limit": stream.AGENT_LIMIT, "time limit": stream.TIME_LIMIT,
        "context full": stream.CONTEXT}

REPLY_CAPS = {"h2h2": ("MAX_TOKENS",), "h2h3": ("SINGLE_TOKENS", "AGENT_REPLY")}   # each module's caps on one reply

_MODS = {}


def _module(root: Path, name: str):
    d = str(root / "harnesses" / "h2h")
    if d not in sys.path:
        sys.path.insert(0, d)
    if name not in _MODS:
        _MODS[name] = importlib.import_module(name)
    return _MODS[name]


def run(root: Path, srv, spec: dict, tspec: dict, params: dict, rep: int,
        context: int | None = None) -> tuple[dict, dict, object]:
    """(request, harness record, failure): failure is the runner.AnswerError of the harness's last request when that
    request failed (the task ended on it), else None. context: the config's (support.context), else the setup's own;
    when neither is known the harness files' limits stand."""
    from .runner import REQUEST_ERRORS, answer_error
    deadline = time.monotonic() + stream.TIME_LIMIT_S
    h = tspec["harness"]
    mod = _module(root, h["module"])
    managed = engines.of(spec).managed
    model = spec.get("served_model") or spec["name"]
    seed = params.get("seed", 0) + (rep - 1) * params.get("seed_step", 1)
    context = context or (spec.get("settings") or {}).get("context")
    room = {}
    if context:
        room = dict.fromkeys((*REPLY_CAPS[h["module"]], *(("CTX",) if h["module"] == "h2h3" else ())), context)
    settings = {"AGENT_WALL": stream.TIME_LIMIT_S, **room, **params.get("harness_overrides", {})}
    if h["module"] == "h2h2":
        settings["URL"] = srv.url
    else:
        settings["BASE"] = srv.base
        settings["TOKEN_PREFIX"] = "" if managed else f"/upstream/{model}"
        mod.R2.URL = srv.url
    old = {k: getattr(mod, k) for k in [*settings, "post"]}
    tools = mod if h["module"] == "h2h2" else mod.R2   # h2h3's agent calls h2h2's tools
    tool = tools.tool
    extra = {}
    try:
        for k, v in settings.items():
            setattr(mod, k, v)
        task = {t["id"]: t for t in mod.all_tasks()}[h["task"]]
        extra = _structured(mod, spec, task)
        eng = engines.of(spec)
        replies = []
        post = _streamed(old["post"], eng, spec, srv, extra, deadline, replies, context,
                         {getattr(mod, k) for k in REPLY_CAPS[h["module"]]})
        if h["module"] != "h2h2" and eng.own_token_count:
            post = _counted(post, eng, srv.base)
        last = []   # the error of the last request, [] once a request succeeds

        def watched(*args, **kw):
            try:
                reply = post(*args, **kw)
            except REQUEST_ERRORS as e:
                err = answer_error(e)
                if err is None:
                    raise
                last[:] = [err]
                raise
            last.clear()
            return reply
        mod.post = watched
        tools.tool = _text_path(tool)
        try:
            rec = mod.do_task(model, task, seed)
        except REQUEST_ERRORS as e:   # a single-reply task does not catch the error of its request
            if last and last[0] is not e:
                raise last[0] from e
            raise
        rec["ended_by"] = _ended(rec, replies, last, mod, task["cat"] == "agent")
        rec["reasoning"] = _reasoning(replies)
    finally:
        tools.tool = tool
        for k, v in old.items():
            setattr(mod, k, v)
    request = {"harness": h["module"], "task": h["task"], "model": model, "seed": seed,
               "settings": {k: v for k, v in settings.items() if k not in ("URL", "BASE")}}
    if extra:
        request["request_extra"] = extra
    return request, rec, (last[0] if last else None)


def _text_path(tool):
    """The harness's tool function for arguments of any JSON type: it matches `path` as text, so a model's true or null
    would raise. Such a path is passed on as "", which the harness refuses like any other bad path."""
    def checked(d, name, args, st):
        if not isinstance(args.get("path", ""), str):
            args = {**args, "path": ""}
        return tool(d, name, args, st)
    return checked


def _streamed(post, eng, spec, srv, extra, deadline, replies, context, caps):
    """The harness's post, with its chat requests sent as the engine takes them and their replies read as they are
    written, up to the task's deadline, in the form the harness reads. h2h2 posts (body), always a chat; h2h3 posts
    (path, body), also to llama.cpp's token routes. extra: fields for the tool-free requests (the answer grammar).
    replies: gets (message, how it ended) of each. caps: the module's caps on one reply; a request that asks for less
    than the context and for none of them has the room the harness counted, so a reply that fills it filled the context."""
    def streamed(*args, **kw):
        *path, body = args
        if path and not path[0].endswith("/chat/completions"):
            return post(*args, **kw)
        body = eng.chat_request(spec, body)
        if not body.get("tools"):
            body = {**body, **extra}
        got = stream.ask(srv.base + path[0] if path else srv.url, {**body, **eng.stream_fields}, deadline,
                         worked=bool(replies))
        reply = stream.timed(eng, srv.base, eng.common_reply(got.reply), got)
        choice, usage, times = reply["choices"][0], reply.get("usage") or {}, reply.get("timings") or {}
        end = got.cut or stream.ended_by(
            choice.get("finish_reason"), times.get("predicted_n", usage.get("completion_tokens")), body.get("max_tokens"),
            usage.get("prompt_tokens", times.get("prompt_n")), context)
        if end == stream.TOKEN_CAP and context and body["max_tokens"] not in caps - {context}:
            end = stream.CONTEXT
        replies.append((choice["message"], end))
        if got.cut:   # to the harness, a limit: it stops there
            reply = {**reply, "choices": [{**choice, "finish_reason": "length"}]}
        return reply
    return streamed


def _ended(rec, replies, last, mod, agent) -> str | None:
    """How a task of the harness ended (db.ENDED_BY); None when it is not known (a refused request, say)."""
    from .runner import ContextFull
    end = replies[-1][1] if replies else None
    if last:
        return stream.CONTEXT if isinstance(last[0], ContextFull) else None
    if end in (stream.LOOP, stream.TIME_LIMIT):
        return end
    if agent and rec["tokens"] >= mod.AGENT_TOKENS and ENDS.get(rec.get("stop")) != stream.MODEL:
        # h2h3 gives the last reply only what is left of them
        return stream.AGENT_LIMIT
    return ENDS.get(rec.get("stop"), end)


def _reasoning(replies) -> str | None:
    """The reasoning of every reply, each under its number when there are several."""
    from .runner import split_think
    texts = [split_think(m.get("content"), m.get("reasoning_content"))[1] for m, _ in replies]
    if len(texts) == 1:
        return texts[0]
    return "\n\n".join(f"--- reply {n} ---\n{t}" for n, t in enumerate(texts, 1) if t) or None


def _counted(post, eng, base):
    """h2h3's post, with its token counts (an /apply-template, then a /tokenize of the result) answered by the engine
    itself: an engine without those llama.cpp routes. The harness files stay as they are."""
    def counted(path, body, *a, **kw):
        if path.endswith("/apply-template"):
            return {"prompt": body["messages"]}   # the conversation, counted at /tokenize
        if path.endswith("/tokenize") and isinstance(body.get("content"), list):
            return {"tokens": [0] * eng.count_tokens(base, body["content"])}
        return post(path, body, *a, **kw)
    return counted


def stop_end(stop) -> int | str | None:
    """How a harness record says its task ended, for records without a watched request (the November imports):
    the HTTP status of a refused request ("http 400: ..."), "error" for a request error ("error: ..."), else None
    (the model's own end: finish, a limit)."""
    stop = str(stop or "")
    head, sep, _ = stop.partition(":")
    if sep and head.startswith("http ") and head[5:].isdigit():
        return int(head[5:])
    if sep and head == "error":
        return "error"
    return None


def _recall_source(mod):
    """The module holding a harness's long-document recall task: h2h2 itself, or h2h3's tasks3_misc."""
    src = mod if hasattr(mod, "LONG_KEY") else getattr(mod, "MI", None)
    return src if src is not None and hasattr(src, "LONG_KEY") else None


def answer_key(root: Path, tspec: dict) -> dict:
    """{ANSWERn: expected value} of a harness task ({} for tasks without answer lines)."""
    h = tspec["harness"]
    mod = _module(root, h["module"])
    task = {t["id"]: t for t in mod.all_tasks()}[h["task"]]
    src = _recall_source(mod)
    if task.get("cat") != "long" or src is None:
        return {}
    return {f"ANSWER{k}": v for k, v in src.LONG_KEY.items()}


def _structured(mod, spec: dict, task: dict) -> dict:
    """Answer-line grammar for the long-document recall tasks (the only harness tasks with ANSWERn lines)."""
    src = _recall_source(mod)
    if task.get("cat") != "long" or src is None:
        return {}
    from . import structured
    key = {f"ANSWER{k}": v for k, v in src.LONG_KEY.items()}
    return structured.fields(spec, structured.shape(src.long_doc(), key))
