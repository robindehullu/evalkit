"""`engine: vllm`: vLLM's OpenAI server (`vllm serve`), started by evalkit from a Python environment it is installed
in. How it is installed, what fits on this card and how it answers: docs/vllm.md.

  engine: vllm
  build: ~/src/vllm/.venv              # the environment: its vLLM and torch versions are part of the setup
  model:
    file: ~/models/prelude-sft-v0.2    # the checkpoint directory
    drafter: ~/models/a-draft-model    # a directory; only for a drafter type that needs one
  settings:
    context: 28672                     # tokens of one request, prompt and reply
    vision: off                        # gpu | off (default): off loads no vision tower
    drafter: {type: mtp, max_tokens: 2}   # ngram | mtp (the checkpoint's own head) | draft_model | eagle3 | dflash
    kv: fp8                            # bfloat16 | float16 | fp8 | fp8_e5m2; left out: the model's own type
    parallel: 1                        # requests at once (default 1), each with `context` tokens
    kv_size: {per_token: 147456, per_request: 0}   # bytes; only for a checkpoint evalkit cannot work it out for
  args: [--reasoning-parser, qwen3, --tool-call-parser, hermes]   # both must be said: they shape every reply

The size of the KV cache is always stated (--kv-cache-memory-bytes): left alone, vLLM keeps so much memory free that
few tokens fit. evalkit computes it for the architectures in PLAIN, whose every layer keeps a key and a value per
token; any other checkpoint (hybrid layers, a drafter with layers of its own) must state `settings.kv_size`, and
`check` says so. It is no part of the setup: it decides whether the server starts, not what it answers.

What vLLM would otherwise decide by itself is fixed here: the sampling defaults of the checkpoint's
generation_config.json are not used, nothing is downloaded and nothing is reported. An argument has one spelling
in `args`: two entries (not --flag=value), with dashes, in full.

A request asks for at most `context` tokens (chat_request). A reply cut by the end of the context has
`finish_reason: length`, as one cut by max_tokens has. The prompt cache is always used (`cache_prompt: false` is ignored), so studies send a prompt it never saw.
"""
import copy
import importlib.metadata
import json
import re
import urllib.error
import urllib.request
from pathlib import Path

from .. import server_args, site_config, specs
from .base import ARGS, ENV, PATH, Engine, EngineFailed, Position, ScoreError, get_json, post_json

SERVED = "evalkit"   # --served-model-name, the same for every config: configs with the same launch share a server
OWN_DRAFTERS = ("ngram", "mtp")                      # draft from the text, or with the checkpoint's own head
FILE_DRAFTERS = ("draft_model", "eagle3", "dflash")  # need model.drafter
FIXED = {"HF_HUB_OFFLINE": "1", "VLLM_NO_USAGE_STATS": "1", "VLLM_DO_NOT_TRACK": "1"}
STATED = ("--reasoning-parser", "--tool-call-parser")
CHECKPOINT = (".safetensors", ".json", ".jinja", ".txt", ".model", ".bin", ".pt", ".py")   # what of a checkpoint is hashed
ARG_FILES = (".jinja", ".py")   # files `args` can name: a chat template, a parser plugin
SPEC_KEYS = ("method", "model", "num_speculative_tokens")   # of --speculative-config: the settings say them
# model_type of the checkpoints whose KV cache is 2 x layers x KV heads x head size values per token, and nothing else
PLAIN = ("llama", "mistral", "qwen2", "qwen3", "qwen3_moe")
KV_BYTES = {"bfloat16": 2, "float16": 2, "fp8": 1, "fp8_e5m2": 1}   # settings.kv -> bytes per value
BLOCK = 64               # tokens per KV block; vLLM keeps one block back
SCORE_TIMEOUT = 600      # s per scoring request
TOKENIZE_TIMEOUT = 600


class KvUnknown(ValueError):
    """evalkit cannot work out the KV cache's size for this checkpoint: the config has to state settings.kv_size."""


