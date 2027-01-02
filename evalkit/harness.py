"""Tasks that a harness runs: what the model does, with which tools, and how the result is graded per case.

A harness is a folder harnesses/<name>/ with
  harness.yaml   description, settings (every option with its default) and files (the shared code it uses)
  harness.py     run(chat, folder, prompt, settings) -> record; answer_key(folder) when its tasks have ANSWERn lines
and a task names it, with the settings it changes:
  harness: {name: project_agent, settings: {compact: true}}
  grader: {type: harness_cases}
What the task is about (its files, hidden tests, right answers) is in the task's own folder; each harness.py says which
files it reads. `files` gives what a task version holds besides that folder, so changing a harness makes new versions of
the tasks that use it and of no others. harnesses/shared/ holds code that several harnesses use.

A record is what the harness knows of the work: results ([name, passed, message] per case) for the harness_cases grader,
or content for a grader that reads the answer; stop (how it ended, ENDS), tokens, gen_s, prompt_tokens, prompt_s, turns.
The runner stores it in sample.extra. It catches the errors of its own requests and words them in `stop`; Chat.failure
tells the runner which error ended the task (runner.answer_error) without reading that text.

Suite params: seed (rep 1), seed_step (added per rep), harness_overrides (settings that win from the task's).
Reply limits: a reply may fill the config's context unless the setting reply_tokens says less. Suite max_tokens is not
passed into the harness. An agent has no limit on its turns or total tokens: it is cut when it makes the same tool calls
again and again (Chat.repeats_calls).
Every request carries the config's sampling and request_extra, as a plain task's does (configs.request_fields).
Requests and replies go through Chat, so a harness knows no engines: the engine's adapter makes a request one its server
takes (Engine.chat_request) and gives the reply in llama.cpp's form (Engine.common_reply). Replies are read as they are
written (evalkit/stream.py): one that loops is cut, and the whole task ends at stream.TIME_LIMIT_S. The harness reads a
cut reply as one that hit its token limit; the record's `ended_by` says what it was, and `reasoning` has the reasoning
of every reply.
Structured output (evalkit/structured.py): a harness with an answer key gets the answer-line grammar added to its
tool-free requests, for every config that enforces it."""
import hashlib
import importlib
import json
import sys
import time
import types
from pathlib import Path

import yaml

from . import configs, engines, specs, stream
from .paths import PACKAGE

# The words a harness record's `stop` can have for an end that says it all -> how the answer ended (db.ENDED_BY). The
# others ("length", "reply hit token limit") are a reply's end, and that reply tells which limit it was.
ENDS = {"stop": stream.MODEL, "finish": stream.MODEL, "stopped without finish": stream.MODEL,
        "time limit": stream.TIME_LIMIT, "repeated calls": stream.LOOP,
        "turn limit": stream.AGENT_LIMIT, "token limit": stream.AGENT_LIMIT,   # in older records only
        "context full": stream.CONTEXT}
CONTEXT = 65536   # the context a harness works with when the config's is not known
SHARED = "shared"   # the folder of harnesses/ that is no harness


# ---------- the harnesses there are ----------

def names(root: Path) -> list[str]:
    return sorted(p.parent.name for p in (root / "harnesses").glob("*/harness.yaml"))


def load(root: Path, name: str) -> dict:
    """A harness's harness.yaml, checked: description, files, settings. specs.SpecError says what is wrong with it."""
    path = root / "harnesses" / name / "harness.yaml"
    if not path.is_file():
        specs.raise_if([f"harness {name!r}: no harnesses/{name}/harness.yaml; there are: {', '.join(names(root))}"])
    spec = yaml.safe_load(path.read_text())
    specs.raise_if(specs.check_harness(spec, f"harness {name}"))
    return {"files": [], "data": {}, **spec}


def settings(root: Path, hspec: dict, overrides: dict | None = None) -> dict:
    """Every setting of a task's harness (task.yaml `harness`): its defaults, the task's own, then `overrides`."""
    known = load(root, hspec["name"])["settings"]
    given = {**hspec.get("settings", {}), **(overrides or {})}
    unknown = sorted(set(given) - set(known))
    if unknown:
        specs.raise_if([f"harness {hspec['name']}: no setting {', '.join(unknown)}; it has {', '.join(known)}"])
    return {**known, **given}


