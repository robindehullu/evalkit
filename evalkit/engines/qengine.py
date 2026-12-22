"""`engine: qengine`: QEngine's server (github.com/bpx03/QEngine, `server/app.py`), started by evalkit from a source
checkout built with cmake (`build/libq*.so`) and its own Python environment.

  engine: qengine
  build: ~/src/QEngine                 # the checkout: its commit, and the libraries it built, are part of the setup
  python: ~/src/QEngine/.venv/bin/python   # default: <build>/.venv/bin/python
  model:
    file: ~/models/Qwen4-35B-A3B-KF4-DenseINT8-QEngine   # the checkpoint directory
    drafter: ~/models/Qwen4-35B-A3B-DFlash2/model.safetensors   # settings.drafter type dflash2 only
  settings:
    context: 110592
    vision: gpu                        # gpu | off: the vision tower of the checkpoint
    drafter: {type: dflash2}           # dflash2 (with model.drafter) or mtp (the checkpoint's own head; max_tokens)
    kv: fp8                            # fp8 | q4
    parallel: 1                        # conversations at once (default 1); they share the `context` tokens
  args: [--empty-retry, 0, --loop-guard-tokens, 0, --loop-guard-turns, 0, --presence-penalty, 0]   # they change answers: say them

What the engine would otherwise decide by itself is fixed here, so a run is what its config says: one card (the first
visible one; `env: {CUDA_VISIBLE_DEVICES: …}` picks it), one conversation at a time unless settings.parallel says more
(FLASH_MAX_SEQS), no downloads (QE_FETCH_ASSETS=0), the drafter named or switched off, no monitoring port and no log
file of its own (evalkit keeps the log). It answers no grammar (answer lines are `unenforced`), its server has no
llama.cpp-style /completion distributions (Engine.distributions, explore's KL check) and keeps its prompt cache
whatever a request asks (studies send a prompt it never saw).

It scores a text (evalkit/scoring.py) with its own program, `build/flash_run_q35` (Qwen4 checkpoints), with FLASH_TF
and the config's variables (FLASH_KV_BITS, the drafter's): every sequence is prefilled, then its scored positions run
as decode forwards, and each one's log-softmax over the whole vocabulary goes to FLASH_TF_OUT. That is a named pipe
here, read while it is written by qengine_rows.py (with the config's Python), which keeps the real next token and the
most likely ones: about 1 MB a position never reaches a disk.
"""
import copy
import json
import os
import subprocess
import tempfile
import urllib.request
from pathlib import Path

from .. import paths, server_args, specs
from .base import ARGS, ENV, PATH, EngineFailed, Engine, Position, ScoreError, get_json, git_state, run_json

DRAFTERS = ("dflash2", "mtp")
KV = {"fp8": "8", "q4": "4"}                     # settings.kv -> FLASH_KV_BITS
FIXED = {"QE_FETCH_ASSETS": "0"}
MAX_PARALLEL = 32   # the engine's kMaxSlots: a higher FLASH_MAX_SEQS counts as 32
# What changes answers and has a server default evalkit does not record: the guards, and the presence penalty of a
# sampled request that sends none (the model card's per mode: 1.5 without thinking, where llama.cpp takes 0)
STATED = ("--empty-retry", "--loop-guard-tokens", "--loop-guard-turns", "--presence-penalty")
CHECKPOINT = (".safetensors", ".json", ".jinja", ".txt", ".model", ".bin")   # what of a checkpoint directory is hashed
SCORER = "flash_run_q35"   # in <build>/build
ROWS = paths.PACKAGE / "engines" / "qengine_rows.py"
SCORE_TIMEOUT = 1800       # s for loading and scoring
ROWS_TIMEOUT = 120         # s for the reader to finish after flash_run_q35 has
TF_BATCH = "2048"          # FLASH_TF_BATCH: rows per prefill batch
# Its tokenizer: argv[1] the checkpoint's tokenizer.json; the texts as JSON on stdin, their ids as JSON on stdout
TOKENIZE = ("import json, sys; from tokenizers import Tokenizer; t = Tokenizer.from_file(sys.argv[1]); "
            "json.dump([t.encode(x, add_special_tokens=False).ids for x in json.load(sys.stdin)], sys.stdout)")