class Vllm(Engine):
    name = "vllm"
    label = "vLLM"
    studies = scores = scores_on_server = True
    own_token_count = True
    env_prefixes = ("VLLM_", "HF_", "TRANSFORMERS_", "PYTORCH_", "FLASHINFER_")
    fields = {
        "build": PATH,
        "model": specs.Obj({"file": PATH, "drafter": PATH}, required=("file",)),
        "settings": specs.Obj({
            "context": specs.Int(min=1), "vision": specs.Enum("gpu", "off"),
            "drafter": specs.Obj({"type": specs.Enum(*OWN_DRAFTERS, *FILE_DRAFTERS), "max_tokens": specs.Int(min=1)},
                                 required=("type", "max_tokens")),
            "kv": specs.Enum(*KV_BYTES), "parallel": specs.Int(min=1),
            "kv_size": specs.Obj({"per_token": specs.Int(min=1), "per_request": specs.Int(min=0)},
                                 required=("per_token", "per_request"))}, required=("context",)),
        "args": ARGS, "env": ENV, "port": specs.Int(min=1), "load_timeout": specs.Num(min=0, min_open=True)}
    required = ("build", "model", "settings", "args")
    owned_args = {
        "--model": "model.file", "--tokenizer": "model.file (its own)", "--hf-config-path": "model.file (its own)",
        "--max-model-len": "settings.context", "--max-num-seqs": "settings.parallel",
        "--language-model-only": "settings.vision", "--kv-cache-dtype": "settings.kv",
        "--kv-cache-memory-bytes": "settings.kv_size", "--gpu-memory-utilization": "settings.kv_size",
        "--device-memory-utilization": "settings.kv_size",
        "--block-size": f"evalkit (vLLM's default, {BLOCK})",
        "--spec-method": "settings.drafter.type", "--spec-model": "model.drafter",
        "--spec-tokens": "settings.drafter.max_tokens", "--speculative-config": "settings.drafter",
        "-sc": "settings.drafter", "--config": "args", "--generation-config": "evalkit (vllm)",
        "--served-model-name": f"evalkit ({SERVED})", "--enable-auto-tool-choice": "evalkit (on)",
        "--enable-per-request-metrics": "evalkit (on)", "--enable-prompt-tokens-details": "evalkit (on)",
        "--per-request-spec-decode-metrics": "evalkit (summary when drafting)", "--enable-scale-out": "evalkit (on)",
        "--api-key": "evalkit (none)", "--uds": "evalkit (none)", "--root-path": "evalkit (none)",
        "--host": "site.toml [server]", "--port": "port"}
    owned_env = {"CUDA_HOME": "site.toml [cuda]", **{k: f"evalkit ({v})" for k, v in FIXED.items()}}

    # ---------- the config ----------

    def check(self, cfg, where):
        s, model, args = cfg["settings"], cfg["model"], cfg["args"]
        try:
            flags = [f for f, _ in server_args.pairs(args)]
        except ValueError as e:
            return [f"{where}.args: {e}"]
        errs = [e for f in flags for e in self._check_flag(f, f"{where}.args")]
        errs += [f"{where}.env.{k}: written as `{key}`" for k, key in self.owned_env.items() if k in (cfg.get("env") or {})]
        errs += [f"{where}.args: say {flag} (it shapes every reply, and a wrong or missing one fails silently)"
                 for flag in STATED if server_args.get(args, flag) is None]
        d = (s.get("drafter") or {}).get("type")
        if (d in FILE_DRAFTERS) != bool(model.get("drafter")):
            errs.append(f"{where}: {', '.join(FILE_DRAFTERS)} need their checkpoint in model.drafter, and only they take one")
        try:
            conf = checkpoint_config(cfg)
        except FileNotFoundError:   # a checkpoint that is not on this machine: nothing to compare with
            return errs
        except ValueError as e:
            return [*errs, f"{where}.model.file: {e}"]
        if s.get("vision") == "gpu" and not conf.get("vision_config"):
            errs.append(f"{where}.settings.vision: the checkpoint has no vision tower (no vision_config in config.json)")
        try:
            kv_cost(cfg)
        except KvUnknown as e:
            errs.append(f"{where}.settings.kv_size: {e}")
        return errs

    def _check_flag(self, flag, where):
        """An argument evalkit sets, in any spelling vLLM takes (--flag=value, underscores, --no-x, --disable-x, a
        shortened name, --json-flag.key), and a spelling that would make one setup two."""
        name, eq, _ = flag.partition("=")
        head, _, key = name.partition(".")
        plain = head.replace("_", "-")
        positive = re.sub(r"^--no-", "--", plain)
        names = {plain, positive, re.sub(r"^--disable-", "--enable-", positive)}
        for owned, says in self.owned_args.items():
            short = len(plain) > 3 and plain.startswith("--") and owned.startswith(plain)
            if owned in names or short:
                if owned == "--speculative-config" and key and key.rstrip("+").replace("-", "_") not in SPEC_KEYS:
                    break   # what only the drafter's own method knows
                return [f"{where}: {flag} is written as `{says}`"]
        if eq:
            return [f"{where}: write {flag} as two entries, {name} and its value"]
        if head != plain:
            return [f"{where}: write {flag} with dashes, {plain}"]
        return []

    def settings(self, cfg):
        s = {k: v for k, v in (cfg.get("settings") or {}).items() if v is not None and k != "kv_size"}
        if s.get("vision") == "off":
            del s["vision"]
        if s.get("parallel") == 1:
            del s["parallel"]
        return s

    def position_setup(self, cfg):
        return {f: v for f, v in server_args.pairs(cfg.get("args") or []) if f.partition(".")[0] == "--hf-overrides"}

    def takes_images(self, cfg):
        return (cfg.get("settings") or {}).get("vision") == "gpu"

    # ---------- identity ----------

    def files(self, cfg):
        """Every file of the checkpoint, and of the drafter's, that vLLM can read, and those `args` name."""
        out = checkpoint_files("model", cfg["model"]["file"])
        if cfg["model"].get("drafter"):
            out += checkpoint_files("drafter", cfg["model"]["drafter"])
        return out + [(flag, v) for flag, v in server_args.pairs(cfg.get("args") or [])
                      if v is not None and v.endswith(ARG_FILES)]

    def build(self, cfg):
        """The versions the environment's package records state: importing them here would load torch."""
        found = {n: d.version for n in ("vllm", "torch") for d in packages(cfg, n)}
        if len(found) < 2:
            raise FileNotFoundError(f"{cfg['build']}: no Python environment with vllm and torch (docs/vllm.md, Install)")
        return {"version": [f"{n} {v}" for n, v in found.items()]}

    def program(self, cfg):
        lib = Path(cfg["build"]) / "lib"
        return [self._vllm(cfg), *(str(f) for n in ("vllm", "torch")
                                   for f in sorted(lib.glob(f"python3*/site-packages/{n}-*.dist-info/METADATA")))]

    def _vllm(self, cfg):
        return str(Path(cfg["build"]) / "bin" / "vllm")

    def own(self, cfg):
        return {"served_model": SERVED, "args": server_args.normal(cfg.get("args") or [], file_suffix=ARG_FILES)}

    def env(self, cfg):
        return {**super().env(cfg), **FIXED}

    def launch_env(self, cfg):
        """CUDA_HOME is where this machine keeps nvcc and its headers, which FlashInfer compiles with."""
        return {**self.env(cfg), "CUDA_HOME": str(Path(site_config.get().cuda_home).expanduser())}

    def argv(self, cfg, host, port):
        s = self.settings(cfg)
        a = [self._vllm(cfg), "serve", str(cfg["model"]["file"]), "--served-model-name", SERVED,
             "--max-model-len", str(s["context"]), "--max-num-seqs", str(s.get("parallel", 1)),
             "--kv-cache-memory-bytes", str(kv_bytes(cfg)), "--generation-config", "vllm", "--enable-auto-tool-choice",
             "--enable-per-request-metrics", "--enable-prompt-tokens-details", "--enable-scale-out"]
        if "vision" not in s:
            a.append("--language-model-only")
        if "kv" in s:
            a += ["--kv-cache-dtype", s["kv"]]
        if "drafter" in s:
            a += ["--spec-method", s["drafter"]["type"], "--spec-tokens", str(s["drafter"]["max_tokens"]),
                  "--per-request-spec-decode-metrics", "summary"]
            if cfg["model"].get("drafter"):
                a += ["--spec-model", str(cfg["model"]["drafter"])]
        return [*a, *map(str, cfg.get("args") or []), "--host", host, "--port", str(port)]

    def for_parallel(self, cfg, n, context):
        """--max-model-len is what one request gets, so `context` stays that; the KV cache is sized for all n."""
        cfg = copy.deepcopy(cfg)
        cfg["settings"].update(context=context, parallel=n)
        return cfg

    # ---------- requests and replies ----------

    stream_fields = {"stream": True, "stream_options": {"include_usage": True, "continuous_usage_stats": True}}

    def grammar_fields(self, grammar):
        return {"structured_outputs": {"grammar": grammar}}

    def chat_request(self, spec, body):
        """vLLM refuses a max_tokens above its context (400), even for a short prompt. One that only does not fit beside
        the prompt is accepted, and the reply then ends at the context."""
        context = spec["settings"]["context"]
        return {**body, "max_tokens": context} if (body.get("max_tokens") or 0) > context else body

    def common_reply(self, reply):
        out = dict(reply) if isinstance(reply, dict) else reply
        if not isinstance(out, dict):
            return out
        if isinstance(out.get("choices"), list):
            out["choices"] = [common_choice(c) for c in out["choices"]]
        if isinstance(out.get("metrics"), dict) and isinstance(out.get("usage"), dict):
            out["timings"] = timings(out["metrics"], out["usage"])
        return out

    # ---------- the running server ----------

    def ready(self, base):
        """Nothing listens while it loads; then /health is a 200 without a body, or a 503 once the engine has died."""
        try:
            with urllib.request.urlopen(base + "/health", timeout=5):
                return True
        except urllib.error.HTTPError as e:
            if e.code == 503:
                raise EngineFailed("/health says 503: vLLM's engine process has died") from e
            return False
        except OSError:
            return False

    def served_context(self, base):
        return int(get_json(base + "/v1/models")["data"][0]["max_model_len"])

    def buffers(self, log):
        """What the weights took and what the KV cache was given; the log says both in GiB."""
        try:
            text = Path(log).read_text(errors="replace")
        except OSError:
            return {}
        found = {"model": re.search(r"Model loading took ([\d.]+) GiB memory", text),
                 "KV": re.search(r"reserved ([\d.]+) GiB memory for KV Cache", text)}
        return {k: round(float(m.group(1)) * 1024) for k, m in found.items() if m}

    # ---------- tokens and scoring ----------

    def count_tokens(self, base, messages):
        return int(post_json(base + "/tokenize", {"messages": messages}, TOKENIZE_TIMEOUT)["count"])

    def tokenize(self, cfg, texts, base=None):
        return [post_json(base + "/tokenize", {"prompt": t, "add_special_tokens": False}, TOKENIZE_TIMEOUT)["tokens"]
                for t in texts]

    def logprobs(self, cfg, seqs, top, base=None, launch=None):
        """One request per sequence: vLLM scores the prompt itself. Entry k of its `prompt_logprobs` is about token k
        given the ones before it; the entries up to `prompt_logprob_start` are null."""
        out = []
        for ids, first, n in seqs:
            body = {"token_ids": ids[:first + n], "sampling_params": {
                "max_tokens": 1, "temperature": 0, "prompt_logprobs": top, "prompt_logprob_start": first - 1}}
            rows = post_json(base + "/inference/v1/generate", body, SCORE_TIMEOUT).get("prompt_logprobs") or []
            part = []
            for k in range(first, first + n):
                row = rows[k] if k < len(rows) else None
                if not row or str(ids[k]) not in row:
                    raise ScoreError(f"vLLM gave no log probability for position {k}")
                listed = sorted(row.items(), key=lambda x: x[1]["rank"])
                part.append(Position(row[str(ids[k])]["logprob"], [(int(t), v["logprob"]) for t, v in listed[:top]]))
            out.append(part)
        return out


