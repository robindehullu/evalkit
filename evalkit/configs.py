"""Configs (how answers are produced) and environment capture (what machine produced them).
The schema of a config file is `CONFIG` in evalkit/specs.py: unknown keys and wrong types are errors, checked when
the files are loaded and by `evalkit lint`.

configs/<name>.yaml
  description: ...
  engine: llama-server                  # which adapter runs it: evalkit/engines/
  build: ~/src/llama-serve/build/bin/llama-server
  model:
    file: ~/models/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf
    vision: ~/models/mmproj-Qwen4-35B-A3B-F16.gguf     # optional, the vision projector
    drafter: ~/models/mtp-....gguf                     # optional, a drafter in a file of its own
  settings:                             # the same words for every engine; what is left out is the engine's default
    context: 110592
    vision: cpu                         # gpu | cpu | off
    drafter: {type: mtp, max_tokens: 2}
    kv: q8_0
  args: [-ngl, auto, --jinja]           # what only this engine knows; never repeats a setting (lint)
  env: {NAME: value}                    # likewise, as environment variables
  port: 5910                            # default: site.toml. Not part of the identity.
  sampling: {temperature: 1.0, top_p: 0.95, top_k: 20, min_p: 0.0}
  structured_output: false              # optional opt-out: answer lines are enforced by grammar by default on
                                        # engines that take one (see evalkit/structured.py)
  effort: high                          # optional: how hard the model thinks when it is not asked, or "off". It only
                                        # describes, and is no part of the identity
  efforts: ["off", low, xhigh]          # optional: also run with these; each makes a config <name>-<effort>
  # or any OpenAI-compatible server evalkit starts with a command
  engine: command
  command: [python, server.py, --model, ...]           # evalkit adds --host and --port
  hash_files: [~/models/x/*.safetensors]               # the files that are part of the identity
  # or a server that already runs
  engine: external
  url: http://127.0.0.1:8080/v1
  served_model: gemma-4-26b

A config version's identity (db.config_hash) is everything `resolve` returns except `launch` and the engine's
build: the engine, the content of the files by role, the settings, args (in any order and spelling) and env, the sampling and the
request extras. `launch` is how this machine starts it (the exact command, host, port, file paths, and the files
an engine takes its settings from: `write`, Engine.launch_files).
"""
import glob
import os
import platform
import re
import subprocess
from pathlib import Path

import yaml

from . import db, engines, hw, site_config, specs, support


def expand(x):
    if isinstance(x, str) and ("~" in x or "$" in x):
        return os.path.expandvars(os.path.expanduser(x))
    if isinstance(x, list):
        return [expand(i) for i in x]
    if isinstance(x, dict):
        return {k: expand(v) for k, v in x.items()}
    return x


def load_models(root: Path) -> dict:
    """models.yaml `models`; SpecError for a wrong `languages` (specs.check_models)."""
    p = root / "models.yaml"
    models = ((yaml.safe_load(p.read_text()) or {}).get("models") or {}) if p.exists() else {}
    specs.raise_if(specs.check_models(models))
    return models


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
    """The name a config is shown with, everywhere: the weights it runs, as model, quant and mode (Qwen4-35B-A3B IQ4_XS,
    Dory-2.0-4B BF16 · 2 loops). How it is run (the engine, where a table lives, a cache) is left out,
    and so are what the setup cannot take (the pages show an icon after the name, so two model variants can have the
    same name: variant) and whether it thinks (its effort, "off" when it does not). A study tunes one of these names (explore.variants). `info.mode` is for real variations of
    the model's behaviour, never an engine and never thinking on or off. `info.label` overrides the name. A config made for a further effort (with_efforts) has
    that effort at the end, except "off": without thinking the model keeps its plain name."""
    info = cfg.get("info") or {}
    effort = f" · {cfg['effort']}" if cfg.get("effort_of") and cfg["effort"] != "off" else ""
    if info.get("label"):
        return str(info["label"]) + effort
    if not info.get("model"):
        return cfg["name"]
    quant = str(info.get("quant") or "").removeprefix("UD-")
    name = " ".join(x for x in (model_display(info["model"], models), quant) if x)
    return name + (f" · {info['mode']}" if info.get("mode") else "") + effort


def variant(cfg: dict, models: dict) -> tuple[str, bool]:
    """A config's model variant: its name and whether it takes images. Setups of the same weights that agree on both are
    one variant, at whatever effort they ask, without thinking ("off") included. A setup that takes no images is a
    variant of its own, since it cannot be asked the image questions. The views have the same rule (config_variant)."""
    plain = {**cfg, "name": cfg.get("effort_of") or cfg["name"], "effort_of": None}
    return display_name(plain, models), support.config_support(cfg, models)["vision"]