def files(root: Path, hspec: dict) -> dict:
    """{"harness:<path>": text} of what a task's version holds of its harness: the files of its folder and the shared
    ones it names. evalkit's own files are those of the code that runs, which need not be the root's. Of a data folder
    (harness.yaml `data`: {setting: folder}, for the names the setting lists) it holds the hash, not the text."""
    spec, folder = load(root, hspec["name"]), root / "harnesses" / hspec["name"]
    data = {root / d for d in spec["data"].values()}
    own = [p for p in sorted(folder.rglob("*")) if p.is_file() and "__pycache__" not in p.parts
           and not any(d in p.parents for d in data)]
    out = {"harness:" + str(p.relative_to(root)): p.read_text() for p in own}
    for name in spec["files"]:
        at = PACKAGE.parent if name.startswith("evalkit/") else root
        out["harness:" + name] = (at / name).read_text()
    chosen = settings(root, hspec)
    for key, where in spec["data"].items():
        for name in chosen[key]:
            out[f"harness:{where}/{name}"] = "sha256:" + folder_hash(root / where / name)
    return out


def folder_hash(folder: Path) -> str:
    """A hash of every file in a folder, by name and content."""
    found = [p for p in sorted(folder.rglob("*")) if p.is_file()]
    if not found:
        specs.raise_if([f"no files in {folder}"])
    h = hashlib.sha256()
    for p in found:
        h.update(f"{p.relative_to(folder)}\0{hashlib.sha256(p.read_bytes()).hexdigest()}\n".encode())
    return h.hexdigest()


def module(root: Path, name: str):
    """harnesses/<name>/harness.py of this root. Its relative imports (..shared) stay within the same root."""
    folder = (root / "harnesses").resolve()
    package = "evalkit_harnesses_" + hashlib.sha256(str(folder).encode()).hexdigest()[:8]
    if package not in sys.modules:
        sys.modules[package] = types.ModuleType(package)
        sys.modules[package].__path__ = [str(folder)]
    return importlib.import_module(f"{package}.{name}.harness")


def task_folder(root: Path, tspec: dict) -> Path:
    return root / "tasks" / Path(*tspec["id"].split(".", 1))


def answer_key(root: Path, tspec: dict) -> dict:
    """{ANSWERn: expected value} of a harness task ({} for tasks without answer lines)."""
    mod = module(root, tspec["harness"]["name"])
    return mod.answer_key(task_folder(root, tspec)) if hasattr(mod, "answer_key") else {}


# ---------- a task ----------

class Chat:
    """The model, as a harness sees it: one config's server, for one answer.
    context: how many tokens a request and its reply may have together."""

    def __init__(self, srv, spec: dict, seed: int, context: int | None, cap: int | None = None, extra: dict | None = None):
        """cap: the reply_tokens the task or suite set. extra: request fields for the tool-free requests."""
        self.srv, self.spec, self.seed, self.cap, self.extra = srv, spec, seed, cap, extra or {}
        self.engine, self.known_context = engines.of(spec), context
        self.context = context or CONTEXT
        self.model = spec.get("served_model") or spec["name"]
        self.deadline = time.monotonic() + stream.TIME_LIMIT_S
        self.replies = []      # (message, how it ended) of each
        self.failure = None    # the runner.AnswerError of the last request, None once a request succeeds

    def last_text(self) -> str:
        """The text of the last reply, without its reasoning."""
        from .runner import split_think
        if not self.replies:
            return ""
        message = self.replies[-1][0]
        return split_think(message.get("content"), message.get("reasoning_content"))[0] or ""

    def expired(self) -> bool:
        return time.monotonic() > self.deadline

    def repeats_calls(self) -> bool:
        """The model keeps making the same tool calls."""
        return stream.repeats_calls([message for message, _ in self.replies])

    def ask(self, messages: list, max_tokens: int, seed_step=0, cache_prompt=True, tools: list | None = None) -> dict:
        """The reply to these messages, in llama.cpp's form. Raises what the request raised (runner.REQUEST_ERRORS)."""
        from .runner import REQUEST_ERRORS, answer_error
        body = {**configs.request_fields(self.spec),   # the harness's own fields win over the config's
                "model": self.model, "messages": messages, "max_tokens": max_tokens, "seed": self.seed + seed_step,
                "cache_prompt": cache_prompt, **({"tools": tools} if tools else {})}
        body = self.engine.chat_request(self.spec, body)
        if not tools:
            body = {**body, **self.extra}
        try:
            reply = self._read(body)
        except REQUEST_ERRORS as e:
            err = answer_error(e)
            if err is not None:
                self.failure = err
            raise
        self.failure = None
        return reply

    def _read(self, body: dict) -> dict:
        got = stream.ask(self.srv.url, {**body, **self.engine.stream_fields}, self.deadline, worked=bool(self.replies))
        reply = stream.timed(self.engine, self.srv.base, self.engine.common_reply(got.reply), got)
        choice, usage, times = reply["choices"][0], reply.get("usage") or {}, reply.get("timings") or {}
        end = got.cut or stream.ended_by(
            choice.get("finish_reason"), times.get("predicted_n", usage.get("completion_tokens")), body.get("max_tokens"),
            usage.get("prompt_tokens", times.get("prompt_n")), self.known_context)
        # a reply that fills the room the harness counted for it filled the context, not a cap
        if end == stream.TOKEN_CAP and self.known_context and body["max_tokens"] != self.cap:
            end = stream.CONTEXT
        self.replies.append((choice["message"], end))
        if got.cut:   # to the harness, a limit: it stops there
            return {**reply, "choices": [{**choice, "finish_reason": "length"}]}
        return reply

    def count_tokens(self, messages: list) -> int:
        """The size of these messages as the server's own template and tokenizer see them; a cautious estimate when it
        can't say."""
        from .runner import REQUEST_ERRORS, _post
        try:
            if self.engine.own_token_count:
                return self.engine.count_tokens(self.srv.base, messages)
            at = self.srv.base + ("" if self.engine.managed else f"/upstream/{self.model}")   # llama-swap's path
            prompt = _post(f"{at}/apply-template", {"messages": messages}, 600)["prompt"]
            return len(_post(f"{at}/tokenize", {"content": prompt}, 600)["tokens"])
        except (*REQUEST_ERRORS, KeyError, TypeError, ValueError):
            return int(sum(len(json.dumps(m)) for m in messages) / 2.5)