# ---------- the checkpoint ----------

def checkpoint_files(role: str, directory) -> list[tuple[str, str]]:
    d = Path(directory)
    if not d.is_dir():
        raise FileNotFoundError(f"{d}: a vLLM checkpoint is a directory")
    return [(f"{role}/{f.name}", str(f)) for f in sorted(d.iterdir()) if f.suffix in CHECKPOINT and f.is_file()]


def checkpoint_config(cfg: dict) -> dict:
    """The checkpoint's config.json; FileNotFoundError without one, ValueError when it is no JSON object."""
    path = Path(cfg["model"]["file"]).expanduser() / "config.json"
    try:
        conf = json.loads(path.read_text())
    except NotADirectoryError as e:
        raise ValueError(f"{path.parent} is a file; a vLLM checkpoint is a directory") from e
    if not isinstance(conf, dict):
        raise ValueError(f"{path} is no JSON object")
    return conf


def packages(cfg: dict, name: str):
    """The installed package `name` of the environment, as its metadata records it."""
    path = [str(p) for p in sorted((Path(cfg["build"]) / "lib").glob("python3*/site-packages"))]
    return list(importlib.metadata.distributions(name=name, path=path))


# ---------- the size of the KV cache ----------

def kv_cost(cfg: dict) -> tuple[int, int]:
    """(bytes per token of context, bytes per request on top) of the KV cache; KvUnknown when neither the config nor a
    plain checkpoint says it."""
    s = cfg["settings"]
    if s.get("kv_size"):
        return s["kv_size"]["per_token"], s["kv_size"]["per_request"]
    conf, args = checkpoint_config(cfg), cfg.get("args") or []
    dtype = s.get("kv") or server_args.get(args, "--dtype") or conf.get("dtype") or conf.get("torch_dtype")
    drafter = (s.get("drafter") or {}).get("type")
    layers = conf.get("layer_types") or []
    why = None
    if conf.get("model_type") not in PLAIN:
        why = f"evalkit knows the KV cache of {', '.join(PLAIN)} only, not of model_type {conf.get('model_type')}"
    elif set(layers) - {"full_attention"} or (conf.get("sliding_window") and conf.get("use_sliding_window") is not False):
        why = "not every layer of the checkpoint attends to the whole context"
    elif drafter not in (None, "ngram"):
        why = f"the {drafter} drafter has layers of its own in the KV cache"
    elif (conf.get("quantization_config") or {}).get("kv_cache_scheme"):
        why = "the checkpoint quantizes the KV cache itself"
    elif any(f.partition(".")[0] == "--hf-overrides" for f, _ in server_args.pairs(args)):
        why = "--hf-overrides changes the checkpoint's config"
    elif dtype not in KV_BYTES:
        why = f"evalkit does not know the size of a KV value of type {dtype}"
    if why:
        raise KvUnknown(f"state it (bytes per_token and per_request; docs/vllm.md, The size of the KV cache): {why}")
    heads = conf["num_attention_heads"]
    size = conf.get("head_dim") or conf["hidden_size"] // heads
    return 2 * conf["num_hidden_layers"] * (conf.get("num_key_value_heads") or heads) * size * KV_BYTES[dtype], 0


