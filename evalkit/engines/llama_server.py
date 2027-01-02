"""`engine: llama-server`: llama.cpp's server, started by evalkit.

It scores a text on the study's running server: one /completion request per position with the prompt cache on, so
each computes one new token, and the 1,000 most likely tokens of the reply. A real next token outside them gets the
last listed log p, slightly too kind (the score's cap makes that matter little). One request per position is slow,
so it scores the text's `few` positions."""
import copy
import re
import subprocess
from pathlib import Path

from .. import server_args, specs
from .base import ARGS, ENV, PATH, VISION, Engine, Position, ScoreError, get_json, git_state, post_json

DRAFTERS = {"mtp": "draft-mtp", "dflash": "draft-dflash", "dflash2": "draft-dflash2", "eagle3": "draft-eagle3",
            "simple": "draft-simple"}   # settings.drafter.type -> --spec-type
KV = ("f32", "f16", "bf16", "f8_e4m3", "q8_0", "q4_0", "q4_1", "iq4_nl", "q5_0", "q5_1")
_KV = specs.Enum(*KV)
PROBS = 1000          # tokens a scoring request lists (n_probs)
# arguments that change how positions are encoded or how K/V far back is read (Engine.position_setup): with
# --kv-offload-dir the sparse attention layers gather their rows from a file, which a short text does not show
POSITION_FLAGS = ("--rope-scaling", "--rope-scale", "--rope-freq-base", "--rope-freq-scale", "--yarn-orig-ctx",
                  "--yarn-ext-factor", "--yarn-attn-factor", "--yarn-beta-slow", "--yarn-beta-fast",
                  "--kv-offload-dir")
MAX_PARALLEL = 256    # llama.cpp's LLAMA_MAX_SEQ
SCORE_TIMEOUT = 600   # s per scoring request: the first of a long segment reads its whole prefix
STEER = [["a", 1000]]   # logit_bias that makes the server choose a plain letter, whatever the model prefers


class NoProbabilities(ValueError):
    """A /completion reply does not list the next tokens' probabilities."""


def next_tokens(ask, ids: list[int], n: int, seed=0) -> list[tuple[int, float]]:
    """(token id, log p) of the n most likely tokens after `ids`; ask(body) sends a /completion request and returns its
    reply. When the token the server chooses ends inside a UTF-8 character, it waits for the rest and its reply has no
    probabilities. That position is asked again with STEER: the listed probabilities are the model's own, from before
    logit_bias."""
    body = {"prompt": ids, "n_predict": 1, "n_probs": n, "temperature": 0.0, "seed": seed, "cache_prompt": True}
    r = ask(body)
    if isinstance(r, dict) and "completion_probabilities" not in r:
        r = ask({**body, "logit_bias": STEER})
    try:
        listed = [(int(t["id"]), float(t["logprob"])) for t in r["completion_probabilities"][0]["top_logprobs"]]
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise NoProbabilities(f"the reply has no completion_probabilities evalkit can read: {str(r)[:200]}") from e
    if not listed:
        raise NoProbabilities(f"the reply has no completion_probabilities: the list is empty: {str(r)[:200]}")
    return listed


def shards(model) -> list[Path]:
    """llama.cpp loads all shards of a split GGUF given the first one."""
    model = Path(model)
    m = re.match(r"(.*)-00001-of-(\d{5})\.gguf$", model.name)
    if not m:
        return [model]
    n = int(m.group(2))
    return [model.with_name(f"{m.group(1)}-{i:05d}-of-{n:05d}.gguf") for i in range(1, n + 1)]


