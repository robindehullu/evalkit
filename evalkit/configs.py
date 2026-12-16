"""Configs (how answers are produced) and environment capture (what machine produced them).
The schema of a config file is `CONFIG` in evalkit/specs.py: unknown keys and wrong types are errors, checked when
the files are loaded and by `evalkit lint`.

configs/<name>.yaml
  name: qwen4-xs-nl-ram
  description: ...
  endpoint:
    type: llama-server                  # evalkit starts/stops it
    binary: ~/src/llama-serve/build/bin/llama-server
    model: ~/models/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf
    args: [--mmproj, ~/models/..., -c, "131072", ...]
    port: 5910
  # or
  endpoint:
    type: openai                        # already running server (llama-swap, vLLM, remote)
    url: http://127.0.0.1:8080/v1
    model: gemma-4-26b
  service: llama-swap.service           # openai endpoints only: systemd user service behind the endpoint; evalkit
                                        # starts it when the endpoint does not answer. Not part of the identity.
  sampling: {temperature: 1.0, top_p: 0.95, top_k: 20, min_p: 0.0}
  structured_output: false              # optional opt-out: answer lines are enforced by grammar by default on
                                        # llama.cpp endpoints (llama-server, openai); see evalkit/structured.py
"""
import os
import platform
import re
import subprocess
from pathlib import Path

import yaml

from . import db, specs

HOME = Path.home()


def expand(x):
    if isinstance(x, str) and ("~" in x or "$" in x):
        return os.path.expandvars(os.path.expanduser(x))
    if isinstance(x, list):
        return [expand(i) for i in x]
    if isinstance(x, dict):
        return {k: expand(v) for k, v in x.items()}
    return x


def load_models(root: Path) -> dict:
    p = root / "models.yaml"
    return ((yaml.safe_load(p.read_text()) or {}).get("models") or {}) if p.exists() else {}


def model_display(key: str, models: dict | None = None) -> str:
    """How a model is shown: models.yaml `display`, else its key with sizes and short acronyms in capitals
    (qwen4-35b-a3b -> Qwen4-35B-A3B, prelude-9b-sft-v0.2 -> Prelude-9B-SFT-v0.2)."""
    m = (models or {}).get(key) or {}
    if m.get("display"):
        return m["display"]
    out = []
    for t in str(key).split("-"):
        if re.fullmatch(r"a?\d+(\.\d+)?[bmk]", t):
            t = t.upper()
        elif not re.fullmatch(r"v\d.*", t):
            t = t.upper() if t.isalpha() and len(t) <= 3 else t[:1].upper() + t[1:]
        out.append(t)
    return "-".join(out)


def display_name(cfg: dict, models: dict | None = None) -> str:
    """A config as people read it: its model variant, i.e. model, quant and mode (Qwen4-35B-A3B IQ4_XS,
    Prelude-9B-SFT-v0.2 Q8_0 · thinking off). How it is run (where a table lives, a cache, the server) is left out:
    a variant shows its top config. `info.label` overrides it."""
    info = cfg.get("info") or {}
    if info.get("label"):
        return str(info["label"])
    if not info.get("model"):
        return cfg["name"]
    quant = str(info.get("quant") or "").removeprefix("UD-")
    name = " ".join(x for x in (model_display(info["model"], models), quant) if x)
    return name + (f" · {info['mode']}" if info.get("mode") else "")


def load_all(root: Path, archived: bool = True) -> dict:
    """Every config by name, with its role in c["status"]:
    - preferred: the setup to use for its model variant (model + quant), chosen with the evidence its `preferred:`
      note names (an exploration study, a comparison run);
    - archived: configs/archive/<name>.yaml, kept with all its answers for reference and traceability, but not
      queued or shown by default; its `archived:` note says why and what replaced it;
    - test: evalkit's own test setups (`test:` note): runnable, never on the leaderboards;
    - active: everything else (models that have only one setup, or have not been compared yet).
    A model variant (display_name) has one config that is not archived or test: its top config.
    Every file is checked against its schema (evalkit/specs.py); specs.SpecError lists all the problems."""
    out, errs = {}, []
    for d, arch in ((root / "configs", False), (root / "configs" / "archive", True)):
        if arch and not archived:
            continue
        for f in sorted(d.glob("*.yaml")):
            c = yaml.safe_load(f.read_text())
            bad = specs.check_config(c, f"{f.relative_to(root)}", stem=f.stem)
            errs += bad
            if bad:
                continue
            c.setdefault("name", f.stem)
            c["status"] = ("archived" if arch else "test" if c.get("test") else
                           "preferred" if c.get("preferred") else "active")
            out[c["name"]] = c
    specs.raise_if(errs)   # every file is checked first, so one run lists all the problems
    return out


# ---------- file hashes (cached; known hashes from ~/llm/models*.txt are trusted: verified at download) ----------

def _known_hashes() -> dict:
    known = {}
    for f in (HOME / "llm").glob("models*.txt"):
        for line in f.read_text().splitlines():
            parts = line.split()
            if len(parts) == 4:
                known[parts[1]] = (int(parts[2]), parts[3])
    return known


