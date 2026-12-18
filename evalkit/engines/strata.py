"""`engine: strata`: Strata's server (github.com/Niko1221/Strata, `terminal/serve/server.py --engine strata`), started
by evalkit from a source checkout. The server starts the C++ engine (`strata --serve`, shown as `strata-host`) as a
child, which keeps the MoE experts in RAM with a cache of them in VRAM.

  engine: strata
  build: ~/src/Strata/build-q4lite/strata   # the engine program; it lies in <checkout>/<build dir>/, and the
                                            # checkout's commit and the program's content are part of the setup
  python: ~/src/Strata/.venv/bin/python     # default: <checkout>/.venv/bin/python
  model:                                    # every file the engine reads, each hashed (a directory: every file in it)
    file: ~/models/strata/qwen4-35b-a3b-ud-iq4xs/pack            # --pack, made by Strata's iq_pack.py; its tokenizer/
    native: ~/models/strata/qwen4-35b-a3b-ud-iq4xs/trunk40.gguf  # --native
    dense: ~/models/strata/qwen4-35b-a3b-ud-iq4xs/trunk40.gguf   # --native-dense-gguf (Qwen4)
    ple: ~/models/Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf    # --ple-gguf
    profile: ~/src/Strata/terminal/data/qwen4_strp_ranks.bin     # --expert-profile
    drafter: ~/models/strata/qwen4-35b-a3b-mtp-rt                # --mtp (mtp) or --draft-model (dflash2)
  settings:
    context: 110592                         # --max-context
    vision: "off"                           # the picture reader is a program of its own, not built here
    drafter: {type: mtp, max_tokens: 3}     # always said: a native pack drafts even without a drafter file
    kv: int8                                # --kv
  args: [--expert-cache, auto, --prefill, 4096, --vram-reserve-mib, 512, --spec-min-p, 0.5]   # engine flags

Drafting (settings.drafter, `max_tokens` is --spec N): `mtp` drafts with the MTP layer in model.drafter (mtp_rt.py's
output); `lookup` names no drafter file, and the engine still drafts from the text it has seen (measured: 78 of 133
drafts accepted); `dflash2` uses the DFlash2 pack in model.drafter (Flash-Next only).

Strata takes its settings as a run config (JSON), which evalkit writes (launch_files): the engine's flags, its log
(`engine.log` beside the run config) and the switches below. Fixed, so a run is what its config says: no downloads and
no update check (STRATA_NO_ACQUIRE, STRATA_UPDATE_CHECK), no conversation cache sized from the free RAM at start
(STRATA_NO_AUTO_CONVERSATION_CACHE), no draft-cost table learned on this machine (draft_costs: false), no image URL
fetches or MCP children (--offline), one conversation at a time (--parallel 1), and a request whose prompt and
max_tokens do not fit is answered 400 as llama.cpp does instead of having its max_tokens shortened
(--no-fit-max-tokens). It answers no grammar (answer lines are `unenforced`), gives no next-token distributions and
keeps its prompt cache whatever a request asks (studies send a prompt it never saw).
"""
import json
import urllib.request
from pathlib import Path

from .. import server_args, specs
from .base import ARGS, ENV, PATH, Engine, git_state, launch_name
from .qengine import anthropic

DRAFTERS = ("mtp", "lookup", "dflash2")
WITH_FILE = ("mtp", "dflash2")
KV = ("int8", "q4_0", "k8v4", "fp8", "fp16")
FIXED = {"STRATA_NO_ACQUIRE": "1", "STRATA_UPDATE_CHECK": "0", "STRATA_NO_AUTO_CONVERSATION_CACHE": "1"}
SERVER_FLAGS = ["--offline", "--parallel", "1", "--no-fit-max-tokens"]   # no --ready-file: it must be absolute, and /health says it
MODEL_FLAGS = {"native": "--native", "dense": "--native-dense-gguf", "ple": "--ple-gguf", "profile": "--expert-profile"}
ENGINE_LOG = "engine.log"


def _tree(role, path) -> list[tuple[str, str]]:
    """(role, path) of a file, or of every file in a directory (role/<path in it>)."""
    path = Path(path)
    if not path.is_dir():
        return [(role, str(path))]
    return [(f"{role}/{f.relative_to(path)}", str(f)) for f in sorted(path.rglob("*")) if f.is_file()]


