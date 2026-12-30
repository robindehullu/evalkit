"""What evalkit asks of an engine. An adapter is an Engine subclass that overrides what differs.

A config yaml (configs.py shows the format) reaches an adapter with its paths expanded. The `settings` mean the same
for every engine, and the adapter translates them:
  context   tokens
  vision    gpu | cpu | off: where the vision projector (model.vision) runs
  drafter   {type, max_tokens}: speculative decoding; its file, when it has one, is model.drafter
  kv        the KV cache's precision, in the engine's own names; {k, v} when the two differ
  parallel  requests at once, for an engine that needs it said here (for_parallel sets it, and `context` with it)
One engine can have a setting of its own (vllm.py's kv_size).
`args` and `env` hold what only this engine knows. A setting that is left out is not passed: the engine's default.
"""
import hashlib
import http.client
import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import NamedTuple

from .. import specs

VISION = ("gpu", "cpu", "off")


class EngineFailed(RuntimeError):
    """The server answers, but says it cannot serve: waiting longer does not help."""


class ScoreError(RuntimeError):
    """Scoring a text failed: the scoring program or server failed, or a position was left out (never skipped)."""


class Position(NamedTuple):
    """One scored position (Engine.logprobs)."""
    lp: float    # natural log of the probability of the text's real next token
    top: list    # [(id, log p)] of the most likely tokens