def run(root: Path, srv, spec: dict, tspec: dict, params: dict, rep: int,
        context: int | None = None) -> tuple[dict, dict, object]:
    """(request, harness record, failure): failure is the runner.AnswerError of the harness's last request when that
    request failed (the task ended on it), else None. context: the config's (support.context), else the setup's own;
    when neither is known, CONTEXT."""
    from . import structured, tasks
    from .runner import REQUEST_ERRORS
    hspec, folder = tspec["harness"], task_folder(root, tspec)
    chosen = settings(root, hspec, params.get("harness_overrides"))
    context = context or (spec.get("settings") or {}).get("context")
    seed = params.get("seed", 0) + (rep - 1) * params.get("seed_step", 1)
    prompt = tasks.render_prompt(tspec, lambda name: (folder / name).read_text()).removesuffix("\n")
    key = answer_key(root, tspec)
    extra = structured.fields(spec, structured.shape(prompt, key)) if key else {}
    chat = Chat(srv, spec, seed, context, chosen.get("reply_tokens"), extra)
    try:
        rec = module(root, hspec["name"]).run(chat, folder, prompt, chosen)
    except REQUEST_ERRORS as e:   # a harness with a single reply does not catch the error of its request
        if chat.failure and chat.failure is not e:
            raise chat.failure from e
        raise
    rec["ended_by"] = _ended(rec, chat)
    rec["reasoning"] = _reasoning(chat.replies)
    request = {"harness": hspec["name"], "task": tspec["id"], "model": chat.model, "seed": seed,
               "settings": {**chosen, "context": chat.context}}
    if extra:
        request["request_extra"] = extra
    return request, rec, chat.failure


def _ended(rec: dict, chat: Chat) -> str | None:
    """How a harness task ended (db.ENDED_BY); None when it is not known (a refused request, say)."""
    from .runner import ContextFull
    end = chat.replies[-1][1] if chat.replies else None
    if chat.failure:
        return stream.CONTEXT if isinstance(chat.failure, ContextFull) else None
    if end in (stream.LOOP, stream.TIME_LIMIT):
        return end
    return ENDS.get(rec.get("stop"), end)


def _reasoning(replies) -> str | None:
    """The reasoning of every reply, each under its number when there are several."""
    from .runner import split_think
    texts = [split_think(m.get("content"), m.get("reasoning_content"))[1] for m, _ in replies]
    if len(texts) == 1:
        return texts[0]
    return "\n\n".join(f"--- reply {n} ---\n{t}" for n, t in enumerate(texts, 1) if t) or None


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