class QEngine(Engine):
    name = "qengine"
    label = "QEngine"
    studies = scores = True
    env_prefixes = ("QE_", "FLASH_")
    own_token_count = True
    fields = {
        "build": PATH, "python": PATH,
        "model": specs.Obj({"file": PATH, "drafter": PATH}, required=("file",)),
        "settings": specs.Obj({
            "context": specs.Int(min=1), "vision": specs.Enum("gpu", "off"),
            "drafter": specs.Obj({"type": specs.Enum(*DRAFTERS), "max_tokens": specs.Int(min=1)}, required=("type",)),
            "kv": specs.Enum(*KV), "parallel": specs.Int(min=1)}, required=("drafter",)),
        "args": ARGS, "env": ENV, "port": specs.Int(min=1), "load_timeout": specs.Num(min=0, min_open=True)}
    required = ("build", "model", "settings")
    owned_args = {"--model": "model.file", "--max-ctx": "settings.context", "--vision": "settings.vision",
                  "--mtp-k": "settings.drafter.max_tokens", "--metrics-port": "evalkit (off)",
                  "--log-file": "evalkit (off)", "--devices": "evalkit (one card: the first visible)",
                  "--host": "site.toml [server]", "--port": "port"}
    owned_env = {"FLASH_KV_BITS": "settings.kv", "FLASH_DFLASH": "settings.drafter", "FLASH_DFLASH_MODEL": "model.drafter",
                 "FLASH_MAX_SEQS": "settings.parallel",
                 **{k: f"evalkit ({v})" for k, v in FIXED.items()}}

    def check(self, cfg, where):
        s, model, args = cfg["settings"], cfg["model"], cfg.get("args") or []
        errs = [f"{where}.args: {flag} is written as `{key}`" for flag, key in self.owned_args.items()
                if server_args.has(args, flag)]
        errs += [f"{where}.env.{k}: written as `{key}`" for k, key in self.owned_env.items() if k in (cfg.get("env") or {})]
        errs += [f"{where}.args: say {flag} (it changes answers; the engine's default is not recorded)"
                 for flag in STATED if not server_args.has(args, flag)]
        d = s["drafter"]
        if (d["type"] == "dflash2") != bool(model.get("drafter")):
            errs.append(f"{where}: the dflash2 drafter needs its file in model.drafter, and only it takes one")
        if d["type"] == "dflash2" and "max_tokens" in d:
            errs.append(f"{where}.settings.drafter.max_tokens: dflash2 picks 0-7 drafts per step itself")
        if s.get("parallel", 1) > MAX_PARALLEL:
            errs.append(f"{where}.settings.parallel: at most {MAX_PARALLEL}, is {s['parallel']}")
        return errs

    def settings(self, cfg):
        s = {k: v for k, v in (cfg.get("settings") or {}).items() if v is not None}
        if s.get("vision") == "off":
            del s["vision"]
        if s.get("parallel") == 1:
            del s["parallel"]
        return s

    def takes_images(self, cfg):
        return (cfg.get("settings") or {}).get("vision") == "gpu"

    def _python(self, cfg):
        return str(cfg.get("python") or Path(cfg["build"]) / ".venv" / "bin" / "python")

    def files(self, cfg):
        """Every file of the checkpoint that it reads (also token_rank.bin, the drafts' vocabulary, and expert_prior.bin,
    the expert cache's seed), the drafter, and the engine's libraries."""
        model, build = Path(cfg["model"]["file"]), Path(cfg["build"])
        if not model.is_dir():
            raise FileNotFoundError(f"{model}: a QEngine checkpoint is a directory")
        libs = sorted(build.glob("build/libq*.so"))
        if not libs:
            raise FileNotFoundError(f"{build}/build has no libq*.so: build QEngine first (cmake -B build -G Ninja)")
        out = [(f"model/{f.name}", str(f)) for f in sorted(model.iterdir()) if f.suffix in CHECKPOINT and f.is_file()]
        if cfg["model"].get("drafter") and cfg["settings"]["drafter"]["type"] == "dflash2":
            out.append(("drafter", str(cfg["model"]["drafter"])))
        return out + [(f"library/{f.name}", str(f)) for f in libs]

    def build(self, cfg):
        git = git_state(Path(cfg["build"]) / "server" / "app.py")
        return {k: git[k] for k in ("commit", "dirty") if k in git}

    def program(self, cfg):
        build = Path(cfg["build"])
        return [str(build / "server" / "app.py"), str(build / ".git" / "logs" / "HEAD"), self._python(cfg)]

    def own(self, cfg):
        return {"args": server_args.normal(cfg.get("args") or [])}

    def env(self, cfg):
        """The variables that are part of the setup: the config's, the fixed ones and those of the settings."""
        s, out = self.settings(cfg), {**super().env(cfg), **FIXED}
        out["FLASH_MAX_SEQS"] = str(s.get("parallel", 1))
        out["FLASH_DFLASH"] = "1" if s["drafter"]["type"] == "dflash2" else "0"
        if "kv" in s:
            out["FLASH_KV_BITS"] = KV[s["kv"]]
        return out

    def launch_env(self, cfg):
        out = self.env(cfg)
        if out["FLASH_DFLASH"] == "1":
            out["FLASH_DFLASH_MODEL"] = str(cfg["model"]["drafter"])   # a path: no part of the setup, its hash is
        return out

    def argv(self, cfg, host, port):
        s = self.settings(cfg)
        a = [self._python(cfg), str(Path(cfg["build"]) / "server" / "app.py"), "--model", str(cfg["model"]["file"]),
             "--vision", "1" if s.get("vision") == "gpu" else "0", "--metrics-port", "0", "--log-file", "0",
             "--devices", "0"]   # its own default without CUDA_VISIBLE_DEVICES is 0,1,2 (its author's 3 cards)
        if "context" in s:
            a += ["--max-ctx", str(s["context"])]
        if "max_tokens" in s["drafter"]:
            a += ["--mtp-k", str(s["drafter"]["max_tokens"])]
        return [*a, *map(str, cfg.get("args") or []), "--host", host, "--port", str(port)]

    def for_parallel(self, cfg, n, context):
        """On one card the KV pool holds one --max-ctx, which all conversations share, so it is the total here. The
        engine caps no single conversation at `context`: one may use what the others leave."""
        if n > MAX_PARALLEL:
            return None
        cfg = copy.deepcopy(cfg)
        cfg["settings"].update(context=n * context, parallel=n)
        return cfg

    def healthy(self, reply):
        if isinstance(reply, dict) and reply.get("status") == "degraded":
            raise EngineFailed(f"/health says degraded: {reply.get('error') or reply}")
        return super().healthy(reply)

    def served_context(self, base):
        return int(get_json(base + "/props")["default_generation_settings"]["n_ctx"])

    def served_parallel(self, base):
        """The seats the engine made: a FLASH_MAX_SEQS above kMaxSlots is cut there. It opens them as requests come
        (`slots_active`), up to this many."""
        return int(get_json(base + "/props")["total_slots"])

    def tokenize(self, cfg, texts, base=None):
        return run_json([self._python(cfg), "-c", TOKENIZE, str(Path(cfg["model"]["file"]) / "tokenizer.json")],
                        texts, SCORE_TIMEOUT, "QEngine's tokenizer")

    def logprobs(self, cfg, seqs, top, base=None, launch=None):
        model, s = Path(cfg["model"]["file"]), self.settings(cfg)
        conf = json.loads((model / "config.json").read_text())
        vocab = conf.get("text_config", conf)["vocab_size"]
        targets = [ids[k] for ids, first, n in seqs for k in range(first, first + n)]
        with tempfile.TemporaryDirectory(prefix="qengine-score-") as tmp:
            tmp = Path(tmp)
            feed, pipe, rows, errors = tmp / "tf.txt", tmp / "rows.f32", tmp / "rows.txt", tmp / "rows.err"
            # a line per sequence, `N:ids`: the last N of the ids are scored, each row the token after it; the
            # sequence ends before its last target, which is only read as a target
            feed.write_text("".join(f"{n}:{','.join(map(str, ids[:first + n - 1]))}\n" for ids, first, n in seqs))
            (tmp / "targets.txt").write_text(",".join(map(str, targets)))
            os.mkfifo(pipe)
            with open(errors, "w") as err:
                reader = subprocess.Popen([self._python(cfg), "-I", str(ROWS), str(pipe), str(vocab), str(top),
                                           str(tmp / "targets.txt"), str(rows)], stderr=err)
            try:
                env = {**self.launch_env(cfg), "FLASH_TF": str(feed), "FLASH_TF_OUT": str(pipe), "FLASH_TF_BATCH": TF_BATCH}
                argv = [str(Path(cfg["build"]) / "build" / SCORER), "--model", str(model), "--ids", "1,2", "--gen", "1",
                        "--dev", "0", *(["--ctx", str(s["context"])] if "context" in s else []),
                        *(["--k", str(s["drafter"]["max_tokens"])] if "max_tokens" in s["drafter"] else [])]
                with launch(argv, env, cwd=cfg["build"]) as proc:
                    try:
                        rc = proc.wait(SCORE_TIMEOUT)
                    except subprocess.TimeoutExpired:
                        raise ScoreError(f"{SCORER} did not finish in {SCORE_TIMEOUT} s; see {proc.log}") from None
                _release(pipe)
                if rc:
                    raise ScoreError(f"{SCORER} exited with {rc}; see {proc.log}")
                try:
                    rc = reader.wait(ROWS_TIMEOUT)
                except subprocess.TimeoutExpired:
                    raise ScoreError(f"qengine_rows.py did not finish in {ROWS_TIMEOUT} s") from None
                if rc:
                    raise ScoreError(f"qengine_rows.py exited with {rc}: {errors.read_text().strip()[-1000:]}")
                lines = rows.read_text().splitlines()
            finally:
                if reader.poll() is None:
                    _release(pipe)
                    reader.kill()
                    reader.wait()
        out, i = [], 0
        for _, _, n in seqs:
            part = []
            for line in lines[i:i + n]:
                lp, *best = line.split()
                part.append(Position(float(lp), [(int(t), float(v)) for t, v in (x.split(":") for x in best)]))
            out.append(part)
            i += n
        return out

    def count_tokens(self, base, messages) -> int:
        """Tokens of a conversation in OpenAI form as the model reads it (the chat template applied)."""
        body = json.dumps(anthropic(messages)).encode()
        req = urllib.request.Request(base + "/v1/messages/count_tokens", data=body,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=600) as f:
            return int(json.loads(f.read())["input_tokens"])