class Engine:
    name = ""                    # `engine:` in a config yaml
    label = ""                   # how tables show it, when the yaml's info.engine does not say
    managed = True               # evalkit starts and stops its server
    studies = False              # studies can change its settings (`evalkit explore`)
    distributions = False        # /tokenize and /completion give next-token distributions (explore's KL)
    scores = False               # scores a text: tokenize and logprobs (evalkit/scoring.py)
    score_positions = "many"     # which positions of the text it scores (explore/text/*/text.yaml): few | many
    scores_on_server = False     # scores on its running server (logprobs' base), not in a program of its own
    cache_control = False        # a request with `cache_prompt: false` is computed from its first token
    own_token_count = False      # counts tokens itself (count_tokens), without llama.cpp's /apply-template, /tokenize
    fit_tool = False             # llama-fit-params says how much GPU memory a setup needs (explore_plan.survey)
    env_prefixes: tuple = ()     # variables the server reads as settings: only the config's own reach it
    fields: dict = {}            # config keys of its own -> schema node
    required: tuple = ()
    owned_args: dict = {}        # argument -> what to write instead: arguments evalkit sets itself

    # ---------- the config ----------

    def check(self, cfg: dict, where: str) -> list[str]:
        """Problems the schema cannot see, as messages; [] when there are none."""
        return []

    def settings(self, cfg: dict) -> dict:
        """The settings as they count: defaults that evalkit fills in, and nothing that has no effect."""
        return dict(cfg.get("settings") or {})

    def position_setup(self, cfg: dict) -> dict:
        """What else than the settings `kv` and `context` changes how the model sees positions (rope scaling, say).
        A study runs the long-context recall task on a candidate whose position setup differs from its reference's,
        because a score on ordinary text misses that damage (evalkit/explore.py)."""
        return {}

    def takes_images(self, cfg: dict) -> bool | None:
        """Whether its server gets a vision projector; None when evalkit cannot see that."""
        return None

    def thinks(self, cfg: dict) -> bool | None:
        """False when the config switches the model's thinking off; None when it does not say. Here: the chat template's
        own switch, which every request carries. An engine with a switch on its server adds it."""
        kwargs = (cfg.get("request_extra") or {}).get("chat_template_kwargs") or {}
        return False if kwargs.get("enable_thinking") is False else None

    # ---------- identity ----------

    def files(self, cfg: dict) -> list[tuple[str, str]]:
        """(role, path) of every file whose content is part of the setup."""
        return []

    def build(self, cfg: dict) -> dict:
        """Which build runs, as part of the setup: version, commit, dirty ..."""
        return {}

    def program(self, cfg: dict) -> list[str]:
        """Files outside the repo that `build` depends on: a change of one makes a sync due."""
        return []

    def own(self, cfg: dict) -> dict:
        """The rest of the setup, for keys only this engine has."""
        return {}

    def argv(self, cfg: dict, host: str, port: int) -> list[str]:
        raise NotImplementedError

    def env(self, cfg: dict) -> dict:
        """The variables its server gets on top of evalkit's own."""
        return {k: str(v) for k, v in (cfg.get("env") or {}).items()}

    def launch_env(self, cfg: dict) -> dict:
        """The variables its server is started with: `env`, and what is no part of the setup (a path)."""
        return self.env(cfg)

    def launch_files(self, cfg: dict) -> dict[str, str]:
        """Files its server is started with, {name: text}, for an engine that takes its settings as a file. They are
        no part of the setup (derived from the config, like argv). runner.Server writes them into a directory of their
        own beside the server's log and starts the server there, so argv names each by its bare name, which
        `launch_name` gives: a kept server is taken over only with the same argv, so the name carries the content."""
        return {}

    def count_tokens(self, base: str, messages: list) -> int:
        """The tokens of a conversation, with the chat template applied (own_token_count engines)."""
        raise NotImplementedError

    # ---------- scoring a text (evalkit/scoring.py) ----------

    def tokenize(self, cfg: dict, texts: list[str], base: str | None = None) -> list[list[int]]:
        """Each text's token ids, by the model's own tokenizer: nothing added in front, and a special token written
        out (<|im_start|>) is that token. base: the running server, for an engine that tokenizes there."""
        raise NotImplementedError

    def prefix_by_tokens(self, cfg: dict, text: str, n: int, base: str | None = None) -> str:
        """The longest prefix of `text` that is at most `n` tokens, by this engine's tokenizer."""
        if n <= 0 or not text:
            return ""
        if len(self.tokenize(cfg, [text], base)[0]) <= n:
            return text
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if len(self.tokenize(cfg, [text[:mid]], base)[0]) <= n:
                lo = mid
            else:
                hi = mid - 1
        return text[:lo]

    def logprobs(self, cfg: dict, seqs: list, top: int, base: str | None = None, launch=None) -> list[list[Position]]:
        """For each (ids, first, n) of seqs, at the context lengths k = first ... first + n - 1: the log probability
        of the real next token ids[k] and of at least the `top` most likely tokens, one Position per k. Every position
        or ScoreError: one left out is an error. base: the running server, for an engine that scores there;
        launch(argv, env, cwd=None, **popen): how a program of its own is started (runner.gpu_process, bound to a name
        and a log directory: a context manager that yields the Popen and stops the program on the way out)."""
        raise NotImplementedError

    # ---------- several requests at once ----------

    def for_parallel(self, cfg: dict, n: int, context: int) -> dict | None:
        """The config yaml `cfg`, changed so that its server answers `n` requests at once, each with up to `context`
        tokens (prompt and reply); None when this engine cannot. A changed copy: `cfg` stays as it is. The result is
        a config like any other (check, configs.resolve). Its `settings.context` is what this engine needs for that,
        which can be the total of all requests, so read the context of one request from `context`, not from there."""
        return None

    def server_key(self, cfg: dict) -> dict:
        """The keys of a config that decide which server it needs: configs that agree on them share one."""
        keys = ("engine", "build", "model", "settings", "args", "env", "port", *self.fields)
        return {k: cfg[k] for k in keys if k in cfg}

    # ---------- requests and replies ----------

    # What makes a chat request a streamed one (evalkit/stream.py). An engine that can tell its token counts while it
    # writes asks for them: a reply that evalkit cuts never gets to the figures at its end.
    stream_fields: dict = {"stream": True, "stream_options": {"include_usage": True}}

    def count_text(self, base: str, text: str) -> int | None:
        """The tokens of a text the model wrote, by the running server; None when it cannot say."""
        if not self.own_token_count:
            return None
        def count(t):
            return self.count_tokens(base, [{"role": "user", "content": t}])
        try:
            return max(count("x\n" + text) - count("x\n"), 0)
        except (OSError, http.client.HTTPException, ValueError):   # only a measurement: the answer stands without it
            return None

    def grammar_fields(self, grammar: str) -> dict:
        """The request fields that make the reply follow a llama.cpp GBNF grammar; {} when the engine enforces none
        (evalkit/structured.py)."""
        return {}

    def chat_request(self, spec: dict, body: dict) -> dict:
        """The chat request `body` as this engine takes it, for a server of the setup `spec`: an engine that refuses a
        max_tokens above its context gets the context. An override returns a changed copy and never changes `body`."""
        return body

    def common_reply(self, reply: dict) -> dict:
        """A chat reply in the form evalkit and the harnesses read, llama.cpp's: the reasoning in
        `choices[0].message.reasoning_content`, and `timings` with prompt_n, prompt_ms, prompt_per_second, predicted_n,
        predicted_ms, predicted_per_second, draft_n and draft_n_accepted (a figure the engine does not give is left
        out). `reply` is whatever JSON came with HTTP 200, so parts can be missing: leave alone what is not there.
        An override returns a changed copy and never changes `reply`, which is stored as it came (sample.response)."""
        return reply

    # ---------- the running server ----------

    def ready(self, base: str) -> bool:
        """Is the model loaded? False while it loads (or nothing listens yet); EngineFailed when it never will be."""
        try:
            with urllib.request.urlopen(base + "/health", timeout=5) as f:
                return self.healthy(json.loads(f.read()))
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def healthy(self, reply: dict) -> bool:
        return isinstance(reply, dict) and reply.get("status") == "ok"

    def served_context(self, base: str) -> int | None:
        """The context the running server gives one conversation, when the engine may settle for less than the
        config asks; None: not checked."""
        return None

    def served_parallel(self, base: str) -> int | None:
        """How many requests the running server answers at once; more wait in its queue. It can be fewer than the config
        asks for (for_parallel), so ask before timing several at once. None when the server does not say."""
        return None

    def buffers(self, log) -> dict:
        """{what and where: MiB} the server's log says it allocated; {} when it does not say."""
        return {}