def file_sha256(con, path: str, store=True) -> dict:
    """sha256 of a file, from the cache in table file_hash (by path, size and mtime) or ~/llm/models*.txt, else
    computed. store=False: a computed hash is not cached (a read-only connection: dry runs)."""
    p = Path(path).resolve()
    st = p.stat()
    row = con.execute("SELECT sha256, source FROM file_hash WHERE path=? AND size=? AND mtime=?",
                      (str(p), st.st_size, st.st_mtime)).fetchone()
    if row:
        return {"path": str(path), "size": st.st_size, "sha256": row["sha256"], "hash_source": row["source"]}
    known = _known_hashes().get(p.name)
    if known and known[0] == st.st_size:
        h, src = known[1], "models.txt"
    else:
        print(f"hashing {p.name} ({st.st_size / 1e9:.1f} GB) ...", flush=True)
        r = subprocess.run(["sha256sum", str(p)], capture_output=True, text=True, check=True)
        h, src = r.stdout.split()[0], "computed"
    if store:
        con.execute("INSERT OR REPLACE INTO file_hash VALUES (?,?,?,?,?)", (str(p), st.st_size, st.st_mtime, h, src))
        con.commit()
    return {"path": str(path), "size": st.st_size, "sha256": h, "hash_source": src}


def _split_siblings(model: Path) -> list[Path]:
    """llama.cpp loads all shards of a split GGUF given the first one."""
    m = re.match(r"(.*)-00001-of-(\d{5})\.gguf$", model.name)
    if not m:
        return [model]
    n = int(m.group(2))
    return [model.with_name(f"{m.group(1)}-{i:05d}-of-{n:05d}.gguf") for i in range(1, n + 1)]


def _binary_info(binary: str) -> dict:
    info = {"binary": binary}
    try:
        r = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=30)
        info["version"] = (r.stdout + r.stderr).strip().splitlines()[-2:]
    except OSError as e:
        info["version_error"] = str(e)
    src = Path(binary).resolve()
    for parent in src.parents:
        if (parent / ".git").exists():
            r = subprocess.run(["git", "-C", str(parent), "rev-parse", "HEAD"], capture_output=True, text=True)
            d = subprocess.run(["git", "-C", str(parent), "status", "--porcelain", "--untracked-files=no"],
                               capture_output=True, text=True)
            info.update(source=str(parent), commit=r.stdout.strip(), dirty=bool(d.stdout.strip()))
            break
    return info


def identity_files(ep: dict) -> list[str]:
    """The files whose hashes are part of a config's identity (resolve: spec["files"]), for an expanded endpoint:
    a llama-server's model (every shard of a split GGUF) and the .gguf files in its args (--mmproj, a draft model);
    a command endpoint's hash_files."""
    if ep.get("type") == "llama-server":
        return [str(f) for f in _split_siblings(Path(ep["model"]))] + [str(a) for a in ep.get("args", [])
                                                                       if str(a).endswith(".gguf")]
    if ep.get("type") == "command":
        return sorted({str(f) for pat in ep.get("hash_files", []) for f in Path("/").glob(str(pat).lstrip("/"))})
    return []


def resolve(con, cfg: dict, store=True) -> dict:
    """Expand paths and add everything that identifies the config: file hashes, server build, argv. store=False:
    file hashes computed now are not cached (a read-only connection)."""
    cfg = expand(cfg)
    ep = cfg["endpoint"]
    spec = {"name": cfg["name"], "endpoint": ep, "sampling": cfg.get("sampling", {}),
            "request_extra": cfg.get("request_extra", {})}
    if "structured_output" in cfg:   # only when set, so configs without it keep their identity
        spec["structured_output"] = bool(cfg["structured_output"])
    if ep["type"] == "llama-server":
        model = Path(ep["model"])
        spec["files"] = [file_sha256(con, f, store) for f in identity_files(ep)]
        spec["server"] = _binary_info(ep["binary"])
        spec["argv"] = [ep["binary"], "-m", str(model), *map(str, ep.get("args", [])),
                        "--host", "127.0.0.1", "--port", str(ep.get("port", 5910))]
    elif ep["type"] == "command":
        # Any OpenAI-compatible server that evalkit starts itself (e.g. a transformers wrapper).
        spec["files"] = [file_sha256(con, f, store) for f in identity_files(ep)]
        spec["argv"] = [*map(str, ep["command"]), "--host", "127.0.0.1", "--port", str(ep.get("port", 5910))]
    return spec


# ---------- environment ----------

def _run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout.strip()
    except OSError:
        return None


def environment() -> dict:
    env = {"hostname": platform.node(), "kernel": platform.release(), "python": platform.python_version()}
    try:
        cpu = next(l for l in open("/proc/cpuinfo") if l.startswith("model name")).split(":", 1)[1].strip()
        mem = next(l for l in open("/proc/meminfo") if l.startswith("MemTotal")).split()[1]
        env.update(cpu=cpu, mem_gib=round(int(mem) / 2**20, 1))
        env["governor"] = Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor").read_text().strip()
    except (OSError, StopIteration):
        pass
    q = _run(["nvidia-smi", "--query-gpu=name,driver_version,memory.total,power.limit,pcie.link.gen.max,"
              "pcie.link.width.current,vbios_version", "--format=csv,noheader"])
    if q:
        env["gpus"] = [dict(zip(["name", "driver", "vram", "power_limit", "pcie_gen_max", "pcie_width", "vbios"],
                                [x.strip() for x in line.split(",")])) for line in q.splitlines()]
        cuda = re.search(r"CUDA Version:\s*([\d.]+)", _run(["nvidia-smi"]) or "")
        env["cuda_driver"] = cuda.group(1) if cuda else None
    return env


def environment_id(con) -> int:
    return db.upsert_hashed(con, "environment", None, environment())