def _release(pipe: Path):
    """End the wait of a reader that still waits for the pipe's writer (one that never opened it): open it for
    writing without waiting, and close it, which it reads as the end."""
    try:
        os.close(os.open(pipe, os.O_WRONLY | os.O_NONBLOCK))
    except OSError:   # ENXIO: no reader has it open any more
        pass


def anthropic(messages: list) -> dict:
    """An OpenAI chat conversation as the Anthropic messages QEngine's /v1/messages/count_tokens reads."""
    system = "\n".join(m["content"] for m in messages if m["role"] == "system")
    out = []
    for m in messages:
        role, content = m["role"], m.get("content") or ""
        if role == "system":
            continue
        if role == "tool":
            out.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": m.get("tool_call_id"),
                                                     "content": content}]})
        elif role == "assistant":
            blocks = [{"type": "thinking", "thinking": m["reasoning_content"]}] if m.get("reasoning_content") else []
            blocks += [{"type": "text", "text": content}] if content or not m.get("tool_calls") else []
            for c in m.get("tool_calls") or []:
                args = c["function"].get("arguments") or {}
                try:
                    args = json.loads(args) if isinstance(args, str) else args
                except ValueError:   # the model wrote no JSON: counted as it was written
                    args = {"arguments": args}
                blocks.append({"type": "tool_use", "id": c.get("id"), "name": c["function"]["name"], "input": args})
            out.append({"role": "assistant", "content": blocks})
        else:
            out.append({"role": role, "content": content})
    return {"messages": out, **({"system": system} if system else {})}
