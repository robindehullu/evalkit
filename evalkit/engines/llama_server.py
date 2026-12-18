"""`engine: llama-server`: llama.cpp's server, started by evalkit."""
import re
import subprocess
from pathlib import Path

from .. import server_args, specs
from .base import ARGS, ENV, PATH, VISION, Engine, git_state

DRAFTERS = {"mtp": "draft-mtp", "dflash": "draft-dflash", "dflash2": "draft-dflash2", "eagle3": "draft-eagle3",
            "simple": "draft-simple"}   # settings.drafter.type -> --spec-type
KV = ("f32", "f16", "bf16", "f8_e4m3", "q8_0", "q4_0", "q4_1", "iq4_nl", "q5_0", "q5_1")
_KV = specs.Enum(*KV)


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
    studies = answer_grammar = distributions = cache_control = fit_tool = True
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

    def takes_images(self, cfg):
        return bool((cfg.get("model") or {}).get("vision")) and (cfg.get("settings") or {}).get("vision") != "off"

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
