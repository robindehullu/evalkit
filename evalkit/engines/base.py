"""What evalkit asks of an engine. An adapter is an Engine subclass that overrides what differs.

A config yaml (configs.py shows the format) reaches an adapter with its paths expanded. The `settings` mean the same
for every engine, and the adapter translates them:
  context   tokens
  vision    gpu | cpu | off: where the vision projector (model.vision) runs
  drafter   {type, max_tokens}: speculative decoding; its file, when it has one, is model.drafter
  kv        the KV cache's precision, in the engine's own names; {k, v} when the two differ
`args` and `env` hold what only this engine knows. A setting that is left out is not passed: the engine's default.
"""
import hashlib
import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

from .. import specs

VISION = ("gpu", "cpu", "off")


class EngineFailed(RuntimeError):
    """The server answers, but says it cannot serve: waiting longer does not help."""


class Engine:
    name = ""                    # `engine:` in a config yaml
    label = ""                   # how tables show it, when the yaml's info.engine does not say
    managed = True               # evalkit starts and stops its server
    studies = False              # studies can change its settings (`evalkit explore`)
    answer_grammar = False       # takes a llama.cpp GBNF `grammar` field (evalkit/structured.py)
    distributions = False        # /tokenize and /completion give next-token distributions (explore's KL)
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

    def takes_images(self, cfg: dict) -> bool | None:
        """Whether its server gets a vision projector; None when evalkit cannot see that."""
        return None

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

    def server_key(self, cfg: dict) -> dict:
        """The keys of a config that decide which server it needs: configs that agree on them share one."""
        keys = ("engine", "build", "model", "settings", "args", "env", "port", *self.fields)
        return {k: cfg[k] for k in keys if k in cfg}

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

    def buffers(self, log) -> dict:
        """{what and where: MiB} the server's log says it allocated; {} when it does not say."""
        return {}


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