class LlamaServer(Engine):
    name = "llama-server"
    label = "llama.cpp"
    studies = distributions = cache_control = fit_tool = scores = True
    score_positions = "few"
    scores_on_server = True
    env_prefixes = ("LLAMA_ARG_",)
    fields = {
        "build": PATH,
        "model": specs.Obj({"file": PATH, "vision": PATH, "drafter": PATH}, required=("file",)),
        "settings": specs.Obj({
            "context": specs.Int(min=1), "vision": specs.Enum(*VISION),
            "drafter": specs.Either(specs.Null(), specs.Obj({"type": specs.Enum(*DRAFTERS), "max_tokens": specs.Int(min=1)},
                                                            required=("type",)), expected="a mapping or empty"),
            "kv": specs.Either(_KV, specs.Obj({"k": _KV, "v": _KV}, required=("k", "v")),
                               expected=f"one of {', '.join(KV)}, or {{k, v}}")}),
        "args": ARGS, "env": ENV, "port": specs.Int(min=1), "load_timeout": specs.Num(min=0, min_open=True)}
    required = ("build", "model")
    owned_args = {"-m": "model.file", "-c": "settings.context", "--mmproj": "model.vision",
                  "--mmproj-offload": "settings.vision: gpu", "--no-mmproj-offload": "settings.vision: cpu",
                  "--spec-type": "settings.drafter.type", "--spec-draft-n-max": "settings.drafter.max_tokens",
                  "--spec-draft-model": "model.drafter", "-ctk": "settings.kv", "-ctv": "settings.kv",
                  "--host": "site.toml [server]", "--port": "port"}

    def check(self, cfg, where):
        s, model = cfg.get("settings") or {}, cfg.get("model") or {}
        errs = [f"{where}.args: {flag} is written as `{key}`" for flag, key in self.owned_args.items()
                if server_args.has(cfg.get("args") or [], flag)]
        if s.get("vision") in ("gpu", "cpu") and not model.get("vision"):
            errs.append(f"{where}.settings.vision: {s['vision']} needs the projector file in model.vision")
        if model.get("drafter") and not s.get("drafter"):
            errs.append(f"{where}.model.drafter: nothing uses it without settings.drafter")
        return errs

    def settings(self, cfg):
        s = {k: v for k, v in (cfg.get("settings") or {}).items() if v is not None}
        s.pop("vision", None)
        if self.takes_images(cfg):
            s["vision"] = (cfg.get("settings") or {}).get("vision", "gpu")
        return s

    def position_setup(self, cfg):
        args = [str(a) for a in cfg.get("args") or []]
        return {f: server_args.get(args, f) for f in POSITION_FLAGS if server_args.has(args, f)}

    def takes_images(self, cfg):
        return bool((cfg.get("model") or {}).get("vision")) and (cfg.get("settings") or {}).get("vision") != "off"

    def thinks(self, cfg):
        args = cfg.get("args") or []
        off = server_args.get(args, "--reasoning") == "off" or server_args.get(args, "--reasoning-budget") == "0"
        return False if off else super().thinks(cfg)

    def files(self, cfg):
        """The model (every shard), the projector and the drafter when they are used, and every .gguf in `args`."""
        out = [("model" if i == 1 else f"model/{i}", str(f)) for i, f in enumerate(shards(cfg["model"]["file"]), 1)]
        if self.takes_images(cfg):
            out.append(("vision", str(cfg["model"]["vision"])))
        if (cfg.get("settings") or {}).get("drafter") and cfg["model"].get("drafter"):
            out.append(("drafter", str(cfg["model"]["drafter"])))
        return out + [(flag, value) for flag, value in server_args.pairs(cfg.get("args") or [])
                      if value is not None and value.endswith(".gguf")]

    def build(self, cfg):
        try:
            r = subprocess.run([cfg["build"], "--version"], capture_output=True, text=True, timeout=30)
            info = {"version": (r.stdout + r.stderr).strip().splitlines()[-2:]}
        except OSError as e:
            info = {"version_error": str(e)}
        git = git_state(cfg["build"])
        return {**info, **{k: git[k] for k in ("commit", "dirty") if k in git}}

    def program(self, cfg):
        return [str(cfg["build"])]

    def own(self, cfg):
        """`args` without their order and spelling; a file's path is its role (its hash is in `files`)."""
        return {"args": server_args.normal(cfg.get("args") or [], file_suffix=".gguf")}

    def argv(self, cfg, host, port):
        s, model, a = self.settings(cfg), cfg["model"], [str(cfg["build"]), "-m", str(cfg["model"]["file"])]
        if "context" in s:
            a += ["-c", str(s["context"])]
        if "vision" in s:
            a += ["--mmproj", str(model["vision"])] + (["--no-mmproj-offload"] if s["vision"] == "cpu" else [])
        if "drafter" in s:
            d = s["drafter"]
            a += ["--spec-type", DRAFTERS[d["type"]]]
            a += ["--spec-draft-model", str(model["drafter"])] if model.get("drafter") else []
            a += ["--spec-draft-n-max", str(d["max_tokens"])] if "max_tokens" in d else []
        if "kv" in s:
            kv = s["kv"] if isinstance(s["kv"], dict) else {"k": s["kv"], "v": s["kv"]}
            a += ["-ctk", kv["k"], "-ctv", kv["v"]]
        return [*a, *map(str, cfg.get("args") or []), "--host", host, "--port", str(port)]

    def for_parallel(self, cfg, n, context):
        """`-c` is the total of all slots. They share one KV cache (--kv-unified) and each may use `context` of it
        (--kv-unified-per-slot): without the cap one request could take the room of the others."""
        if n > MAX_PARALLEL:
            return None
        cfg = copy.deepcopy(cfg)
        cfg["settings"] = {**(cfg.get("settings") or {}), "context": n * context}
        args = cfg.get("args") or []
        for flag in ("--kv-unified", "--no-kv-unified", "--kv-unified-per-slot"):
            args = server_args.drop(args, flag)
        args = server_args.put(args, "--parallel", n)
        cfg["args"] = args + (["--kv-unified", "--kv-unified-per-slot", str(context)] if n > 1 else [])
        return cfg

    def served_parallel(self, base):
        return int(get_json(base + "/props")["total_slots"])   # what --parallel asked: it does not run with fewer

    stream_fields = {**Engine.stream_fields, "timings_per_token": True}

    def grammar_fields(self, grammar):
        return {"grammar": grammar}

    def tokenize(self, cfg, texts, base=None):
        out = []
        for text in texts:
            r = post_json(base + "/tokenize", {"content": text, "add_special": False, "parse_special": True}, SCORE_TIMEOUT)
            try:
                out.append([t["id"] if isinstance(t, dict) else int(t) for t in r["tokens"]])
            except (KeyError, TypeError, ValueError) as e:
                raise ScoreError(f"/tokenize answered without tokens: {str(r)[:200]}") from e
        return out

    def logprobs(self, cfg, seqs, top, base=None, launch=None):
        out = []
        for ids, first, n in seqs:
            rows = []
            for k in range(first, first + n):
                try:
                    listed = next_tokens(lambda body: post_json(base + "/completion", body, SCORE_TIMEOUT), ids[:k],
                                         max(top, PROBS))
                except NoProbabilities as e:
                    raise ScoreError(f"position {k}: {e}") from e
                rows.append(Position(dict(listed).get(ids[k], min(lp for _, lp in listed)), listed))
            out.append(rows)
        return out

    def buffers(self, log):
        """Where the weights and the KV cache went: the '<device> model/KV buffer size' lines."""
        out = {}
        try:
            text = Path(log).read_text(errors="replace")
        except OSError:
            return out
        for m in re.finditer(r"(\S+) (model|KV|compute) buffer size =\s*([\d.]+) MiB", text):
            k = f"{m.group(2)} {m.group(1)}"
            out[k] = round(out.get(k, 0) + float(m.group(3)))
        return out