def kv_bytes(cfg: dict) -> int:
    """--kv-cache-memory-bytes: every request's context in whole blocks, and the block vLLM keeps back."""
    per_token, per_request = kv_cost(cfg)
    s = cfg["settings"]
    tokens = -(-s["context"] // BLOCK) * BLOCK
    return (s.get("parallel") or 1) * (tokens * per_token + per_request) + BLOCK * per_token


# ---------- replies ----------

def common_choice(choice):
    """vLLM's `reasoning` as `reasoning_content`. A null `content` (cut while thinking, or only tool calls) is "", and
    the blank lines between the reasoning and the answer are left out: both as llama.cpp replies."""
    msg = choice.get("message") if isinstance(choice, dict) else None
    if not isinstance(msg, dict):
        return choice
    msg = dict(msg)
    if msg.get("reasoning") is not None:
        msg["reasoning_content"] = msg["reasoning"]
        msg["content"] = (msg.get("content") or "").lstrip("\n")
    elif "content" in msg and msg["content"] is None:
        msg["content"] = ""
    return {**choice, "message": msg}


def timings(metrics: dict, usage: dict) -> dict:
    """llama.cpp's `timings` from vLLM's. The prompt's figures count the tokens it computed, not the cached ones.
    generation_time_ms runs from the first token to the last, so it times one token less than it wrote; predicted_ms
    is that time with the first token at the same speed, because tokens and times are added up over several replies."""
    out = {}
    prompt, wrote = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if prompt is not None:
        out["prompt_n"] = prompt - ((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        if ms := metrics.get("time_to_first_token_ms"):
            out.update(prompt_ms=ms, prompt_per_second=1000 * out["prompt_n"] / ms)
    if wrote is not None:
        out["predicted_n"] = wrote
        if wrote > 1 and (ms := metrics.get("generation_time_ms")):
            out.update(predicted_ms=ms * wrote / (wrote - 1), predicted_per_second=1000 * (wrote - 1) / ms)
    drafts = metrics.get("speculative_decoding") or {}
    for key, field in (("draft_n", "num_draft_tokens"), ("draft_n_accepted", "num_accepted_draft_tokens")):
        if drafts.get(field) is not None:
            out[key] = drafts[field]
    return out
