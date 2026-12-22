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
    parallel: 1                             # requests at once (default 1), each with `context` tokens of its own
  args: [--expert-cache, auto, --prefill, 4096, --vram-reserve-mib, 512, --spec-min-p, 0.5]   # engine flags

Drafting (settings.drafter, `max_tokens` is --spec N): `mtp` drafts with the MTP layer in model.drafter (mtp_rt.py's
output); `lookup` names no drafter file, and the engine still drafts from the text it has seen (measured: 78 of 133
drafts accepted); `dflash2` uses the DFlash2 pack in model.drafter (Flash-Next only).

Strata takes its settings as a run config (JSON), which evalkit writes (launch_files): the engine's flags, its log
(`engine.log` beside the run config) and the switches below. Fixed, so a run is what its config says: no downloads
and no update check (STRATA_NO_ACQUIRE, STRATA_UPDATE_CHECK), no conversation cache sized from the free RAM at start
(STRATA_NO_AUTO_CONVERSATION_CACHE), no draft-cost table learned on this machine (draft_costs: false), no image URL
fetches or MCP children (--offline), one conversation at a time unless settings.parallel says more (--parallel), and
a request whose prompt and max_tokens do not fit is answered 400 as llama.cpp does instead of having its max_tokens
shortened (--no-fit-max-tokens). It answers no grammar (answer lines are `unenforced`), its server has no
llama.cpp-style /completion distributions (Engine.distributions, explore's KL check) and keeps its prompt cache
whatever a request asks (studies send a prompt it never saw).

It scores a text (evalkit/scoring.py) in an engine of its own, `strata --serve` with the config's flags plus
--short-read SHORT_READ, which writes the log p of every token its verify windows read, and its most likely tokens,
to the file STRATA_LOGPOS names (STRATA_LOGPOS_TOPK of them). A prompt with more than SHORT_READ new tokens goes
through the batched path and writes nothing, so each scored window is two requests (`GEN 1 <ids>` on stdin): its
prefix without the prefix's last token, which leaves that much in the prompt cache, then the prefix and the window,
whose new tokens the windows read. Its conversation cache is off (--conversation-cache-mib 0): it would restore the
longer prompt of the previous window, which the new one extends too, and a position would go unread. The batched path is therefore scored only as the context of what follows it.
"""
import copy
import json
import queue
import subprocess
import tempfile
import threading
import urllib.request
from pathlib import Path

from .. import server_args, specs
from .base import ARGS, ENV, PATH, Engine, Position, ScoreError, get_json, git_state, launch_name, run_json
from .qengine import anthropic

DRAFTERS = ("mtp", "lookup", "dflash2")
WITH_FILE = ("mtp", "dflash2")
KV = ("int8", "q4_0", "k8v4", "fp8", "fp16")
FIXED = {"STRATA_NO_ACQUIRE": "1", "STRATA_UPDATE_CHECK": "0", "STRATA_NO_AUTO_CONVERSATION_CACHE": "1"}
MAX_PARALLEL = 8   # its server's PARALLEL_MAX on one card
MODEL_FLAGS = {"native": "--native", "dense": "--native-dense-gguf", "ple": "--ple-gguf", "profile": "--expert-profile"}
ENGINE_LOG = "engine.log"
SHORT_READ = 500        # --short-read when scoring: a request reads at most this many new tokens through the windows
WINDOW = 448            # positions per scored request: with the prefix's last token, under SHORT_READ
REQUEST_TIMEOUT = 600   # s for one request while scoring
# Its tokenizer, built as its server builds it (terminal/serve/server.py): argv[1] the checkout's terminal/tools,
# argv[2] the pack's tokenizer directory; the texts as JSON on stdin, their ids as JSON on stdout
TOKENIZE = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import strata_tokenizer as ST
d = Path(sys.argv[2])
vocab = json.loads((d / "vocab.json").read_text(encoding="utf-8"))
tokens = [None] * len(vocab)
for t, i in vocab.items():
    tokens[i] = t
try:
    tcfg = json.loads((d / "tokenizer.json").read_text(encoding="utf-8"))
except (OSError, ValueError):
    tcfg = {}
tok = ST.Tokenizer(tokens, (d / "merges.txt").read_text(encoding="utf-8").split("\\n"),
                   json.loads((d / "token_type.json").read_text()), tcfg.get("pre") or "qwen35",
                   tcfg.get("special_ids") or None, normalizer=tcfg.get("normalizer"))
json.dump([tok.encode(text, parse_special=True) for text in json.load(sys.stdin)], sys.stdout)
"""


def _tree(role, path) -> list[tuple[str, str]]:
    """(role, path) of a file, or of every file in a directory (role/<path in it>)."""
    path = Path(path)
    if not path.is_dir():
        return [(role, str(path))]
    return [(f"{role}/{f.relative_to(path)}", str(f)) for f in sorted(path.rglob("*")) if f.is_file()]


class Strata(Engine):
    name = "strata"
    label = "Strata"
    studies = scores = True
    own_token_count = True
    env_prefixes = ("STRATA_",)
    fields = {
        "build": PATH, "python": PATH,
        "model": specs.Obj({"file": PATH, **{k: PATH for k in MODEL_FLAGS}, "drafter": PATH}, required=("file", "native")),
        "settings": specs.Obj({
            "context": specs.Int(min=1), "vision": specs.Enum("off"),
            "drafter": specs.Obj({"type": specs.Enum(*DRAFTERS), "max_tokens": specs.Int(min=1)},
                                 required=("type", "max_tokens")),
            "kv": specs.Enum(*KV), "parallel": specs.Int(min=1)}, required=("drafter",)),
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
        if s.get("parallel", 1) > MAX_PARALLEL:
            errs.append(f"{where}.settings.parallel: at most {MAX_PARALLEL}, is {s['parallel']}")
        return errs

    def settings(self, cfg):
        s = {k: v for k, v in (cfg.get("settings") or {}).items() if v is not None}
        s.pop("vision", None)   # only `off` is taken
        if s.get("parallel") == 1:
            del s["parallel"]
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
              "parallel": self.settings(cfg).get("parallel", 1), "sampling": {}, "draft_costs": False}
        if "load_timeout" in cfg:
            rc["engine_ready_s"] = cfg["load_timeout"]
        return json.dumps(rc) + "\n"

    def launch_files(self, cfg):
        text = self._run_config(cfg)
        return {launch_name("strata", ".json", text): text}

    def argv(self, cfg, host, port):
        (name, _), = self.launch_files(cfg).items()   # no --ready-file: it must be absolute, and /health says it
        return [self._python(cfg), str(self._server(cfg)), "--engine", "strata", "--config", name, "--offline",
                "--parallel", str(self.settings(cfg).get("parallel", 1)), "--no-fit-max-tokens",
                "--host", host, "--port", str(port)]

    def for_parallel(self, cfg, n, context):
        """Every slot is a session of its own with the whole --max-context."""
        if n > MAX_PARALLEL:
            return None
        cfg = copy.deepcopy(cfg)
        cfg["settings"].update(context=context, parallel=n)
        return cfg

    def healthy(self, reply):
        """Its port opens once the API is bound; `loaded` says the engine is up (it is never started --lazy)."""
        return super().healthy(reply) and reply.get("loaded") is True

    def served_context(self, base):
        return int(get_json(base + "/health")["max_context"])

    def served_parallel(self, base):
        """The slots the engine made (INFO batch_slots): as many as fit in VRAM, 1 when not two fit. `requested`
        beside it is only what was asked."""
        return int(get_json(base + "/v1/status")["concurrency"]["serving"])

    def tokenize(self, cfg, texts, base=None):
        tools = self._checkout(cfg) / "terminal" / "tools"
        return run_json([self._python(cfg), "-c", TOKENIZE, str(tools), str(Path(cfg["model"]["file"]) / "tokenizer")],
                        texts, REQUEST_TIMEOUT, "Strata's tokenizer")

    def logprobs(self, cfg, seqs, top, base=None, launch=None):
        with tempfile.TemporaryDirectory(prefix="strata-score-") as tmp:
            logpos = Path(tmp) / "logpos.tsv"
            env = {**self.env(cfg), "STRATA_LOGPOS": str(logpos), "STRATA_LOGPOS_TOPK": str(top)}
            argv = [str(cfg["build"]), "--serve", *self._engine_args(cfg), "--conversation-cache-mib", "0",
                    "--short-read", str(SHORT_READ)]
            with launch(argv, env, cwd=self._checkout(cfg), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                        bufsize=1) as proc:
                engine = _Engine(proc, cfg.get("load_timeout", 1200))
                out = []
                for ids, first, n in seqs:
                    rows = []
                    for a in range(first, first + n, WINDOW):
                        b = min(a + WINDOW, first + n)
                        if a > 1:
                            engine.gen(ids[: a - 1])   # the prompt cache holds this; the next request reads ids[a-1:b]
                        start = logpos.stat().st_size if logpos.exists() else 0
                        engine.gen(ids[:b])
                        logged = _logged(logpos, start)
                        for k in range(a, b):   # the row of position k - 1 scores the token at k
                            row = logged.get(k - 1)
                            if row is None or row[0] != ids[k]:
                                raise ScoreError(f"Strata logged no score for position {k} (window {a}-{b});"
                                                 f" see {proc.log}")
                            rows.append(Position(row[1], row[2]))
                    out.append(rows)
                engine.quit()
        return out

    def count_tokens(self, base, messages) -> int:
        """Tokens of a conversation as the model reads it: the chat template rendered and tokenized, nothing run."""
        body = json.dumps(anthropic(messages)).encode()
        req = urllib.request.Request(base + "/v1/messages/count_tokens", data=body,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=600) as f:
            return int(json.loads(f.read())["input_tokens"])


class _Engine:
    """A `strata --serve` engine started for scoring: its stdout read by a thread of its own, so every wait has a
    timeout."""

    def __init__(self, proc, load_timeout):
        self.proc, self.lines = proc, queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self.until(("READY",), load_timeout)

    def _read(self):
        for line in self.proc.stdout:
            self.lines.put(line.rstrip("\n"))
        self.lines.put(None)

    def until(self, kinds, timeout):
        while True:
            try:
                line = self.lines.get(timeout=timeout)
            except queue.Empty:
                raise ScoreError(f"Strata's engine said nothing of {'/'.join(kinds)} in {timeout} s;"
                                 f" see {self.proc.log}") from None
            if line is None:
                raise ScoreError(f"Strata's engine ended (exit {self.proc.wait()}); see {self.proc.log}")
            if line.split(" ", 1)[0] in kinds:
                return line

    def gen(self, ids):
        """One request: read ids, write one token."""
        self.proc.stdin.write("GEN 1 " + ",".join(map(str, ids)) + "\n")
        self.proc.stdin.flush()
        line = self.until(("DONE", "ERR"), REQUEST_TIMEOUT)
        fields = line.split()
        if fields[0] == "ERR" or len(fields) < 6 or fields[5] == "nonfinite":
            raise ScoreError(f"Strata's engine answered {line!r}; see {self.proc.log}")

    def quit(self):
        self.proc.stdin.write("QUIT\n")
        self.proc.stdin.flush()
        try:
            self.proc.wait(30)
        except subprocess.TimeoutExpired:   # stopped on the way out (runner.gpu_process)
            pass


def _logged(path: Path, start: int) -> dict:
    """{position: (the token after it, its log p, [(id, log p)] most likely)} of the STRATA_LOGPOS rows written after
    byte `start`: position, target, log p(target), argmax, log p(argmax), hit, log p(extra), log p(target without
    extra), then `id:logp` fields."""
    if not path.exists():
        return {}
    with open(path, "rb") as f:
        f.seek(start)
        text = f.read().decode()
    out = {}
    for line in text.splitlines():
        c = line.split("\t")
        out[int(c[0])] = (int(c[1]), float(c[2]), [(int(i), float(lp)) for i, lp in (x.split(":") for x in c[8:])])
    return out