def request_fields(spec: dict, sampling: dict | None = None) -> dict:
    """What a setup puts on every chat request of a task: its sampling, then `sampling` (a suite's), then its
    request_extra."""
    return {**spec.get("sampling", {}), **(sampling or {}), **spec.get("request_extra", {})}


def with_efforts(cfg: dict) -> list[dict]:
    """A config file's own config and one for each of its `efforts`: <name>-<effort>, the same setup that asks for that effort
    in every request, with `effort_of` naming the file's config. So a model is tuned in one file, needs one server for all
    its efforts, and each has answers of its own.
    Off is asked with `enable_thinking: false` alone: every chat template here that has a switch takes it, and one that also
    gets an effort can refuse the two (Qwen4's does)."""
    out = [cfg]
    for e in cfg.get("efforts") or []:
        extra = cfg.get("request_extra") or {}
        kwargs = {k: v for k, v in (extra.get("chat_template_kwargs") or {}).items() if k != "reasoning_effort"}
        kwargs.update({"enable_thinking": False} if e == "off" else {"reasoning_effort": e})
        made = {k: v for k, v in cfg.items() if k not in ("efforts", "imported")}   # imported answers are the file's own
        out.append({**made, "name": f"{cfg['name']}-{e}", "effort": e, "effort_of": cfg["name"],
                    "request_extra": {**extra, "chat_template_kwargs": kwargs}})
    return out


def _files(base: Path, archived: bool):
    """(file, whether it is archived) of every config file."""
    for d, arch in ((base / "configs", False), (base / "configs" / "archive", True)):
        if archived or not arch:
            yield from ((f, arch) for f in sorted(d.glob("*.yaml")))


def load_all(root: Path, archived: bool = True) -> dict:
    """Every config by name, with its role in c["status"]:
    - preferred: the setup to use for its model variant (model + quant), chosen with the evidence its `preferred:`
      note names (a study, a comparison run);
    - archived: configs/archive/<name>.yaml, kept with all its answers for reference and traceability, but not
      queued or shown by default; its `archived:` note says why and what replaced it;
    - test: evalkit's own test setups (`test:` note): runnable, never on the leaderboards;
    - active: everything else (models that have only one setup, or have not been compared yet).
    A model variant (variant) has one config that heads it: its only config that is not archived or test, or
    else the preferred one among setups still being compared (lint checks it).
    A file with `efforts` gives a config for each (with_efforts), of the file's status.
    Every file is checked against its schema (evalkit/specs.py); specs.SpecError lists all the problems."""
    out, made, errs, base = {}, [], [], site_config.files_root(root)
    for f, arch in _files(base, archived):
        c = yaml.safe_load(f.read_text())
        bad = specs.check_config(c, f"{f.relative_to(base)}", stem=f.stem)
        errs += bad
        if bad:
            continue
        c.setdefault("name", f.stem)
        c["status"] = ("archived" if arch else "test" if c.get("test") else
                       "preferred" if c.get("preferred") else "active")
        out[c["name"]], *more = with_efforts(c)
        made += more
    for c in made:
        if c["name"] in out:
            errs.append(f"config {c['name']}: a file has this name, and `efforts` of {c['effort_of']} makes a config of the"
                        " same name: rename the file or leave the effort out")
        out.setdefault(c["name"], c)
    specs.raise_if(errs)   # every file is checked first, so one run lists all the problems
    return out


_names = {}   # (path, size, mtime) of a config file: the names of its configs


def names(root: Path) -> list[str]:
    """The names of the configs that are not archived, sorted, for a list that is read often: a file is read again only when it changed.
    A file that is not right gives its own name alone; load_all says what is wrong with it."""
    out = []
    for f, _ in _files(site_config.files_root(root), archived=False):
        st = f.stat()
        key = (str(f), st.st_size, st.st_mtime_ns)
        if key not in _names:
            try:
                c = yaml.safe_load(f.read_text())
            except yaml.YAMLError:
                c = None
            good = not specs.check_config(c, f.name, stem=f.stem)
            _names[key] = [x["name"] for x in with_efforts({**c, "name": f.stem})] if good else [f.stem]
        out += _names[key]
    return sorted(set(out))


class CannotRun(ValueError):
    """This config may not be run: it is archived, the name is unknown, or the suite sets the effort it differs in."""


