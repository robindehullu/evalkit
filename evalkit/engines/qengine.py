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
  args: [--empty-retry, 0, --loop-guard-tokens, 0, --loop-guard-turns, 0, --presence-penalty, 0]   # they change answers: say them

What the engine would otherwise decide by itself is fixed here, so a run is what its config says: one card (the first
visible one; `env: {CUDA_VISIBLE_DEVICES: …}` picks it), one conversation at a time (FLASH_MAX_SEQS=1), no downloads (QE_FETCH_ASSETS=0), the drafter named or switched off, no monitoring port
and no log file of its own (evalkit keeps the log). It answers no grammar (answer lines are `unenforced`), gives no
next-token distributions and keeps its prompt cache whatever a request asks (studies send a prompt it never saw).
"""
import json
import urllib.request
from pathlib import Path

from .. import server_args, specs
from .base import ARGS, ENV, PATH, EngineFailed, Engine, git_state

DRAFTERS = ("dflash2", "mtp")
KV = {"fp8": "8", "q4": "4"}                     # settings.kv -> FLASH_KV_BITS
FIXED = {"FLASH_MAX_SEQS": "1", "QE_FETCH_ASSETS": "0"}
# What changes answers and has a server default evalkit does not record: the guards, and the presence penalty of a
# sampled request that sends none (the model card's per mode: 1.5 without thinking, where llama.cpp takes 0)
STATED = ("--empty-retry", "--loop-guard-tokens", "--loop-guard-turns", "--presence-penalty")
CHECKPOINT = (".safetensors", ".json", ".jinja", ".txt", ".model", ".bin")   # what of a checkpoint directory is hashed


class QEngine(Engine):
    name = "qengine"
    label = "QEngine"
    studies = True
    env_prefixes = ("QE_", "FLASH_")
    own_token_count = True
    fields = {
        "build": PATH, "python": PATH,
        "model": specs.Obj({"file": PATH, "drafter": PATH}, required=("file",)),
        "settings": specs.Obj({
            "context": specs.Int(min=1), "vision": specs.Enum("gpu", "off"),
            "drafter": specs.Obj({"type": specs.Enum(*DRAFTERS), "max_tokens": specs.Int(min=1)}, required=("type",)),
            "kv": specs.Enum(*KV)}, required=("drafter",)),
        "args": ARGS, "env": ENV, "port": specs.Int(min=1), "load_timeout": specs.Num(min=0, min_open=True)}
    required = ("build", "model", "settings")
    owned_args = {"--model": "model.file", "--max-ctx": "settings.context", "--vision": "settings.vision",
                  "--mtp-k": "settings.drafter.max_tokens", "--metrics-port": "evalkit (off)",
                  "--log-file": "evalkit (off)", "--devices": "evalkit (one card: the first visible)",
                  "--host": "site.toml [server]", "--port": "port"}
    owned_env = {"FLASH_KV_BITS": "settings.kv", "FLASH_DFLASH": "settings.drafter", "FLASH_DFLASH_MODEL": "model.drafter",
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
        return errs

    def settings(self, cfg):
        s = {k: v for k, v in (cfg.get("settings") or {}).items() if v is not None}
        if s.get("vision") == "off":
            del s["vision"]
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

    def healthy(self, reply):
        if isinstance(reply, dict) and reply.get("status") == "degraded":
            raise EngineFailed(f"/health says degraded: {reply.get('error') or reply}")
        return super().healthy(reply)

    def served_context(self, base):
        with urllib.request.urlopen(base + "/props", timeout=10) as f:
            return int(json.loads(f.read())["default_generation_settings"]["n_ctx"])

    def count_tokens(self, base, messages) -> int:
        """Tokens of a conversation in OpenAI form as the model reads it (the chat template applied)."""
        body = json.dumps(anthropic(messages)).encode()
        req = urllib.request.Request(base + "/v1/messages/count_tokens", data=body,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=600) as f:
            return int(json.loads(f.read())["input_tokens"])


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