def get_json(url: str):
    """The JSON a running server gives at `url`."""
    with urllib.request.urlopen(url, timeout=10) as f:
        return json.loads(f.read())


def post_json(url: str, body: dict, timeout: float):
    """POST body, the JSON reply; a failed request or an unreadable reply raises ScoreError."""
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as f:
            return json.loads(f.read())
    except (OSError, http.client.HTTPException, ValueError) as e:
        raise ScoreError(f"{url}: {type(e).__name__}: {e}") from e


def run_json(argv: list[str], data, timeout: float, what: str):
    """Run a program with `data` as JSON on stdin; its JSON on stdout. A failure raises ScoreError."""
    try:
        r = subprocess.run(argv, input=json.dumps(data), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ScoreError(f"{what}: {type(e).__name__}: {e}") from e
    if r.returncode:
        raise ScoreError(f"{what} exited with {r.returncode}: {r.stderr.strip()[-2000:]}")
    try:
        return json.loads(r.stdout)
    except ValueError as e:
        raise ScoreError(f"{what} wrote no JSON: {r.stdout[:200]!r}") from e


def launch_name(stem: str, suffix: str, text: str) -> str:
    """The name of a launch file: its stem and the start of its content's hash (Engine.launch_files)."""
    return f"{stem}-{hashlib.sha256(text.encode()).hexdigest()[:12]}{suffix}"


def git_state(path) -> dict:
    """{source, commit, dirty} of the git checkout a file lies in; {} outside one."""
    for parent in Path(path).resolve().parents:
        if (parent / ".git").exists():
            r = subprocess.run(["git", "-C", str(parent), "rev-parse", "HEAD"], capture_output=True, text=True)
            d = subprocess.run(["git", "-C", str(parent), "status", "--porcelain", "--untracked-files=no"],
                               capture_output=True, text=True)
            return {"source": str(parent), "commit": r.stdout.strip(), "dirty": bool(d.stdout.strip())}
    return {}


PATH = specs.Str()
ARGS = specs.List(specs.Either(specs.Str(nonempty=False), specs.Num(), expected="text or a number"))
ENV = specs.Map(specs.Either(specs.Str(nonempty=False), specs.Num(), expected="text or a number (quote yes/no)"))