def may_run(cfg: dict) -> bool:
    """Whether a config may be run: every status `load_all` gives except archived. Test configs run; they stay off
    the leaderboards. The queue, `evalkit run` and the dashboard all ask this."""
    return cfg.get("status") != "archived"


def runnable(root: Path, name: str) -> dict:
    """The config `name` if it may run; CannotRun otherwise (unknown, or archived)."""
    cfgs = load_all(root)
    if name not in cfgs:
        raise CannotRun(f"unknown config {name!r}; known: {', '.join(n for n, c in cfgs.items() if may_run(c))}")
    if not may_run(cfgs[name]):
        raise CannotRun(f"config {name!r} is archived (configs/archive/): kept for reference only;"
                        " move it back to configs/ to run it again")
    return cfgs[name]


def check_suite_effort(cfg: dict, parts: list[dict]):
    """CannotRun when a config made for a further effort would run a suite that sets its own (params.reasoning_effort): the
    suite's wins in every request, so its answers would be those of the file's own config again. parts: suites.parts."""
    own = [p["name"] for p in parts if p["params"].get("reasoning_effort")]
    if cfg.get("effort_of") and own:
        raise CannotRun(f"{', '.join(own)} sets its own effort, so {cfg['name']} would answer it as {cfg['effort_of']} does:"
                        f" run {cfg['effort_of']}")


# ---------- file hashes (cached; hashes known from the model lists in site.toml are trusted: verified at download) ----------

def _known_hashes() -> dict:
    known = {}
    for pattern in site_config.get().model_hash_lists:
        for f in map(Path, glob.glob(os.path.expanduser(pattern))):
            for line in f.read_text().splitlines():
                parts = line.split()
                if len(parts) == 4:
                    known[parts[1]] = (int(parts[2]), parts[3])
    return known


def file_sha256(con, path: str, store=True) -> dict:
    """sha256 of a file, from the cache in table file_hash (by path, size and mtime) or the model lists (site.toml), else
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


def identity_paths(cfg: dict) -> list[str]:
    """The files on this machine a config's identity depends on, for an expanded yaml: the ones whose content is
    hashed, and the engine's program."""
    eng = engines.of(cfg)
    return [p for _, p in eng.files(cfg)] + eng.program(cfg)


def resolve(con, cfg: dict, store=True) -> dict:
    """The exact setup a config yaml stands for on this machine: {name, engine, what identifies it ..., launch}; see
    the module docstring. store=False: file hashes computed now are not cached (a read-only connection)."""
    cfg = expand(cfg)
    eng = engines.of(cfg)
    files = sorted(({"role": role, **file_sha256(con, path, store)} for role, path in eng.files(cfg)),
                   key=lambda f: (f["role"], f["sha256"]))
    spec = {"name": cfg["name"], "engine": eng.name, **eng.own(cfg)}
    parts = {"build": eng.build(cfg), "settings": eng.settings(cfg), "env": eng.env(cfg),
             "files": [{k: f[k] for k in ("role", "size", "sha256")} for f in files]}
    spec.update({k: v for k, v in parts.items() if v})
    spec.update(sampling=cfg.get("sampling", {}), request_extra=cfg.get("request_extra", {}))
    if "structured_output" in cfg:   # only when set, so configs without it keep their identity
        spec["structured_output"] = bool(cfg["structured_output"])
    spec["launch"] = {}
    if eng.managed:
        site = site_config.get()
        host, port = site.server_host, cfg.get("port", site.server_port)
        spec["launch"] = {"argv": eng.argv(cfg, host, port), "env": eng.launch_env(cfg), "host": host, "port": port,
                          "files": files, **({"load_timeout": cfg["load_timeout"]} if "load_timeout" in cfg else {}),
                          **({"write": w} if (w := eng.launch_files(cfg)) else {})}
    return spec


# ---------- environment ----------

def environment() -> dict:
    env = {"hostname": platform.node(), "kernel": platform.release(), "python": platform.python_version()}
    try:
        cpu = next(l for l in open("/proc/cpuinfo") if l.startswith("model name")).split(":", 1)[1].strip()
        mem = hw.meminfo_kib()["MemTotal"]
        env.update(cpu=cpu, mem_gib=round(mem / 2**20, 1))
        env["governor"] = Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor").read_text().strip()
    except (OSError, StopIteration, KeyError):
        pass
    gpus = hw.gpu_inventory()
    if gpus:
        env["gpus"] = gpus
        env["cuda_driver"] = hw.cuda_driver_version()
    return env


def environment_id(con) -> int:
    return db.upsert_hashed(con, "environment", None, environment())