class Strata(Engine):
    name = "strata"
    label = "Strata"
    studies = True
    own_token_count = True
    env_prefixes = ("STRATA_",)
    fields = {
        "build": PATH, "python": PATH,
        "model": specs.Obj({"file": PATH, **{k: PATH for k in MODEL_FLAGS}, "drafter": PATH}, required=("file", "native")),
        "settings": specs.Obj({
            "context": specs.Int(min=1), "vision": specs.Enum("off"),
            "drafter": specs.Obj({"type": specs.Enum(*DRAFTERS), "max_tokens": specs.Int(min=1)},
                                 required=("type", "max_tokens")),
            "kv": specs.Enum(*KV)}, required=("drafter",)),
        "args": ARGS, "env": ENV, "port": specs.Int(min=1), "load_timeout": specs.Num(min=0, min_open=True)}
    required = ("build", "model", "settings")
    owned_args = {"--pack": "model.file", **{flag: f"model.{k}" for k, flag in MODEL_FLAGS.items()},
                  "--max-context": "settings.context", "--kv": "settings.kv", "--mtp": "model.drafter",
                  "--draft-model": "model.drafter", "--draft": "settings.drafter.type",
                  "--spec": "settings.drafter.max_tokens", "--vision": "settings.vision", "--serve": "evalkit",
                  "--host": "site.toml [server]", "--port": "port"}
    owned_env = {k: f"evalkit ({v})" for k, v in FIXED.items()}

    def check(self, cfg, where):
        s, model, args = cfg["settings"], cfg["model"], [str(a) for a in cfg.get("args") or []]
        errs = [f"{where}.args: {flag} is written as `{key}`" for flag, key in self.owned_args.items()
                if flag in args]   # Strata's own spellings: llama.cpp's aliases (server_args) are not its
        errs += [f"{where}.env.{k}: set by {key}" for k, key in self.owned_env.items() if k in (cfg.get("env") or {})]
        t = s["drafter"]["type"]
        if (t in WITH_FILE) != bool(model.get("drafter")):
            errs.append(f"{where}: the {', '.join(WITH_FILE)} drafters need their file in model.drafter, and only they"
                        f" take one ({t} {'has none' if t in WITH_FILE else 'has one'})")
        return errs

    def settings(self, cfg):
        s = {k: v for k, v in (cfg.get("settings") or {}).items() if v is not None}
        s.pop("vision", None)   # only `off` is taken
        return s

    def takes_images(self, cfg):
        return False

    def _checkout(self, cfg) -> Path:
        return Path(cfg["build"]).parent.parent

    def _python(self, cfg):
        return str(cfg.get("python") or self._checkout(cfg) / ".venv" / "bin" / "python")

    def _server(self, cfg) -> Path:
        return self._checkout(cfg) / "terminal" / "serve" / "server.py"

    def files(self, cfg):
        """Every file of the pack, the model files it names, the drafter when one is used, and the engine program."""
        model = cfg["model"]
        if not Path(model["file"]).is_dir():
            raise FileNotFoundError(f"{model['file']}: a Strata pack is a directory (iq_pack.py --out)")
        out = _tree("model", model["file"])
        out += [(k, str(model[k])) for k in MODEL_FLAGS if model.get(k)]
        if model.get("drafter") and cfg["settings"]["drafter"]["type"] in WITH_FILE:
            out += _tree("drafter", model["drafter"])
        return out + [("library/strata", str(cfg["build"]))]

    def build(self, cfg):
        git = git_state(self._server(cfg))
        return {k: git[k] for k in ("commit", "dirty") if k in git}

    def program(self, cfg):
        checkout = self._checkout(cfg)
        return [str(self._server(cfg)), str(cfg["build"]), str(checkout / ".git" / "logs" / "HEAD"), self._python(cfg)]

    def own(self, cfg):
        return {"args": server_args.normal(cfg.get("args") or [])}

    def env(self, cfg):
        return {**super().env(cfg), **FIXED}

    def _engine_args(self, cfg) -> list[str]:
        s, model = self.settings(cfg), cfg["model"]
        a = ["--pack", str(model["file"])]
        for k, flag in MODEL_FLAGS.items():
            a += [flag, str(model[k])] if model.get(k) else []
        if "context" in s:
            a += ["--max-context", str(s["context"])]
        if "kv" in s:
            a += ["--kv", s["kv"]]
        d = s["drafter"]
        if d["type"] == "mtp":
            a += ["--mtp", str(model["drafter"])]
        elif d["type"] == "dflash2":
            a += ["--draft", "dflash2", "--draft-model", str(model["drafter"])]
        a += ["--spec", str(d["max_tokens"])]
        return [*a, *map(str, cfg.get("args") or [])]

    def _run_config(self, cfg) -> str:
        """Strata's run config (JSON). `engine_ready_s`, how long the engine may load, is load_timeout: no part of the
        setup, as the rest of what this machine needs is not."""
        rc = {"exe": str(cfg["build"]), "args": self._engine_args(cfg), "cwd": str(self._checkout(cfg)),
              "tokenizer": str(Path(cfg["model"]["file"]) / "tokenizer"), "model_name": cfg["name"], "log": ENGINE_LOG,
              "parallel": 1, "sampling": {}, "draft_costs": False}
        if "load_timeout" in cfg:
            rc["engine_ready_s"] = cfg["load_timeout"]
        return json.dumps(rc) + "\n"

    def launch_files(self, cfg):
        text = self._run_config(cfg)
        return {launch_name("strata", ".json", text): text}

    def argv(self, cfg, host, port):
        (name, _), = self.launch_files(cfg).items()
        return [self._python(cfg), str(self._server(cfg)), "--engine", "strata", "--config", name, *SERVER_FLAGS,
                "--host", host, "--port", str(port)]

    def healthy(self, reply):
        """Its port opens once the API is bound; `loaded` says the engine is up (it is never started --lazy)."""
        return super().healthy(reply) and reply.get("loaded") is True

    def served_context(self, base):
        with urllib.request.urlopen(base + "/health", timeout=10) as f:
            return int(json.loads(f.read())["max_context"])

    def count_tokens(self, base, messages) -> int:
        """Tokens of a conversation as the model reads it: the chat template rendered and tokenized, nothing run."""
        body = json.dumps(anthropic(messages)).encode()
        req = urllib.request.Request(base + "/v1/messages/count_tokens", data=body,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=600) as f:
            return int(json.loads(f.read())["input_tokens"])
