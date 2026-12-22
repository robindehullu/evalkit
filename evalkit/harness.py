"""Tasks run by an external harness: the multi-turn agentic and large single-shot tasks of the November head-to-head
(harnesses/h2h/: h2h2.py and h2h3.py, the suites of the collection hard-tasks), run unchanged except for the patches noted
in harnesses/h2h/PATCHES.md.

task.yaml:
  harness: {module: h2h3, task: a_sql, files: [harnesses/h2h/*.py]}
  grader: {type: harness_cases}

The harness talks to the model itself (tool loop, workspace, hidden tests) and returns a record with per-case
results; the runner stores the record in sample.extra and the harness_cases grader scores it. The harness catches
the errors of its own requests and words them in the record's `stop`; run() also watches its requests, so the runner
learns which error ended the task (runner.answer_error) without reading that text.
Suite params: seed (rep 1), seed_step (added per rep; the harness used 100), harness_overrides (module settings,
e.g. {MAX_TOKENS: 64000}). The harness files set the reply budget that counts: h2h2 MAX_TOKENS (32768, or 64000
when hard-python-regex-json-tilings overrides it), h2h3 SINGLE_TOKENS 64000 for a single-shot reply and AGENT_REPLY 48000
for an agent reply. Suite max_tokens is part of the answer key; it is not passed into the harness.
Structured output (evalkit/structured.py): the long-document recall tasks get the answer-line grammar added to the
harness's tool-free requests, for every config that enforces it; the harness files themselves stay unchanged.
Requests and replies: the engine's adapter makes a chat request one its server takes (Engine.chat_request) and gives
the reply in llama.cpp's form, which the harness reads (Engine.common_reply).
Tool calls: a `path` that is no text gets the harness's own error for a bad path (_text_path), in its record too.
"""
import importlib
import sys
from pathlib import Path

from . import engines

_MODS = {}


def _module(root: Path, name: str):
    d = str(root / "harnesses" / "h2h")
    if d not in sys.path:
        sys.path.insert(0, d)
    if name not in _MODS:
        _MODS[name] = importlib.import_module(name)
    return _MODS[name]


def run(root: Path, srv, spec: dict, tspec: dict, params: dict, rep: int) -> tuple[dict, dict, object]:
    """(request, harness record, failure): failure is the runner.AnswerError of the harness's last request when that
    request failed (the task ended on it), else None."""
    from .runner import REQUEST_ERRORS, answer_error
    h = tspec["harness"]
    mod = _module(root, h["module"])
    managed = engines.of(spec).managed
    model = spec.get("served_model") or spec["name"]
    seed = params.get("seed", 0) + (rep - 1) * params.get("seed_step", 1)
    settings = dict(params.get("harness_overrides", {}))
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
        post = old["post"]
        if extra:   # the harness builds its own requests: add the grammar where it posts (tool-free requests only)
            post = _with_fields(post, extra)
        eng = engines.of(spec)
        post = _common(post, eng, spec)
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
        rec = mod.do_task(model, task, seed)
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


def _common(post, eng, spec):
    """The harness's post, with chat requests as the engine takes them and chat replies in the form the harness reads.
    h2h2 posts (body), always a chat; h2h3 posts (path, body), also to llama.cpp's token routes."""
    def common(*args, **kw):
        *path, body = args
        if path and not path[0].endswith("/chat/completions"):
            return post(*args, **kw)
        return eng.common_reply(post(*path, eng.chat_request(spec, body), **kw))
    return common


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


def _with_fields(post, extra: dict):
    def wrapped(*args, **kw):
        args = [({**a, **extra} if isinstance(a, dict) and "messages" in a and not a.get("tools") else a) for a in args]
        return post(*args, **kw)
    return wrapped
