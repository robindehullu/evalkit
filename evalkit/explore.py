"""Exploration studies: find the fastest way to run one model locally, without adding configs to the leaderboards.

A study (explore/<name>.yaml) tunes one model variant (configs.display_name: model, quant, mode): one base config per
group, an engine or base setup of those weights, and every combination of the options on its axes: where a table
lives, a cache size, a server flag. Candidates are compared only within their group. Other quants are other studies:
a smaller quant trades accuracy for speed, which a pick by speed and RAM cannot weigh. For each candidate, in every
round:

  1. the page cache of its model files is emptied (cold start, no root needed: posix_fadvise DONTNEED), then its
     server is started: load time, idle memory, how much of each model file sits in RAM, the GPU/CPU split
  2. one short first answer (the cost of a cold start on the first request); in a study whose objective is `turn`,
     then the turn probe (`turn_probe`: new code on a cached code prefix at agent depth, and code back), and steps
     3 and 4 come after step 6
  3. decode probes: the questions of suite SPEED_SUITE (speed-memory), greedy (temperature 0), `decode_tokens`
     each, `reps` times. They are part of the run's probe settings (`speed_prompts`), so of the study's hash
  4. one long answer of `long_tokens`
  5. prompt processing at the depths the objective reads (`depths`, in tokens; natural text from the long-context
     tasks, prompt cache off), with a short answer at that depth
  6. the check within the round (`cut`, racing with `ignore_ram` only): a candidate that cannot win stops here
  7. next-token distributions (`dist`), then prompt processing at the other depths
  8. memory again at the end: peak RSS split into anonymous (the process's own) and file-backed (mapped model
     files, reclaimable), system RAM in use, model-file residency
  9. the long-context recall task, in round 1, for a candidate that changes the positions (and its reference)

Rounds interleave the candidates (round 2 runs them in reverse order) so drift such as heat or other load does not
favour one candidate. Studies race (`race: true`, the default): after each round, candidates that cannot win stop.
A candidate that matches a simpler one (fewer options changed from the reference) on speed and RAM within noise,
with the same answers, is a duplicate; one that another candidate beats on speed or RAM without losing on the other
is dominated. With `ignore_ram: true` RAM counts in neither: a duplicate matches on speed, and only a clearly faster
candidate dominates. Only the rest, the reference always among them, run the next round. With `ignore_ram: true` a
loser also stops within its round, at step 6: in stage 1 of a planned study when it is not clearly faster than the
reference (it can neither win nor be combined), otherwise when a trusted candidate beats it (`beaten_by`, the race's
rule). Its round counts; what it skips (steps 7 and 9) only matters for a candidate that may win. With `ignore_ram:
true` and enough history of the engine (`group_noise`), a later round runs only for the candidates it can move across
a decision (`near_boundary`), with the reference first to check for drift (`reference_moved`); after the last stage the
candidate the pick prefers gets its rounds (`_pick_rounds`). A group whose only candidate left is its reference runs
no more rounds.

Quality is judged against the group's reference, never on generated answers alone (one different token changes
every word after it). The verdict per candidate (`judge`):
  - same: the reference's setup, or (llama.cpp) next-token distributions within `kl_max` of the reference's;
  - holds: its score on a fixed text (evalkit/scoring.py) is not worse beyond the margin, and the difference plus
    the margin stays within `loss_max`;
  - differs: worse beyond the margin; or a free check failed where the reference's did not (an answer is empty,
    reaches its max_tokens, or repeats itself in a loop); or it changes the KV cache, the context or the position
    setup and fails the long-context recall task the reference passes (a score on ordinary text misses that damage);
  - not measured: no score yet ("pending" while it can still be scored), or a margin too wide to say.
Only `same` and `holds` may win, push another out or be combined; so may `not measured` when every option of the
candidate only moves data (kind `data`). Scoring comes after the last stage, in ranking order: the best candidate
first, stopping at the first that holds; a combination that fails gets its single options scored, so the report names
the one that costs quality. A score is kept per setup and text, so the reference is scored once, also for later
studies (`--new` scores again).

The pick per group: among the candidates still in the race, comparing speeds over the rounds they both ran, the
best by the study's `objective` (the weighted geometric mean of its speeds against the
reference's: `{decode: 1.0, prefill: {16384: 0.5}}`; or `{turn: ...}`, the time of an agent turn, `merit`; without
one, the decode speed), within TIE the one holding the
least RAM (with `ignore_ram`, the one changing the fewest options), within `ram_budget_gib` and at least
`min_context`. With `anchor: <group>`, every group's pick is compared with that group's pick on the score: the
engines of one variant, after each is tuned.

A study either lists `axes` (a grid: every combination, as below) or `consider` (a planned study, see
evalkit/explore_plan.py): options from explore/options/<engine>.yaml that can matter for the model and the
machine, chosen from facts measured before any start, tried one at a time and then combined only when each helped.
Prefer planned studies; a grid is for when the options' effects are unknown.

Results go to explore_run / explore_candidate / explore_measure (SCHEMA.md), not to sample: no config versions,
no leaderboard rows. `evalkit explore NAME` runs or resumes the study (a resumed study skips candidate rounds it
has), `evalkit explore NAME --report` shows the comparison and the pick per group.

explore/<name>.yaml
  description: ...
  groups:                       # compared separately; each from a config in configs/
    iq4xs: {base: qwen4-35b-a3b-iq4xs-ngram-iq4nl-ram}
    q4kxl: {base: qwen4-35b-a3b-q4kxl-ngram-iq4nl-ram, change: {settings: {vision: cpu}}}
  axes:                         # every combination of one option per axis is a candidate (a group's own `axes` add
                                # axes for that group only; an axis `reference` does not name is at its first level)
    table:
      nl-ram: {set: {--lazy-mode: "off"}, remove: [--ple]}
      nl-ssd: {set: {--lazy-mode: "on"}, remove: [--ple]}
    moe_cache:
      none: {remove: [--moe-cache-mib]}
      2g: {set: {--moe-cache-mib: "2048"}}
  reference: {table: nl-ram, moe_cache: none}   # answers are compared with this candidate of each group
  exclude: [{table: nl-ssd, moe_cache: 2g}]      # optional: combinations to skip; `group: iq4xs` in an entry
                                                 # limits it to that group (an axis that matters for one size only)
  rounds: 2
  race: true                    # default; false runs every candidate every round
  probe: {decode_tokens: 1024, long_tokens: 4096, reps: 2, depths: [4096, 16384, 32768], cold: true}

A change: `settings` {context, vision, drafter, kv} sets a config's settings (null removes one); for what only the
engine knows, `set` {flag: value} replaces an argument's value or adds it (null removes it), `remove` [flags] drops
arguments with their value, `add` [...] appends some, and `env` {name: value} sets variables (null removes one);
`model` swaps the model file, or with a mapping its parts ({drafter: file}); `build` runs another build of the
engine (a path, as in a config), to compare two builds before `evalkit builds accept` (evalkit/builds.py).
"""
import ctypes
import dataclasses
import http.client
import itertools
import json
import math
import mmap
import os
import statistics
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path

import yaml

from . import code_state, configs, db, engines, explore_plan, hw, runner, runqueue, scoring, server_args, specs

MAX_FAILED = 3  # candidate rounds failing one after another: something is wrong beyond one candidate, stop


# ---------- study files ----------

def load_all(root: Path, check=True) -> dict:
    """Every study by name. check: the option catalogue and every study against their schemas (spec_errors);
    SpecError lists the problems of all files."""
    out = {}
    for f in sorted((root / "explore").glob("*.yaml")):
        s = yaml.safe_load(f.read_text())
        s.setdefault("name", f.stem)
        out[s["name"]] = s
    if check:
        specs.raise_if(spec_errors(root, out, configs.load_all(root)))
    return out


def spec_errors(root: Path, studies: dict, cfgs: dict | None) -> list[str]:
    """The option catalogues (explore/options/<engine>.yaml) and the studies against their schemas
    (explore_plan.check_catalogue, check_study). cfgs: configs.load_all, or None when a config file is broken: the
    groups' base configs are not checked then."""
    errs, cats = [], explore_plan.catalogues(root)
    for engine, cat in cats.items():
        errs += explore_plan.check_catalogue(cat, engine)
    sound = bool(cats) and not errs   # studies are checked against the options only when those are sound
    for study in studies.values():
        own = explore_plan.check_study(study, explore_plan.study_options(study, cats, cfgs) if sound else None, cfgs)
        errs += own or _limit_errors(study, cfgs)
    return errs


def _limit_errors(study: dict, cfgs: dict | None) -> list[str]:
    """What the study schema cannot check, as it needs PROBE and the base configs: the objective's prefill depths
    are depths the study measures, probe settings `turn` go with a `turn` objective, and no group's base setup has
    less context than `min_context` or than the turn probe needs."""
    where, errs = f"study {study.get('name')}", []
    params = probe_params(study)
    depths = params["depths"]
    if (study.get("probe") or {}).get("turn") and "turn" not in params:
        errs.append(f"{where}.probe.turn: only a study whose objective is `turn` runs the turn probe")
    for d in ((study.get("objective") or {}).get("prefill") or {}):
        if d not in depths:
            errs.append(f"{where}.objective.prefill: depth {d} is not one the study measures ({', '.join(map(str, depths))})")
    t = params.get("turn")
    if (study.get("min_context") or t) and cfgs is not None:
        for g, grp in study["groups"].items():
            if grp["base"] not in cfgs:
                continue
            base = apply_change(cfgs[grp["base"]], grp.get("change"))
            ctx = engines.of(base).settings(base).get("context")
            if t and ctx and t["depth"] + t["new_tokens"] + t["out_tokens"] + 512 > ctx:
                errs.append(f"{where}.groups.{g}: base {grp['base']} has {ctx} tokens of context, too few for the"
                            f" turn probe ({t['depth']} + {t['new_tokens']} + {t['out_tokens']} tokens and 512 spare)")
            if study.get("min_context") and ctx is not None and ctx < study["min_context"]:
                errs.append(f"{where}.groups.{g}: base {study['groups'][g]['base']} has {ctx} tokens of context, less"
                            f" than min_context {study['min_context']}")
    return errs


PROBE = {"kl_positions": 256, "kl_top": 20, "kl_max": 0.003, "decode_tokens": 1024, "long_tokens": 4096, "reps": 2, "depths": [4096, 16384, 32768], "cold": True,
         "reasoning_effort": "low", "seed": 42, "score_text": scoring.VERSION, "loss_max": 0.05}
# Probe settings that judge quality without changing what the rounds measure: left out of the study's hash, so a
# study whose quality settings change continues its run. (score_positions: a cap on the positions scored.)
JUDGING = ("kl_", "score_", "loss_max")
FIRST_TOKENS = PREFILL_TOKENS = 64   # max_tokens of the first answer and of the answer at each prefill depth
# The turn probe of a study whose objective is `turn` (probe settings `turn`): a code prefix of about `depth` tokens
# read once and kept in the prompt cache, then `new_tokens` of new code on top of it and an answer of up to
# `out_tokens`. Part of the probe settings, and so of the study's hash, only in such a study.
TURN = {"depth": 32768, "new_tokens": 2048, "out_tokens": 512}
CODE_CHARS_PER_TOKEN = 3.0   # how much code text one token is, roughly: what sizes the turn probe's prefix


def probe_params(study: dict) -> dict:
    """A study's probe settings: PROBE with the study's `probe` over it, and `turn` (TURN with the study's over it)
    when its objective is `turn`, else none."""
    params = {**PROBE, **(study.get("probe") or {})}
    params.pop("turn", None)
    if ((study.get("objective") or {}).get("turn")):
        params["turn"] = {**TURN, **((study.get("probe") or {}).get("turn") or {})}
    return params
# Another build counts as the same setup (evalkit/builds.py) only with predictions within PROBE's kl_max **and** the
# same most likely token at this share of the positions. Stricter than a study's SAME: there a candidate becomes a
# config version of its own, here the new build's answers join the old build's under one version.
BUILD_TOP1 = 0.99


def change_args(args: list, ch: dict) -> list:
    """Engine arguments after a change's remove, set and add. Flags match in any spelling (-lzm, --lazy-mode)."""
    args = [str(a) for a in args]
    for flag in ch.get("remove", []):
        args = server_args.drop(args, str(flag))
    for flag, value in (ch.get("set") or {}).items():
        args = server_args.drop(args, str(flag)) if value is None else server_args.put(args, str(flag), value)
    return args + [str(a) for a in ch.get("add", [])]


def apply_change(cfg: dict, ch: dict | None) -> dict:
    """A copy of a config after one change (see the module docstring)."""
    cfg, ch = json.loads(json.dumps(cfg)), ch or {}
    args = change_args(cfg.get("args") or [], ch)
    if args or "args" in cfg:
        cfg["args"] = args
    if ch.get("build"):
        cfg["build"] = ch["build"]
    parts = {k: ch[k] for k in ("settings", "env", "model") if ch.get(k)}
    if isinstance(parts.get("model"), str):
        parts["model"] = {"file": parts["model"]}
    for key, new in parts.items():
        merged = _merged(cfg.get(key) or {}, new)
        if merged or key in cfg:
            cfg[key] = merged
    return cfg


def _merged(old: dict, new: dict) -> dict:
    """old with new laid over it: null removes a key, and a mapping (a drafter) is changed key by key."""
    out = {**old, **{k: _merged(old[k], v) if isinstance(v, dict) and isinstance(old.get(k), dict) else v
                     for k, v in new.items()}}
    return {k: v for k, v in out.items() if v is not None}


def setup_text(cfg: dict) -> str:
    """A candidate's setup on one line: its settings, arguments and variables."""
    return " ".join([*(f"{k}={json.dumps(v) if isinstance(v, dict) else v}" for k, v in (cfg.get("settings") or {}).items()),
                     *map(str, cfg.get("args") or []), *(f"{k}={v}" for k, v in (cfg.get("env") or {}).items())])


def candidates(study: dict, cfgs: dict) -> list[dict]:
    """[{group, name, axes, cfg, is_reference}] in run order: per group, every combination of its axes (the study's
    and the group's own). The reference of a group is the combination `reference` names; an axis it does not name is
    at its first level, and an axis the group lacks is left out. A study without `reference` has none."""
    def excluded(group, c):
        return any(all(str({**c, "group": group}.get(k)) == str(v) for k, v in ex.items())
                   for ex in study.get("exclude") or [])
    named = {k: str(v) for k, v in (study.get("reference") or {}).items()}
    out = []
    for group in study["groups"]:
        axes = {**(study.get("axes") or {}), **(study["groups"][group].get("axes") or {})}
        names = list(axes)
        combos = [dict(zip(names, vals)) for vals in itertools.product(*(list(axes[a]) for a in names))] or [{}]
        ref = {a: named.get(a, str(next(iter(axes[a])))) for a in names} if named else {}
        base = group_base(study, cfgs, group)
        for c in (c for c in combos if not excluded(group, c)):
            cfg = base
            for ch in [None, *(axes[a][v] for a, v in c.items())]:
                cfg = apply_change(cfg, ch)
            name = "-".join(str(v) for v in c.values()) or "base"
            cfg["name"] = f"explore-{study['name']}-{group}-{name}"
            out.append({"group": group, "name": name, "axes": c, "cfg": cfg,
                        "is_reference": int(bool(named) and all(str(c.get(k)) == v for k, v in ref.items()))})
    return out


# ---------- page cache: empty it before a cold start, and measure what sits in it ----------

_libc = ctypes.CDLL("libc.so.6", use_errno=True)
_libc.mmap.restype = ctypes.c_void_p
_libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
_libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
_libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_ubyte)]


def evict(path) -> None:
    """Drop a file's clean pages from the page cache (works without root when no process maps the file)."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(fd)


def resident_mib(path) -> int | None:
    """How much of a file is in the page cache now (mincore), in MiB."""
    try:
        size = os.path.getsize(path)
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return None
    page, chunk, total = mmap.PAGESIZE, 1 << 30, 0
    try:
        for off in range(0, size, chunk):
            ln = min(chunk, size - off)
            addr = _libc.mmap(None, ln, mmap.PROT_READ, mmap.MAP_SHARED, fd, off)
            if addr in (None, ctypes.c_void_p(-1).value):
                return None
            try:
                n = (ln + page - 1) // page
                vec = (ctypes.c_ubyte * n)()
                if _libc.mincore(addr, ln, vec) != 0:
                    return None
                total += sum(b & 1 for b in vec)
            finally:
                _libc.munmap(addr, ln)
    finally:
        os.close(fd)
    return total * page // 2**20


def server_pid(srv):
    """The model server's process id (runner.Server keeps it as .pid, older versions only as .proc)."""
    return getattr(srv, "pid", None) or (srv.proc.pid if getattr(srv, "proc", None) else None)


def model_files(spec: dict) -> list[str]:
    return [f["path"] for f in spec["launch"].get("files", [])]


# ---------- memory snapshot ----------

def proc_mem(pid) -> dict:
    out = {}
    try:
        for line in open(f"/proc/{pid}/status"):
            k = line.split(":")[0]
            if k in ("VmRSS", "RssAnon", "RssFile"):
                out[k] = int(line.split()[1]) // 1024
    except OSError:
        pass
    return {"rss_mib": out.get("VmRSS"), "rss_anon_mib": out.get("RssAnon"), "rss_file_mib": out.get("RssFile")}


def server_mem(pid) -> dict:
    """proc_mem of every process of a model server, summed (runner.server_processes: Strata's engine is a child)."""
    mems = [proc_mem(p) for p in runner.server_processes(pid) or [pid]]
    return {k: sum(m[k] for m in mems if m[k] is not None) if any(m[k] is not None for m in mems) else None
            for k in ("rss_mib", "rss_anon_mib", "rss_file_mib")}


def system_ram_used_mib():
    try:
        return hw.ram_used_mib()
    except (OSError, KeyError, ValueError):
        return None


def vram_used_mib():
    try:
        return sum(hw.gpu_memory_used(timeout=10))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def snapshot(srv, spec) -> dict:
    files = {Path(p).name: resident_mib(p) for p in model_files(spec)}
    return {**server_mem(server_pid(srv)), "ram_used_mib": system_ram_used_mib(), "vram_mib": vram_used_mib(),
            "resident_mib": sum(v for v in files.values() if v) if files else None,
            "extra": {"resident_by_file": files}}


# ---------- prompts ----------

SPEED_SUITE = "speed-memory"   # the decode probes ask this suite's questions


def speed_prompts(root: Path) -> list[list[str]]:
    """[name, prompt] of each decode probe: the questions of SPEED_SUITE as the model receives them, named by the last
    part of their task id. A root without that suite is a KeyError and a suite without questions a ValueError: a
    study without decode probes would rank on the long answer alone. `run` records them in the run's probe settings,
    so a run continues only with the prompts it started with."""
    from . import suites, tasks
    index = tasks.index(root, check=False)
    ids = suites.resolve(SPEED_SUITE, suites.load_all(root, check=False), index)["task_ids"]
    if not ids:
        raise ValueError(f"suite {SPEED_SUITE} has no questions for the decode probes")
    path = {t["task_id"]: root / t["path"] for t in index}
    return [[i.split(".")[-1], tasks.render_prompt(tasks.read_spec(path[i], root, check=False),
                                                   lambda name, f=path[i]: (f / name).read_text())] for i in ids]


LONG_PROMPT = ("Write a detailed history of computing, from mechanical calculators to today's GPUs, in clear "
               "sections with headings. Be thorough.")


def code_text(root: Path) -> str:
    """Code for the turn probe: the agent harness's files (harnesses/h2h), one after another with their names, as an
    agent reads a project. They change only with a new version of the agent tasks."""
    parts = [f"### {f.name}\n{f.read_text()}" for f in sorted((root / "harnesses" / "h2h").glob("*.py"))]
    return "\n\n".join(parts) or "\n\n".join(f"def f{i}(x):\n    return x * {i} + {i % 7}\n" for i in range(4000))


def long_text(root: Path) -> str:
    """Natural text for the prompt-processing probes: the long-context tasks' documents, one after another."""
    parts = [p.read_text() for p in sorted((root / "tasks" / "long_context").glob("*/prompt.md"))]
    return "\n\n".join(parts) or ("The quick brown fox jumps over the lazy dog. " * 20000)


# ---------- quality: next-token distributions on a fixed text ----------
#
# Greedy answers are too blunt to compare setups: one rounding difference flips one token and every word after it
# differs, so a setup that only moves computation (an expert cache, CPU vs GPU kernels) looks as different as one
# that changes the weights. Instead: feed every candidate the same fixed text (the long-context documents) and
# read its next-token distribution (top kl_top tokens) at kl_positions positions, one position per request with the
# prompt cache on, so each request computes one new token. Against the reference: mean KL divergence and how often
# the most likely token is the same. Rounding noise gives a KL of ~1e-4; a different quantisation of the weights,
# 1e-3 and up (Q8_0 vs BF16 ~1e-3, a 4-bit quant ~1e-2).

KL_WARMUP = 32   # tokens of context before the first measured position
# What makes a probe an error row instead of a crash: the server failed the request or answered something evalkit
# cannot read (runner.AnswerError). Anything else is a bug and crashes.
PROBE_ERRORS = (runner.AnswerError,)
# What makes a candidate round "failed" (it stops racing) instead of a crash: its server would not start, its
# requests failed (two in a row end the round: ServerDown), or reading its process state failed.
CANDIDATE_ERRORS = (runner.ServerStartError, runner.ServerDown, runner.AnswerError, OSError)


def _post_json(url, body, timeout=120):
    """POST body, the JSON reply. The same request path as the runner, so a full context is ContextFull."""
    return runner._post(url, body, timeout)


def distributions(srv, root, positions, top, seed=0) -> dict:
    base = srv.base
    text = long_text(root)[: (positions + KL_WARMUP) * 8]
    r = _post_json(base + "/tokenize", {"content": text, "add_special": True})
    if not isinstance(r, dict) or "tokens" not in r:
        raise runner.RequestRefused(f"/tokenize answered without tokens: {db.jdump(r)[:200]}")
    toks = r["tokens"]
    if toks and isinstance(toks[0], dict):
        toks = [t["id"] for t in toks]
    toks = toks[: KL_WARMUP + positions]
    ids, lps = [], []
    for k in range(KL_WARMUP, len(toks)):
        r = _post_json(base + "/completion", {"prompt": toks[:k], "n_predict": 1, "n_probs": top, "temperature": 0.0,
                                              "seed": seed, "cache_prompt": True, "return_tokens": False})
        try:
            tl = r["completion_probabilities"][0]["top_logprobs"]
        except (KeyError, IndexError, TypeError):
            raise runner.RequestRefused(f"the reply has no top_logprobs: {db.jdump(r)[:200]}") from None
        ids.append([t["id"] for t in tl])
        lps.append([round(t["logprob"], 5) for t in tl])
    return {"warmup": KL_WARMUP, "tokens": toks[KL_WARMUP:], "ids": ids, "logprobs": lps}


def kl_compare(ref: dict, cand: dict) -> dict | None:
    """Mean KL(reference || candidate) over the positions both measured, from top-k lists: the candidate's
    probability of a token outside its own top-k is taken as its k-th probability (an upper bound, so the KL is
    slightly understated), and the mass outside the reference's top-k is one more bucket. Plus how often the most
    likely token is the same."""
    if not ref or not cand or ref.get("tokens") != cand.get("tokens"):
        return None
    kls, same = [], 0
    for ri, rl, ci, cl in zip(ref["ids"], ref["logprobs"], cand["ids"], cand["logprobs"]):
        if not ri or not ci:
            continue
        top = lambda ids, lps: sorted(zip(ids, lps), key=lambda x: -x[1])   # most likely first, as scoring.kl reads
        kls.append(scoring.kl(top(ri, rl), top(ci, cl)))
        same += ri[0] == ci[0]
    if not kls:
        return None
    kls.sort()
    return {"kl": sum(kls) / len(kls), "kl_p99": kls[min(len(kls) - 1, int(len(kls) * 0.99))],
            "top1_same": same / len(kls), "n": len(kls)}


def measure_dist(pr, srv, root, params):
    t0 = time.time()
    try:
        d = distributions(srv, root, params["kl_positions"], params["kl_top"], params.get("seed", 0))
        pr.store({"probe": "dist", "rep": 1, "status": "ok", "started_at": t0, "wall_s": round(time.time() - t0, 1),
                  "prompt_tokens": len(d["ids"]), "extra": d})
        print(f"    dist: {len(d['ids'])} positions in {time.time() - t0:.0f}s", flush=True)
    except PROBE_ERRORS as e:
        pr.store({"probe": "dist", "rep": 1, "status": "error", "started_at": t0, "wall_s": round(time.time() - t0, 1),
                  "error": f"{type(e).__name__}: {e}"[:2000]})
        print(f"    dist: failed: {type(e).__name__}: {e}"[:300], flush=True)


# ---------- the long-context recall task: for options that change the KV cache, the context or positions ----------
#
# A score on ordinary text cannot clear such an option: most of a text can be predicted from nearby words, so damage
# far back in the context does not show (PLAN-explore-quality.md, section 3). The candidate, and its group's
# reference, answer the suite's recall task in round 1 of their speed rounds, after the end snapshot (its long prompt
# must not count in the RAM held), and pass or fail it by the task's own grader.

RECALL_SUITE = "long-context-recall-64k"
RECALL_CONTEXT = 65536   # the context the task needs: a setup with less does not run it


def changes_positions(cfg: dict, ref: dict) -> bool:
    """Whether a candidate's KV cache type, context or position setup (Engine.position_setup) differs from its
    reference's."""
    eng, ref_eng = engines.of(cfg), engines.of(ref)
    if eng is not ref_eng:
        return True
    a, b = eng.settings(cfg), eng.settings(ref)
    return any(a.get(k) != b.get(k) for k in ("kv", "context")) or eng.position_setup(cfg) != eng.position_setup(ref)


def recall_task(root: Path) -> tuple[dict, dict]:
    """(task spec, suite params) of the recall task: the one task of RECALL_SUITE, with that suite's params."""
    from . import suites, tasks
    suite = suites.load_all(root, check=False)[RECALL_SUITE]
    (task_id,) = suite["tasks"]
    folder = next(root / t["path"] for t in tasks.index(root, check=False) if t["task_id"] == task_id)
    return tasks.read_spec(folder, root, check=False), dict(suite.get("params") or {})


def measure_recall(pr, srv, spec, root):
    """Answer the recall task once and store whether it passed (probe `recall`; extra: task, score, passed and the
    grader's details). A failed request is an error row: no verdict either way."""
    from . import graders, harness
    t0 = time.time()
    ctx = _ctx(spec)
    if ctx and ctx < RECALL_CONTEXT:
        print(f"    recall: skipped, context is {ctx}", flush=True)
        return
    tspec, params = recall_task(root)
    row = {"probe": "recall", "rep": 1, "started_at": t0}
    try:
        _, rec, failure = harness.run(root, srv, spec, tspec, params, 1)
        sample = runner.harness_row(rec, failure)
        if sample["status"] != "ok":
            raise runner.RequestRefused(f"the recall task ended on an error: {sample['error_detail']}"[:2000])
        gspec = tspec["grader"]
        score, passed, details = graders.REGISTRY[gspec["type"]](sample, None, gspec)
        row.update(status="ok", text=sample["content"], prompt_tokens=sample["prompt_tokens"],
                   gen_tokens=sample["gen_tokens"],
                   extra={"task": tspec["id"], "score": score, "passed": bool(passed), "details": details})
        print(f"    recall: {'passed' if passed else 'FAILED'} ({score:.0%})", flush=True)
    except PROBE_ERRORS as e:
        row.update(status="error", error=f"{type(e).__name__}: {e}"[:2000])
        print(f"    recall: failed: {type(e).__name__}: {e}"[:300], flush=True)
    row["wall_s"] = round(time.time() - t0, 1)
    pr.store(row)


# ---------- one candidate round ----------

class Probe:
    def __init__(self, con, srv, spec, cand_id, rnd, params):
        self.con, self.srv, self.spec, self.cand_id, self.rnd, self.p = con, srv, spec, cand_id, rnd, params

    def body(self, prompt, max_tokens, cache_prompt=True):
        b = {"messages": [{"role": "user", "content": prompt}], "max_tokens": max_tokens, "temperature": 0.0,
             "seed": self.p["seed"], **self.spec.get("request_extra", {})}
        if self.p.get("reasoning_effort"):
            b["chat_template_kwargs"] = {"reasoning_effort": self.p["reasoning_effort"]}
        if not cache_prompt:
            b["cache_prompt"] = False
        return b

    def ask(self, probe, prompt, max_tokens, rep=1, cache_prompt=True):
        sampler = runner.Sampler(server_pid(self.srv))
        sampler.start()
        t0 = time.time()
        row = {"probe": probe, "rep": rep, "started_at": t0}
        try:
            r = self.srv.chat(self.body(prompt, max_tokens, cache_prompt), timeout=1800)
            try:
                msg, tm = r["choices"][0]["message"], r.get("timings", {})
            except (KeyError, IndexError, TypeError):
                raise runner.RequestRefused(f"the reply has no message: {db.jdump(r)[:200]}") from None
            content, reasoning = runner.split_think(msg.get("content"), msg.get("reasoning_content"))
            row.update(status="ok", prompt_tokens=tm.get("prompt_n"), prompt_tps=tm.get("prompt_per_second"),
                       gen_tokens=tm.get("predicted_n"), gen_tps=tm.get("predicted_per_second"),
                       draft_n=tm.get("draft_n"), draft_accepted=tm.get("draft_n_accepted"),
                       text=((reasoning or "") + "\n</think>\n" + (content or "")) if reasoning else (content or ""))
        except runner.AnswerError as e:
            row.update(status="error", error=f"{type(e).__name__}: {e}"[:2000])
        finally:
            sampler.stop()
        c = sampler.columns()
        row.update(wall_s=round(time.time() - t0, 2), vram_mib=c["vram_peak_mib"], rss_mib=c["rss_peak_mib"],
                   ram_used_mib=c["ram_used_peak_mib"], gpu_power_avg_w=c["gpu_power_avg_w"])
        self.store(row)
        return row

    def store(self, row):
        row = dict(row)
        if isinstance(row.get("extra"), dict):
            row["extra"] = db.jdump(row["extra"])
        row.update(candidate_id=self.cand_id, round=self.rnd)
        cols = ",".join(row)
        self.con.execute(f"INSERT INTO explore_measure({cols}) VALUES ({','.join('?' * len(row))})", list(row.values()))
        self.con.commit()


def run_candidate(con, root, spec, cand_id, rnd, params, label, recall=False, lead=(), check=None, skip=()):
    """One round of one candidate. recall: answer the long-context recall task too (round 1 only). lead: the prefill
    depths the study's objective reads (objective_depths); they run right after the decode probes, before the other
    probes. check: called once those probes are stored (`cut`); a reason it returns ends the round there: the end
    snapshot is stored, so the round counts, and the candidate leaves the race with that reason (out_after_round,
    out_reason), without `dist`, the other depths or the recall task. skip: prefill depths this round leaves out
    (`_Rounds.skip`)."""
    files = model_files(spec)
    pr = None
    if params.get("cold", True):
        if hasattr(runner, "stop_kept"):
            runner.stop_kept(root / "data")   # a kept server maps the files: it would keep them cached
        for f in files:
            evict(f)
    cold = {Path(f).name: resident_mib(f) for f in files}
    t0 = time.time()
    try:
        with runner.Server(spec, root / "data" / "logs", con=con) as srv:
            pr = Probe(con, srv, spec, cand_id, rnd, params)
            snap = snapshot(srv, spec)
            snap["extra"].update(buffers=srv.engine.buffers(srv.log), resident_before_start=cold, server_log=str(srv.log))
            pr.store({"probe": "load", "rep": 1, "status": "ok", "started_at": t0, "load_s": srv.load_s,
                      "wall_s": srv.load_s, **snap})
            print(f"  {label} round {rnd}: up in {srv.load_s}s, RSS {snap['rss_mib']} MiB "
                  f"(own {snap['rss_anon_mib']}), VRAM {snap['vram_mib']} MiB, model files in RAM {snap['resident_mib']} MiB", flush=True)
            errors = 0

            def ask(*a, **k):
                nonlocal errors
                r = pr.ask(*a, **k)
                errors = errors + 1 if r["status"] == "error" else 0
                note = f"{r.get('gen_tps') or 0:.1f} tok/s" if r["status"] == "ok" else r["error"][:160]
                if r["status"] == "ok" and r["probe"].startswith("prefill"):
                    note = f"prompt {r['prompt_tokens']} tok at {r['prompt_tps'] or 0:.0f} tok/s, then " + note
                print(f"    {r['probe']} rep{r['rep']}: {note}", flush=True)
                if errors >= 2:
                    raise runner.ServerDown(f"two probes in a row failed, last: {r['error'][:300]}")
                return r

            ctx = _ctx(spec)

            def decode():
                for rep in range(1, params["reps"] + 1):
                    for name, prompt in params["speed_prompts"]:
                        ask(f"decode:{name}", prompt, params["decode_tokens"], rep)
                ask("long", LONG_PROMPT, params["long_tokens"])

            ask("first", "Say hello in one short sentence.", FIRST_TOKENS)
            if params.get("turn"):   # the objective reads only the turn: the decode probes come after the check
                turn_probe(pr, ask, params["turn"], code_text(root), ctx)
            else:
                decode()
            text = long_text(root)

            def prefill(depth):
                if ctx and depth + 512 > ctx:
                    print(f"    prefill {depth}: skipped, context is {ctx}", flush=True)
                    return
                chunk = text
                while len(srv.engine.tokenize(spec, [chunk], srv.base)[0]) < depth:
                    chunk += "\n\n" + text
                chunk = srv.engine.prefix_by_tokens(spec, chunk, depth, srv.base)
                if not srv.engine.cache_control:   # a first line no prompt had: nothing of it can be in the cache
                    chunk = f"Document {uuid.uuid4().hex}\n\n{chunk}"
                ask(f"prefill:{depth}", chunk + "\n\nIn one sentence: what kind of document is this?", PREFILL_TOKENS,
                    cache_prompt=False)

            first = [d for d in params["depths"] if d in lead]
            for depth in first:
                prefill(depth)
            why = check() if check else None
            if why is None:
                if params.get("turn"):
                    decode()
                if params.get("kl_positions") and srv.engine.distributions:
                    measure_dist(pr, srv, root, params)
                for depth in params["depths"]:
                    if depth not in first and depth not in skip:
                        prefill(depth)
                left = [d for d in params["depths"] if d in skip and d not in first]
                if left:
                    print(f"    prefill {', '.join(map(str, left))}: left out, as no decision reads them: measured for"
                          " the reference and in a candidate's rounds after its first", flush=True)
            snap = snapshot(srv, spec)
            if why is not None:   # stored with the end snapshot in one transaction: a resumed study sees both or neither
                con.execute("UPDATE explore_candidate SET out_after_round=?, out_reason=? WHERE id=?"
                            " AND out_after_round IS NULL", (rnd, why, cand_id))
            pr.store({"probe": "end", "rep": 1, "status": "ok", "started_at": time.time(), **snap})
            if why is not None:
                print(f"    out: {why}", flush=True)
            elif recall and rnd == 1:
                measure_recall(pr, srv, spec, root)
        return "ok"
    except CANDIDATE_ERRORS as e:
        print(f"  {label} round {rnd}: failed: {type(e).__name__}: {e}", flush=True)
        (pr or Probe(con, None, spec, cand_id, rnd, params)).store(
            {"probe": "load" if pr is None else "abort", "rep": 1, "status": "error", "started_at": t0,
             "error": f"{type(e).__name__}: {e}"[:2000], "wall_s": round(time.time() - t0, 1)})
        return "blocked" if isinstance(e, runner.PortBusy) else "error"


TURN_ASK = ("\n\nAbove are the files of a project and, last, a new file. Rewrite the new file's longest function"
            " with type hints and a docstring, and show the full new function.")


def turn_probe(pr, ask, turn, code, ctx):
    """An agent turn: `turn:prefix` reads a code prefix of about turn["depth"] tokens with the prompt cache on (its
    first line is new, so nothing of it is cached before), then `turn` sends that prefix again with about
    turn["new_tokens"] of new code and asks for code back, up to turn["out_tokens"]. Its prompt speed is the new
    input's on top of the cached prefix, its decode speed the answer's at that depth (explore.merit). Skipped when
    the context cannot hold it; an error when the server did not reuse the prefix (it computed more than twice the
    new tokens), since that measures a cold prompt instead."""
    if ctx and turn["depth"] + turn["new_tokens"] + turn["out_tokens"] + 512 > ctx:
        print(f"    turn: skipped, context is {ctx}", flush=True)
        return
    size = lambda tokens: int(tokens * CODE_CHARS_PER_TOKEN)
    need = size(turn["depth"]) + size(turn["new_tokens"])
    text = code
    while len(text) < need:
        text += "\n\n" + code
    prefix = f"Session {uuid.uuid4().hex}: the project's files.\n\n" + text[:size(turn["depth"])]
    new = text[size(turn["depth"]):need]
    r = ask("turn:prefix", prefix, 1)
    if r["status"] != "ok":
        return
    r = ask("turn", prefix + "\n\n### new_file.py\n" + new + TURN_ASK, turn["out_tokens"])
    if r["status"] == "ok" and r["prompt_tokens"] and r["prompt_tokens"] > 2 * turn["new_tokens"]:
        pr.con.execute("UPDATE explore_measure SET status='error', error=? WHERE candidate_id=? AND round=?"
                       " AND probe='turn' AND rep=1",
                       (f"the server computed {r['prompt_tokens']} prompt tokens for {turn['new_tokens']} new ones:"
                        " it did not reuse the cached prefix", pr.cand_id, pr.rnd))
        pr.con.commit()
        print("    turn: the cached prefix was not reused, so this is no agent turn", flush=True)


def _ctx(spec):
    return (spec.get("settings") or {}).get("context")


# ---------- a study ----------

def study_hash(study, params):
    """What makes measurements comparable: the probe settings and each group's base setup. Axes, exclusions,
    rounds and racing are left out, so changing them continues the same run: candidates are matched by their
    setup (config hash), so a measured setup is never run again under a new name, and setups no longer in the
    study file are reported as dropped."""
    return db.sha({"probe": {k: v for k, v in params.items() if not k.startswith(JUDGING)},
                   "groups": {g: {"base": v["base"], "change": v.get("change")} for g, v in study["groups"].items()}})


def run(con, root: Path, name: str, rounds=None, only=None, new=False, dry_run=False, survey=False, notes=None,
        lease=None):
    """Run or continue a study. dry_run: show the candidates and change nothing. survey (with dry_run): for a
    planned study, make the survey (stops a kept server, runs llama-fit-params) to show the plan; writes nothing
    but the GPU lease it holds meanwhile.

    A run or a survey holds the GPU lease (runqueue.gpu_lease): `lease` when the caller holds it, else its own, or
    it refuses (runqueue.GpuBusy). A plain dry run takes none."""
    if lease is None and (survey or not dry_run):
        with runqueue.gpu_lease(db.db_path(con), "survey" if dry_run else "study",
                                queue_item_id=runqueue.queue_item_env()) as own:
            return run(con, root, name, rounds, only, new, dry_run, survey, notes, lease=own)
    studies = load_all(root)
    if name not in studies:
        raise KeyError(f"unknown study {name}; known: {', '.join(studies) or 'none (explore/*.yaml)'}")
    study = studies[name]
    params = {**probe_params(study), "speed_prompts": speed_prompts(root)}
    rounds = rounds or study.get("rounds", 2)
    cfgs = configs.load_all(root)
    planned = explore_plan.is_planned(study)
    h = study_hash(study, params)
    prev = None if new else con.execute(
        "SELECT id, spec FROM explore_run WHERE study=? AND study_hash=? AND status!='done' ORDER BY id DESC LIMIT 1",
        (name, h)).fetchone()
    if not prev and not new and not dry_run:   # a run started before this hash rule (2026-12-14): same probe and groups
        for r in con.execute("SELECT id, spec FROM explore_run WHERE study=? AND status!='done' ORDER BY id DESC",
                             (name,)).fetchall():
            old = json.loads(r["spec"])
            if study_hash(old, old.get("probe") or {}) == h:
                con.execute("UPDATE explore_run SET study_hash=? WHERE id=?", (h, r["id"]))
                prev = r
                break
    # the objective as this run uses it: a turn objective's mix is read once and kept (explore_plan.run_objective)
    study = {**study, "objective": json.loads(prev["spec"]).get("objective") if prev else
             explore_plan.run_objective(con, study)}
    if prev:
        study = with_stored_limits(study, json.loads(prev["spec"]))
    if (study["objective"] or {}).get("turn"):
        print(f"study {name}: objective: {explore_plan.turn_text(study['objective']['turn'])}", flush=True)
    facts = plan_notes = priors = None
    if planned:   # decide what to try from the facts, measured once per run (a resumed run keeps its plan)
        prev_spec = json.loads(prev["spec"]) if prev else {}
        facts = prev_spec.get("facts")
        if facts is None and dry_run and not survey:   # the survey needs the GPU to itself
            consider = study["consider"] if isinstance(study["consider"], str) else ", ".join(study["consider"])
            print(f"study {name}: planned (considers {consider}) in groups {', '.join(study['groups'])}; the"
                  " candidates come from a survey of the GPU and the model files, which a dry run does not make."
                  f" `evalkit explore {name} --survey` makes it and shows the plan (it stops a kept server and runs"
                  " llama-fit-params: use it when the GPU is free)", flush=True)
            return None
        if facts is None:
            runner.stop_kept(root / "data")   # a kept server holds VRAM the survey would count
            facts = explore_plan.survey(study, cfgs, root)
            lease.check()   # the survey has no boundary inside: another process took the GPU meanwhile, stop here
        if prev_spec.get("facts") is not None:   # a resumed run: the priors it started with (none in older runs)
            priors = prev_spec.get("priors") or {}
        else:   # what the matching earlier studies on this GPU did with each option (read only)
            priors = explore_plan.history_priors(con, study, cfgs, facts, root,
                                                 explore_plan.gpu_names(configs.environment()))
        p = explore_plan.plan(study, cfgs, facts, root, priors)
        cands, plan_notes = p["candidates"], p["notes"]
        online = {g: explore_plan.online_priors(p["options"][g], study, facts[g]) for g in facts}
        for line in explore_plan.describe(facts, plan_notes, priors, online):
            print(line, flush=True)
    else:
        cands = candidates(study, cfgs)
    if only:
        cands = [c for c in cands if c["group"] in only or f"{c['group']}/{c['name']}" in only]
    n = len(cands) * rounds
    per_group = {}
    for c in cands:
        if engines.of(c["cfg"]).scores:
            per_group[c["group"]] = per_group.get(c["group"], 0) + 1
    scored = scored_estimate(per_group, bool(study.get("anchor")))
    print(f"study {name}: {len(cands)} candidates in {len({c['group'] for c in cands})} groups x {rounds} rounds "
          f"= {n} server starts, then about {scored} scored setups (~{eta_s(n, scored) // 60} min)"
          + (", with stage 2 between them: combinations of the options that help on their own" if planned else ""),
          flush=True)
    refs = {c["group"]: c["cfg"] for c in cands if c["is_reference"]}
    for c in cands:
        ref = refs.get(c["group"])
        c["recall"] = bool(ref) and not c["is_reference"] and changes_positions(c["cfg"], ref)
        print(f"  {c['group']}/{c['name']}{' (reference)' if c['is_reference'] else ''}"
              f"{' (+ recall task)' if c['recall'] else ''}: " + setup_text(c["cfg"]), flush=True)
    _recall_references(cands)
    if dry_run:
        return None
    if prev:
        run_id = prev["id"]
        con.execute("UPDATE explore_run SET status='running', finished_at=NULL WHERE id=?", (run_id,))
        print(f"continuing exploration run {run_id}", flush=True)
    else:
        code = code_state.code_state()
        if code["dirty"]:
            print(f"warning: evalkit's code has uncommitted changes; this study records commit {code['commit']}"
                  f" + changes {code['diff_sha'][:12]}", flush=True)
        env_id = configs.environment_id(con)
        gpus = explore_plan.gpu_names(json.loads(con.execute("SELECT spec FROM environment WHERE id=?",
                                                             (env_id,)).fetchone()[0]))
        spec = {**study, "probe": params, "variant": next(iter(variants(study, cfgs)), None),
                **({"facts": facts, "plan": plan_notes, "priors": priors} if planned else {}),
                # the history adaptive rounds read, as it stood when the run started (explore_plan.engine_noise)
                "noise": {"gpus": gpus, "min_candidates": explore_plan.NOISE_MIN,
                          "engines": explore_plan.engine_noise(con, gpus)},
                **({"score_fresh": True} if new else {})}   # --new: scores made before this run do not count
        run_id = con.execute(
            "INSERT INTO explore_run(study, study_hash, spec, environment_id, evalkit_commit, evalkit_dirty,"
            " evalkit_diff_sha, argv, notes, started_at, status, rounds, queue_item_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (name, h, db.jdump(spec), env_id, code["commit"], code["dirty"], code["diff_sha"],
             db.jdump(sys.argv), notes, time.time(), "running", rounds, lease.queue_item_id)).lastrowid
    con.commit()
    rspec = {**json.loads(con.execute("SELECT spec FROM explore_run WHERE id=?", (run_id,)).fetchone()[0]),
             "race": study.get("race", True)}
    if rounds > 1:
        for g, eng in {c["group"]: c["cfg"]["engine"] for c in cands}.items():
            print(f"rounds after the first, {g}: {rounds_note(rspec, eng)}", flush=True)
    lease.attach(explore_run_id=run_id)
    status = "interrupted"
    try:
        status = _run_stage(con, root, run_id, study, cands, 1, rounds, params, drop=not only, lease=lease)
        if planned and status == "done":
            stored = json.loads(con.execute("SELECT spec FROM explore_run WHERE id=?", (run_id,)).fetchone()[0])
            c2, n2 = explore_plan.combine(stored, cfgs, facts, root, cands, summary(con, run_id))
            if only:
                c2 = [c for c in c2 if c["group"] in only]
            for g, x in n2.items():
                helped = ", ".join(f"{o} ({', '.join(l)})" for o, l in x["helped"].items()) or "none"
                print(f"stage 2, {g}: helped on their own: {helped}; {x['combinations']} combination(s)"
                      + (f", the first {x['combinations'] - x['capped']} tried" if x["capped"] else ""), flush=True)
            spec = json.loads(con.execute("SELECT spec FROM explore_run WHERE id=?", (run_id,)).fetchone()[0])
            con.execute("UPDATE explore_run SET spec=? WHERE id=?", (db.jdump({**spec, "stage2": n2}), run_id))
            con.commit()
            for c in c2:
                c["recall"] = c["group"] in refs and changes_positions(c["cfg"], refs[c["group"]])
            if c2:
                status = _run_stage(con, root, run_id, study, c2, 2, rounds, params, drop=not only, lease=lease)
            cands = cands + c2
        if status == "done" and rounds > 1:
            status = _pick_rounds(con, root, run_id, study, list(dict.fromkeys(c["group"] for c in cands)), rounds,
                                  params, lease=lease)
        if status == "done":
            status = _score_stage(con, root, run_id, study, cands, params, lease=lease)
    finally:
        con.execute("UPDATE explore_run SET status=?, finished_at=? WHERE id=?", (status, time.time(), run_id))
        con.commit()
    return run_id


def variants(study, cfgs) -> dict:
    """{model variant: [groups]}: the variant (configs.display_name: model, quant, mode) of each group's base config
    after its change. A study covers one (specs checks it). Groups whose base is unknown or names no model
    (`info.model`, so no variant is known) are left out."""
    out = {}
    for g, grp in study["groups"].items():
        base = cfgs.get(grp.get("base"))
        if base is not None and (base.get("info") or {}).get("model"):
            out.setdefault(configs.display_name(apply_change(base, grp.get("change"))), []).append(g)
    return out


def group_base(study, cfgs, group) -> dict:
    """A copy of a group's base config with the group's own `change` applied."""
    g = study["groups"][group]
    if g["base"] not in cfgs:
        raise KeyError(f"group {group}: unknown base config {g['base']}")
    base = cfgs[g["base"]]
    if not engines.of(base).studies:
        raise ValueError(f"group {group}: studies cannot change the setup of base {g['base']} (engine {base['engine']})")
    return apply_change(base, g.get("change"))


STAGE2_ESTIMATE = 2   # combinations a planned study's stage 2 is assumed to try per group (at most 8 are ever tried)
SCORE_ESTIMATE = 2    # setups scored per group whose engine scores: the reference and the best candidate, typically
SCORE_S = 90          # s per scored setup: a start and the text (llama.cpp ~1.5-2 min, Strata and QEngine ~1 min)


def scored_estimate(candidates_per_group: dict, anchor=False) -> int:
    """Setups scored after the speed rounds: per group whose engine scores, SCORE_ESTIMATE (or as many candidates as
    it has); a group of the reference alone scores nothing, unless an anchor compares its pick."""
    return sum(min(SCORE_ESTIMATE, n) if n > 1 else int(anchor) for n in candidates_per_group.values())


def estimate(study, cfgs, root: Path | None = None) -> dict:
    """{starts, scored, eta_s}: the server starts of the speed rounds (estimate_starts) and the setups scored after
    them (scored_estimate; a planned study's groups count as having several candidates)."""
    starts = estimate_starts(study, cfgs, root)
    scores = lambda g: engines.of(cfgs[study["groups"][g]["base"]]).scores
    if explore_plan.is_planned(study):
        per_group = {g: SCORE_ESTIMATE for g in study["groups"] if scores(g)}
    else:
        per_group = {}
        for c in candidates(study, cfgs):
            if scores(c["group"]):
                per_group[c["group"]] = per_group.get(c["group"], 0) + 1
    scored = scored_estimate(per_group, bool(study.get("anchor")))
    return {"starts": starts, "scored": scored, "eta_s": eta_s(starts, scored)}


def estimate_starts(study, cfgs, root: Path | None = None) -> int:
    """Server starts of the speed rounds before racing: a grid study's candidates x rounds; for a planned study an
    upper bound, as the plan needs the survey: per group the reference and every level of every option the study
    considers (read from the option catalogue under `root`), plus a few stage-2 combinations."""
    rounds = study.get("rounds", 2)
    if explore_plan.is_planned(study):
        if root is None:
            raise ValueError("estimating a planned study needs the repo root, to read its option catalogue")
        cats = explore_plan.catalogues(root)
        return rounds * sum(explore_plan.stage1_candidates(study, cats.get(cfgs[g["base"]]["engine"]) or {})
                            + STAGE2_ESTIMATE for g in study["groups"].values())
    return len(candidates(study, cfgs)) * rounds


def _register(con, run_id, study, cands, stage, drop=True):
    """Candidate rows for one stage: matched by setup (config hash), so renamed candidates keep their measurements;
    with `drop`, this stage's candidates no longer in the study are marked dropped."""
    ids = {}
    for c in cands:
        con.commit()   # resolving can hash a model file for minutes: hold no write lock meanwhile
        spec = configs.resolve(con, c["cfg"])
        h_cfg = db.setup_hash(spec)
        # the same setup measured before in this run, maybe under another name (an axis was dropped or renamed)
        row = con.execute("SELECT id, name FROM explore_candidate WHERE explore_run_id=? AND grp=? AND hash=?",
                          (run_id, c["group"], h_cfg)).fetchone()
        if not row:   # the name is taken by a different setup: that one leaves the study under a new name
            con.execute("UPDATE explore_candidate SET name = name || '@' || id WHERE explore_run_id=? AND grp=?"
                        " AND name=?", (run_id, c["group"], c["name"]))
        if row and row["name"] != c["name"]:
            print(f"  {c['group']}/{row['name']} is now called {c['name']}: its measurements are kept", flush=True)
        if row:
            con.execute("UPDATE explore_candidate SET name=?, axes=?, is_reference=?, stage=?, rationale=? WHERE id=?",
                        (c["name"], db.jdump(c["axes"]), c["is_reference"], stage, c.get("rationale"), row["id"]))
        ids[(c["group"], c["name"])] = (row["id"] if row else con.execute(
            "INSERT INTO explore_candidate(explore_run_id, grp, name, axes, is_reference, base_config, hash, spec,"
            " stage, rationale) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (run_id, c["group"], c["name"], db.jdump(c["axes"]), c["is_reference"], study["groups"][c["group"]]["base"],
             h_cfg, db.jdump(spec), stage, c.get("rationale"))).lastrowid, spec)
    # setups measured earlier that the study file no longer has: kept in the report, out of the race and the pick
    keep = [cid for cid, _ in ids.values()]
    if drop and keep:
        for r in con.execute(f"SELECT id, grp, name FROM explore_candidate WHERE explore_run_id=? AND out_after_round"
                             f" IS NULL AND COALESCE(stage, 1)=? AND id NOT IN ({','.join('?' * len(keep))})",
                             (run_id, stage, *keep)).fetchall():
            done = con.execute("SELECT MAX(round) FROM explore_measure WHERE candidate_id=? AND probe='end'",
                               (r["id"],)).fetchone()[0] or 0
            con.execute("UPDATE explore_candidate SET out_after_round=?, out_reason=?, is_reference=0 WHERE id=?",
                        (done, "dropped from the study file", r["id"]))
            print(f"  {r['grp']}/{r['name']}: dropped from the study file (its {done} round(s) stay in the report)",
                  flush=True)
    con.commit()
    return ids


def _run_stage(con, root, run_id, study, cands, stage, rounds, params, drop=True, lease=None) -> str:
    """The rounds of one stage, raced at every round boundary and after the last round. Round 1 runs every candidate;
    a later round, in reverse order, runs those still in the race (a group whose only candidate left is its reference
    runs no more rounds). For a group whose engine has enough history (`group_noise`), its reference runs first, then
    only the candidates one more round could move across a decision (`near_boundary`), or all of them when the
    reference moved more than the noise (`reference_moved`). Between candidates it stops when another process took the
    GPU lease (runqueue.LeaseLost) or, for a queue item, when the queue is on hold."""
    ids = _register(con, run_id, study, cands, stage, drop)
    rspec = {**json.loads(con.execute("SELECT spec FROM explore_run WHERE id=?", (run_id,)).fetchone()[0] or "{}"),
             "race": study.get("race", True)}
    race, tag = rspec["race"], f"stage {stage} " if stage > 1 else ""
    lead = objective_depths(study.get("objective"))
    # stage 1 of a planned study tries one option at a time: one that does not help on its own is out (`cut`)
    one_at_a_time = explore_plan.is_planned(study) and stage == 1
    engine = {c["group"]: ids[(c["group"], c["name"])][1].get("engine") for c in cands}
    noise = {g: group_noise(rspec, e) for g, e in engine.items()}
    keys = explore_plan.objective_speeds(rspec.get("objective"))
    runs = _Rounds(con, root, run_id, params, lease, f"{tag}", len(cands) * rounds, study, race)
    for rnd in range(1, rounds + 1):
        order = cands if rnd % 2 else cands[::-1]
        chosen = None   # candidate ids that run this round; None: every candidate not out of the race
        if race and rnd > 1:
            eliminate(con, run_id, rnd - 1)   # once per round boundary; decisions are stored
            s, chosen = summary(con, run_id, max_round=rnd - 1), set()
            for g in dict.fromkeys(c["group"] for c in cands):
                mine = {ids[(c["group"], c["name"])][0] for c in cands if c["group"] == g}
                rows = s["groups"][g]["rows"]
                left = [r for r in rows if r["candidate_id"] in mine and r["out_after_round"] is None]
                others = [r for r in left if not r["is_reference"]]
                if not others:
                    if left:
                        print(f"round {rnd}, {g}: only the reference is left, it runs no more rounds", flush=True)
                    continue
                if noise[g] is None:
                    chosen |= {r["candidate_id"] for r in left}
                    continue
                ref = _reference(left)
                if ref is not None:   # first: whether the machine drifted since round 1
                    c = next(c for c in cands if ids[(c["group"], c["name"])][0] == ref["candidate_id"])
                    if runs.one(rnd, c, ids, None, lead) == "failed":
                        return "failed"
                    chosen.add(ref["candidate_id"])
                moved = ref and reference_moved(con, ref["candidate_id"], rnd, rspec["noise"]["engines"][engine[g]],
                                                keys)
                again = [r for r in others if moved or (
                    r["rounds"] == rnd - 1 and near_boundary(r, rows, noise[g], ram=False, one_at_a_time=one_at_a_time))]
                chosen |= {r["candidate_id"] for r in again}
                rest = [r["name"] for r in others if r not in again]
                print(f"round {rnd}, {g}: " + (f"the reference's {moved}: every candidate runs again" if moved else
                      f"{len(again)} run again, near a decision{': ' if again else ''}"
                      + ", ".join(r["name"] for r in again)
                      + (f"; {len(rest)} need no round {rnd} (far from every decision by more than the engine's"
                         f" noise, {noise[g]:.1%}): " + ", ".join(rest) if rest else "")), flush=True)
        for c in order:
            cid = ids[(c["group"], c["name"])][0]
            if chosen is not None and cid not in chosen:
                continue
            check = (lambda cid=cid, rnd=rnd: cut(con, run_id, cid, rnd, one_at_a_time)) \
                if race and not c.get("is_reference") else None
            if runs.one(rnd, c, ids, check, lead) == "failed":
                return "failed"
    if race:
        eliminate(con, run_id, rounds)   # the last round decides too: the next stage builds on what is left
    return "done"


class _Rounds:
    """Runs candidate rounds one at a time and counts the ones that fail in a row (MAX_FAILED). In a study that races,
    a candidate's first round leaves out the deep prefill depths (`deep_depths`): no decision reads them, and most
    candidates run one round only. The reference measures them in every round, and a candidate in its rounds after the
    first, which adaptive rounds give to the pick and to a candidate near a decision."""

    def __init__(self, con, root, run_id, params, lease, tag, total, study=None, race=True):
        self.con, self.root, self.run_id, self.params, self.lease, self.tag, self.total = \
            con, root, run_id, params, lease, tag, total
        self.deep = deep_depths(params["depths"], (study or {}).get("objective")) if race else []
        self.queued = runqueue.queue_item_env() is not None   # a queue item's process stops between candidates on a hold
        self.i = self.failed_in_a_row = 0

    def skip(self, rnd, c) -> list[int]:
        """The prefill depths round rnd of candidate c leaves out."""
        return self.deep if rnd == 1 and not c.get("is_reference") else []

    def one(self, rnd, c, ids, check=None, lead=()) -> str | None:
        """Round rnd of candidate c (`ids` from _register), unless it was done in an earlier, interrupted invocation
        or the candidate is out of the race. "failed" when the stage must stop."""
        con = self.con
        cid, spec = ids[(c["group"], c["name"])]
        if con.execute("SELECT 1 FROM explore_measure WHERE candidate_id=? AND round=? AND probe='end'",
                       (cid, rnd)).fetchone():
            return None   # done in an earlier, interrupted invocation (failed rounds are tried again)
        out = con.execute("SELECT out_after_round FROM explore_candidate WHERE id=?", (cid,)).fetchone()[0]
        if out is not None and out < rnd:
            return None
        _between(con, self.run_id, self.lease, self.queued)
        con.execute("DELETE FROM explore_measure WHERE candidate_id=? AND round=?", (cid, rnd))  # a half round
        con.commit()   # before the server starts: an open write would lock out the lease's renewal for minutes
        self.i += 1
        print(f"[{self.tag}{self.i}/{self.total}] {c['group']}/{c['name']} round {rnd}", flush=True)
        res = run_candidate(con, self.root, spec, cid, rnd, self.params, f"{c['group']}/{c['name']}",
                            recall=c.get("recall", False), lead=lead, check=check, skip=self.skip(rnd, c))
        self.failed_in_a_row = self.failed_in_a_row + 1 if res != "ok" else 0
        if res == "blocked" or self.failed_in_a_row >= MAX_FAILED:
            print(f"stopped: {'the server port is taken' if res == 'blocked' else f'{self.failed_in_a_row} candidate rounds in a row failed'}"
                  " (see the errors above); run the study again to continue", flush=True)
            return "failed"
        return None


def _pick_rounds(con, root, run_id, study, groups, rounds, params, lease=None) -> str:
    """After the last stage, in the groups that ran adaptive rounds (`group_noise`): the candidate the pick prefers
    (`ranking`, before quality is known) runs every round, and so does one that one more round could make the
    preferred one (`near_boundary` on the pick). The reference does not run again. Repeated until no such candidate
    lacks a round; then the race runs once more on what was measured."""
    rspec = {**json.loads(con.execute("SELECT spec FROM explore_run WHERE id=?", (run_id,)).fetchone()[0] or "{}"),
             "race": study.get("race", True)}
    runs, tried = _Rounds(con, root, run_id, params, lease, "pick ", 0, study, rspec["race"]), set()
    lead = objective_depths(study.get("objective"))
    while True:
        s, todo = summary(con, run_id), []
        for g in groups:
            rows = s["groups"].get(g, {}).get("rows", [])
            cands = {r["candidate_id"]: r for r in rows}
            specs_ = {r["id"]: json.loads(r["spec"]) for r in con.execute(
                f"SELECT id, spec FROM explore_candidate WHERE id IN ({','.join('?' * len(cands))})", list(cands))}
            engine = next((sp.get("engine") for sp in specs_.values()), None)
            n = group_noise(rspec, engine)
            if n is None:
                continue
            top = decisions(rows, ram=False, race=False, pick_of=rspec)[-1]
            for r in rows:
                nxt = (r["candidate_id"], r["rounds"] + 1)
                if r["is_reference"] or r["out_after_round"] is not None or not r["rounds"] or r["rounds"] >= rounds \
                        or nxt in tried:
                    continue
                if r["candidate_id"] == top or near_boundary(r, rows, n, ram=False, race=False, pick_of=rspec):
                    todo.append((g, r, specs_[r["candidate_id"]], nxt, r["candidate_id"] == top))
        if not todo:
            break
        for g, r, spec, (cid, rnd), is_top in todo:
            tried.add((cid, rnd))
            runs.total += 1
            print(f"pick, {g}: {r['name']} runs round {rnd}"
                  + (" (what the pick prefers)" if is_top else " (one round could make it the pick)"), flush=True)
            if runs.one(rnd, {"group": g, "name": r["name"]}, {(g, r["name"]): (cid, spec)}, lead=lead) == "failed":
                return "failed"
        if rspec["race"]:
            eliminate(con, run_id, rounds)
    return "done"


def _recall_references(cands):
    """A group's reference answers the recall task too when one of its candidates does: the verdict compares them."""
    groups = {c["group"] for c in cands if c.get("recall")}
    for c in cands:
        if c["is_reference"] and c["group"] in groups:
            c["recall"] = True


def _between(con, run_id, lease, queued):
    """Between two server starts: stop when another process took the GPU lease (runqueue.LeaseLost) or, for a queue
    item, when the queue is on hold."""
    if lease is not None:
        lease.check()
    if queued and runqueue.on_hold(db.db_path(con)):
        print("queue on hold: stopping between candidates", flush=True)
        con.execute("UPDATE explore_run SET status='interrupted' WHERE id=?", (run_id,))
        con.commit()
        sys.exit(runqueue.HELD_RC)


def score_text(params, root: Path) -> "scoring.Text":
    """The text a study scores on: probe `score_text` (a version), at most `score_positions` positions, spread evenly
    over its segments. A cap keeps the text's hash: its positions are the start of the full text's."""
    text = scoring.load(params.get("score_text") or scoring.VERSION, root)
    cap = params.get("score_positions")
    if not cap:
        return text
    k = max(1, cap // len(text.segments))
    return dataclasses.replace(text, segments=tuple(dataclasses.replace(s, few=min(s.few, k), many=min(s.many, k))
                                                    for s in text.segments))


def score_one(con, root: Path, cand_id: int, spec: dict, cfg: dict, text, params) -> bool:
    """Score one setup and store it as a `score` row of its candidate (round 0; extra: scoring.Score.extra()). An
    engine that scores on its own server gets one, started for this alone; the others start their own program. A
    failure is an error row: the candidate stays not measured."""
    from .engines import ScoreError
    eng = engines.of(cfg)
    t0 = time.time()
    row = {"probe": "score", "rep": 1, "started_at": t0}
    logdir = root / "data" / "logs"
    con.commit()   # before anything starts: an open write would lock out the lease's renewal
    try:
        runner.stop_kept(root / "data")   # a kept server holds VRAM the scoring program needs
        if eng.scores_on_server:
            with runner.Server(spec, logdir, con=con) as srv:
                sc = scoring.score(cfg, logdir, base=srv.base, text=text)
        else:
            sc = scoring.score(cfg, logdir, text=text)
        row.update(status="ok", prompt_tokens=sc.positions, extra=sc.extra())
        print(f"    score: {sc.positions} positions in {time.time() - t0:.0f}s, mean {sc.mean():.4f}", flush=True)
    except (ScoreError, *CANDIDATE_ERRORS) as e:
        row.update(status="error", error=f"{type(e).__name__}: {e}"[:2000])
        print(f"    score: failed: {type(e).__name__}: {e}"[:300], flush=True)
    row["wall_s"] = round(time.time() - t0, 1)
    Probe(con, None, spec, cand_id, 0, params).store(row)
    return row["status"] == "ok"


def with_stored_limits(study: dict, stored: dict) -> dict:
    """A resumed study keeps `ignore_ram`, `min_context` and `ram_budget_gib` as the run stored them."""
    out = dict(study)
    for k in ("ignore_ram", "min_context", "ram_budget_gib"):
        if k in stored:
            out[k] = stored[k]
        else:
            out.pop(k, None)
    return out


def progress(con, run_id: int) -> dict:
    """Server starts of a study run: done (an `end` probe) and still to do, counting only the rounds the race
    will still run. A candidate the race stopped after round k counts k starts, not `rounds`."""
    run = con.execute("SELECT rounds FROM explore_run WHERE id=?", (run_id,)).fetchone()
    rounds = (run["rounds"] if run else 1) or 1
    cands = con.execute("SELECT id, out_after_round FROM explore_candidate WHERE explore_run_id=?", (run_id,)).fetchall()
    done = con.execute("SELECT COUNT(*) FROM (SELECT DISTINCT m.candidate_id, m.round FROM explore_measure m"
                       " JOIN explore_candidate c ON c.id = m.candidate_id WHERE c.explore_run_id=? AND m.probe='end')",
                       (run_id,)).fetchone()[0]
    total = 0
    for c in cands:
        total += c["out_after_round"] if c["out_after_round"] is not None else rounds
    return {"starts_done": done, "starts_total": total, "candidates": len(cands),
            "dropped": sum(1 for c in cands if c["out_after_round"] is not None)}


def _score_stage(con, root, run_id, study, cands, params, lease=None) -> str:
    """After the last stage, per group: score the candidates in ranking order, the best first, until one holds (or
    the reference is next: it wins). A combination that does not hold gets its single options scored, so the report
    names the one that costs quality. The reference is scored before the first candidate. A setup with a stored
    score on this text is not scored again, also from another run or study, unless the run was started with --new
    (then only its own scores count). With an `anchor`, every group's pick is scored too, and the anchor group's."""
    text = score_text(params, root)
    stored = json.loads(con.execute("SELECT spec FROM explore_run WHERE id=?", (run_id,)).fetchone()[0] or "{}")
    own = _own_scores(stored, run_id)
    cfg_of = {(c["group"], c["name"]): c["cfg"] for c in cands}
    specs_of = {r["id"]: json.loads(r["spec"]) for r in con.execute(
        "SELECT id, spec FROM explore_candidate WHERE explore_run_id=?", (run_id,))}
    queued, done = runqueue.queue_item_env() is not None, set()

    def ensure(group, r) -> bool:
        """A score of this setup on this text exists, or is made now."""
        if r["hash"] in done or any(x["text_hash"] == text.hash for x in _stored_scores(con, r["hash"], text.version, own)):
            return True
        cfg = cfg_of.get((group, r["name"]))
        if cfg is None or not engines.of(cfg).scores:
            return False   # no longer in the study file, or its engine cannot score
        _between(con, run_id, lease, queued)
        print(f"[score] {group}/{r['name']}", flush=True)
        if score_one(con, root, r["candidate_id"], specs_of[r["candidate_id"]], cfg, text, params):
            done.add(r["hash"])
            return True
        return False

    def group(g):
        return summary(con, run_id)["groups"][g]

    tried = set()
    for g in summary(con, run_id)["groups"]:
        while True:
            gs = group(g)
            ref = next((r for r in gs["rows"] if r["is_reference"]), None)
            budget = stored["ram_budget_gib"] * 1024 if stored.get("ram_budget_gib") else None
            nxt = None
            for r in ranking(gs["rows"], budget, stored.get("min_context"), ram_counts(stored), stored.get("objective")):
                if (ref and r.get("candidate_id") == ref.get("candidate_id")) or trusted(r):
                    break   # the pick is settled
                if r["pending"] and r["candidate_id"] not in tried:
                    nxt = r
                    break
            if nxt is None or ref is None:
                break
            tried.add(nxt["candidate_id"])
            if not ensure(g, ref):
                break   # nothing is judged without the reference's score
            ensure(g, nxt)
            after = next(r for r in group(g)["rows"] if r["candidate_id"] == nxt["candidate_id"])
            parts = _changed(after, ref)
            if not trusted(after) and len(parts) > 1:
                for r in gs["rows"]:
                    one = _changed(r, ref)
                    if len(one) == 1 and one.items() <= parts.items() and r["rounds"]:
                        ensure(g, r)
    if study.get("anchor"):
        for g, gs in summary(con, run_id)["groups"].items():
            p = gs["pick"]
            if p:
                ensure(g, next(r for r in gs["rows"] if r["candidate_id"] == p["candidate_id"]))
    return "done"


def quality(con, root: Path, name: str, run_id=None):
    """Measure the next-token distributions of every candidate of a run that lacks them (round 0), the reference
    first and, as the noise floor, once more at the end. For runs from before the check; a study run measures them
    in every round itself. Holds the GPU lease meanwhile, or refuses (runqueue.GpuBusy)."""
    with runqueue.gpu_lease(db.db_path(con), "study", queue_item_id=runqueue.queue_item_env()) as lease:
        return _quality(con, root, name, run_id, lease)


def _quality(con, root: Path, name: str, run_id=None, lease=None):
    study = load_all(root)[name]
    params = probe_params(study)
    q = "SELECT id FROM explore_run WHERE study=?" + (" AND id=?" if run_id else "") + " ORDER BY id DESC LIMIT 1"
    run_id = con.execute(q, (name, run_id) if run_id else (name,)).fetchone()["id"]
    cands = con.execute("SELECT * FROM explore_candidate WHERE explore_run_id=? AND COALESCE(out_reason,'') NOT LIKE"
                        " 'dropped%' ORDER BY grp, is_reference DESC, id", (run_id,)).fetchall()
    todo = []
    for c in cands:
        n = con.execute("SELECT COUNT(*) FROM explore_measure WHERE candidate_id=? AND probe='dist' AND status='ok'",
                        (c["id"],)).fetchone()[0]
        if not con.execute("SELECT 1 FROM explore_measure WHERE candidate_id=? AND probe='end'", (c["id"],)).fetchone():
            continue   # never completed a round: nothing to judge
        if not engines.of(json.loads(c["spec"])).distributions:
            print(f"{c['grp']}/{c['name']}: its engine gives no next-token distributions, so only a quality suite can"
                  " judge it", flush=True)
            continue
        if n == 0:
            todo.append((c, 1))
        if c["is_reference"] and n < 2:
            todo.append((c, 2))   # the reference again, in a fresh server: the noise floor
    todo.sort(key=lambda t: (t[0]["grp"], t[1], not t[0]["is_reference"], t[0]["id"]))
    print(f"quality check of {name} run {run_id}: {len(todo)} server starts", flush=True)
    for i, (c, rep) in enumerate(todo, 1):
        if lease is not None:
            lease.check()
        print(f"[{i}/{len(todo)}] {c['grp']}/{c['name']}{' (again)' if rep == 2 else ''}", flush=True)
        con.execute("DELETE FROM explore_measure WHERE candidate_id=? AND round=0 AND rep=? AND probe='dist'",
                    (c["id"], rep))
        con.commit()   # before the server starts: an open write would lock out the lease's renewal
        spec = json.loads(c["spec"])
        try:
            with runner.Server(spec, root / "data" / "logs", con=con) as srv:
                pr = Probe(con, srv, spec, c["id"], 0, params)
                pr.store = (lambda row, _s=pr.store, _r=rep: _s({**row, "rep": _r}))
                measure_dist(pr, srv, root, params)
        except CANDIDATE_ERRORS as e:
            print(f"  failed: {type(e).__name__}: {e}"[:300], flush=True)
            if isinstance(e, runner.PortBusy):
                break
    return run_id


def eta_s(units: int, scored: int = 0) -> int:
    """~4 min per server start (cold load, ~10k decoded tokens, three prefill depths), ~1.5 min per scored setup."""
    return units * 240 + scored * SCORE_S


# ---------- report ----------

TIE = 0.03          # speeds within 3% count as equal: then the candidate holding less RAM wins (with `ignore_ram`:
                    # the one changing the fewest options)
RAM_TOL = 0.05      # RAM within 5% (and at least RAM_TOL_MIB) counts as equal
RAM_TOL_MIB = 512
LOOP_TAIL, LOOP_REPS = 600, 4   # an answer loops when its last LOOP_TAIL characters repeat a block LOOP_REPS+ times


def speed(r):
    """One speed per candidate: the median of its short-answer and long-answer decode speeds."""
    return _med([r["decode_tps"], r["long_tps"]])


def value(r):
    """What the pick maximises: the study's objective (summary's `merit`, against the reference), else the speed."""
    return r["merit"] if "merit" in r else speed(r)


def turn_seconds(r, mix) -> float | None:
    """A candidate's modelled agent turn: the mix's new input at the turn probe's prompt speed (on a cached prefix)
    plus its output at the turn probe's decode speed. None when the turn was not measured."""
    t = r and r.get("turn")
    if not t or not t["prompt_tps"] or not t["gen_tps"]:
        return None
    return mix["new_tokens"] / t["prompt_tps"] + mix["out_tokens"] / t["gen_tps"]


def merit(r, ref, objective) -> float | None:
    """The weighted geometric mean of a candidate's speeds against its reference's: `decode` weighs speed(), and
    `prefill: {depth: weight}` the prompt processing at that depth. With `turn` (a run's mix, explore_plan.run_objective)
    the reference's seconds per agent turn over the candidate's (`turn_seconds`): higher is better, as for the
    speeds. None when one of them was not measured. Without an objective, the speed itself."""
    if not objective:
        return speed(r)
    if objective.get("turn"):
        a, b = turn_seconds(r, objective["turn"]), turn_seconds(ref, objective["turn"])
        return b / a if a and b else None
    parts = []
    if objective.get("decode"):
        parts.append((objective["decode"], speed(r), ref and speed(ref)))
    for d, w in (objective.get("prefill") or {}).items():
        get = lambda x: x and ((x["prefill"].get(int(d)) or {}).get("prompt_tps"))
        parts.append((w, get(r), get(ref)))
    if not parts or any(not a or not b for _, a, b in parts):
        return None
    return math.exp(sum(w * math.log(a / b) for w, a, b in parts) / sum(w for w, _, _ in parts))


SAME, HOLDS, DIFFERS, NOT_MEASURED = "same", "holds", "differs", "not measured"   # quality against the reference


def trusted(r) -> bool:
    """May this candidate win, push another out or be combined? Its quality is the reference's (same) or no loss was
    found (holds), or nobody measured it and its options only move data (kind `data` in the option catalogue)."""
    return r["quality"] in (SAME, HOLDS) or (r["quality"] == NOT_MEASURED and bool(r.get("moves_data")))


def loops(text) -> bool:
    """The end of an answer repeats one block of up to LOOP_TAIL / LOOP_REPS characters, LOOP_REPS times or more."""
    t = (text or "")[-LOOP_TAIL:]
    return len(t) == LOOP_TAIL and any(t[p:] == t[:-p] for p in range(1, LOOP_TAIL // LOOP_REPS + 1))


def _limit(probe, params):
    """max_tokens of a probe's answer."""
    if probe.startswith("decode:"):
        return params["decode_tokens"]
    if probe.startswith("prefill:"):
        return PREFILL_TOKENS
    return {"long": params["long_tokens"], "first": FIRST_TOKENS}.get(probe)


def answer_checks(ms, params) -> dict:
    """The free checks of a candidate's answers, per (probe, rep) over its rounds: `empty` (no answer after thinking,
    although it did not reach its max_tokens), `max_tokens` (reached it), `loop` (repeats itself), and `short` (ended
    before half of its max_tokens, every round: what makes reaching it in another setup a sign)."""
    out = {}
    for m in ms:
        lim = _limit(m["probe"], params) if m["status"] == "ok" else None
        if lim is None:
            continue
        text, n = m["text"] or "", m["gen_tokens"]
        x = out.setdefault((m["probe"], m["rep"]), {"empty": False, "max_tokens": False, "loop": False, "short": True})
        x["max_tokens"] |= n is not None and n >= lim
        x["empty"] |= not (n is not None and n >= lim) and not text.split("\n</think>\n")[-1].strip()   # Probe.ask
        x["loop"] |= loops(text)
        x["short"] &= n is not None and n < lim / 2
    return out


def answer_issues(checks, ref_checks) -> list[str]:
    """What a candidate's answers do that its reference's never do: an empty answer, one that loops, or one that
    reaches its max_tokens where the reference's ended before half of it."""
    out = []
    for (probe, rep), x in sorted(checks.items()):
        r = ref_checks.get((probe, rep))
        if r is None:
            continue
        what = f"{probe}" + (f" rep {rep}" if rep > 1 else "")
        if x["empty"] and not r["empty"]:
            out.append(f"{what} is empty")
        if x["loop"] and not r["loop"]:
            out.append(f"{what} repeats itself in a loop")
        if x["max_tokens"] and r["short"]:
            out.append(f"{what} reaches its max_tokens; the reference's ends before half of it")
    return out


def judge(r, ref, kl_max, loss_max) -> tuple[str, str]:
    """A candidate's quality against its group's reference, and why (see the module docstring)."""
    if r is ref:
        return SAME, "the reference"
    if ref is None:
        return NOT_MEASURED, "the group has no reference"
    if r["hash"] and r["hash"] == ref["hash"]:
        return SAME, "the reference's setup"
    if r["answer_issues"]:
        return DIFFERS, "; ".join(r["answer_issues"])
    if r["recall_needed"] and r["recall"] is False and ref["recall"] is not False:
        return DIFFERS, "fails the long-context recall task" + (", which the reference passes" if ref["recall"] else "")
    recall_open = r["recall_needed"] and r["recall"] is None
    if r["kl"] and r["kl"]["kl"] <= kl_max:
        if recall_open:
            return NOT_MEASURED, "predictions as the reference's on short text, but the long-context recall task has not run"
        return SAME, f"KL {r['kl']['kl']:.5f}, within {kl_max}"
    c = r["score"]
    if c is None:
        return NOT_MEASURED, r["score_note"] or "no score yet"
    if c["difference"] > c["margin"]:
        return DIFFERS, f"score {c['difference']:+.3f} ± {c['margin']:.3f}: worse beyond the margin"
    if c["difference"] + c["margin"] > loss_max:
        return NOT_MEASURED, (f"score {c['difference']:+.3f} ± {c['margin']:.3f}: a loss up to"
                              f" {c['difference'] + c['margin']:.3f} cannot be ruled out (loss_max {loss_max})")
    if recall_open:
        return NOT_MEASURED, "no loss found on the text, but the long-context recall task has not run"
    return HOLDS, f"no loss found: score {c['difference']:+.3f} ± {c['margin']:.3f}, within loss_max {loss_max}"


def _ram_eq(a, b):
    return abs(a - b) <= max(RAM_TOL_MIB, RAM_TOL * max(a, b))


def _speed_rounds(ok) -> dict:
    """Per round: decode and long tok/s, prefill prompt tok/s by depth, and the turn probe."""
    out = {}
    for m in ok:
        slot = out.setdefault(m["round"], {"decode": [], "long": [], "prefill": {}, "turn": None})
        if m["probe"].startswith("decode:"):
            slot["decode"].append(m["gen_tps"])
        elif m["probe"] == "long":
            slot["long"].append(m["gen_tps"])
        elif m["probe"].startswith("prefill:"):
            slot["prefill"].setdefault(int(m["probe"].split(":")[1]), []).append(m["prompt_tps"])
        elif m["probe"] == "turn":
            slot["turn"] = {"prompt_tps": m["prompt_tps"], "gen_tps": m["gen_tps"], "seconds": None}
    return {rd: {"decode_tps": _med(v["decode"]), "long_tps": _med(v["long"]),
                 "prefill": {d: {"prompt_tps": _med(ps), "gen_tps": None, "prompt_tokens": None}
                             for d, ps in v["prefill"].items()},
                 "turn": v["turn"]}
            for rd, v in sorted(out.items())}


def _from_rounds(r, rounds) -> dict:
    """A copy of r whose speeds are the medians over `rounds`."""
    sr = r.get("speed_rounds") or {}
    use = [sr[k] for k in sorted(rounds) if k in sr]
    if not use:
        return r
    out = dict(r)
    out["decode_tps"] = _med([x["decode_tps"] for x in use])
    out["long_tps"] = _med([x["long_tps"] for x in use])
    depths = {}
    for x in use:
        for d, p in (x.get("prefill") or {}).items():
            depths.setdefault(int(d), []).append((p or {}).get("prompt_tps") if isinstance(p, dict) else p)
    if depths:
        out["prefill"] = {d: {"prompt_tps": _med(v), "gen_tps": None, "prompt_tokens": None} for d, v in depths.items()}
    turns = [x["turn"] for x in use if x.get("turn")]
    if turns:
        out["turn"] = {"prompt_tps": _med([t["prompt_tps"] for t in turns]),
                       "gen_tps": _med([t["gen_tps"] for t in turns]), "seconds": None}
    return out


def comparable(rows, objective=None) -> list:
    """The rows with speeds (and merit) over the rounds they all ran, as RAM is already compared."""
    per = [set(r.get("speed_rounds") or {}) for r in rows]
    if not rows or not all(per):
        return list(rows)
    shared = set.intersection(*per)
    if not shared:
        return list(rows)
    out = [_from_rounds(r, shared) for r in rows]
    if objective is not None:
        ref = _reference(out)
        for r in out:
            r["merit"] = merit(r, ref, objective)
    return out


def _ram_over(rows) -> list:
    """The RAM each row held, over the rounds all of them ran: a candidate the race stopped early ran fewer rounds,
    and a server's RAM can differ by GiBs between rounds (QEngine), so a maximum over more rounds is not comparable.
    Rows without rounds in common (or without `ram_rounds`) compare on `ram_held_mib`."""
    per = [r.get("ram_rounds") or {} for r in rows]
    shared = set.intersection(*(set(p) for p in per)) if per else set()
    if not shared:
        return [r["ram_held_mib"] or 0 for r in rows]
    return [max(p[k] or 0 for k in shared) for p in per]


def _faster(a, b):     # a clearly faster than b
    return value(a) > value(b) * (1 + TIE)


def _no_slower(a, b):  # a not clearly slower than b
    return value(a) >= value(b) * (1 - TIE)


def _valued(*rows):
    return all(value(r) is not None for r in rows)


def dominates(a, b, ram=True) -> bool:
    """a is at least as good as b on speed (the objective) and RAM held, and clearly better on one of them. Without
    `ram` (a study's `ignore_ram`), a is clearly faster."""
    if not _valued(a, b):
        return False
    if not ram:
        return _faster(a, b)
    ra, rb = _ram_over([a, b])
    return _no_slower(a, b) and (ra <= rb or _ram_eq(ra, rb)) and (_faster(a, b) or (ra < rb and not _ram_eq(ra, rb)))


def equivalent(a, b, ram=True) -> bool:
    """Speed (and with `ram`, RAM held) within noise, and both trusted."""
    return (_valued(a, b) and _no_slower(a, b) and _no_slower(b, a)
            and (not ram or _ram_eq(*_ram_over([a, b]))) and trusted(a) and trusted(b))


def improves(a, b, ram=True) -> bool:
    """a is clearly faster than b, or (with `ram`) holds clearly less RAM: an option that helped on its own."""
    if not _valued(a, b):
        return False
    ra, rb = _ram_over([a, b])
    return _faster(a, b) or (ram and ra < rb and not _ram_eq(ra, rb))


def ram_counts(spec: dict) -> bool:
    """Whether RAM held counts in a study's race and pick: not when its spec says `ignore_ram: true`."""
    return not (spec or {}).get("ignore_ram")


def _speed_versus(a, b) -> str:
    """How a's speed (the objective) compares with b's, in words: '3.6% slower'."""
    sa, sb = value(a), value(b)
    return ("speed not compared" if not _valued(a, b) else "as fast within noise" if _no_slower(a, b) and _no_slower(b, a)
            else f"{sa / sb - 1:.1%} faster" if sa > sb else f"{1 - sa / sb:.1%} slower")


def versus(a, b) -> str:
    """How a compares with b, in words: '3.6% slower, 10.2 GiB less RAM held'."""
    sp = _speed_versus(a, b)
    ra, rb = _ram_over([a, b])
    ram = ("same RAM within noise" if _ram_eq(ra, rb) else
           f"{(rb - ra) / 1024:.1f} GiB less RAM held" if ra < rb else f"{(ra - rb) / 1024:.1f} GiB more RAM held")
    return f"{sp}, {ram}"


def _changed(r, ref) -> dict:
    """The axes on which a candidate differs from the reference, with its levels."""
    return {k: v for k, v in r["axes"].items() if not ref or str(ref["axes"].get(k)) != str(v)}


def _changed_axes(r, ref):
    return len(_changed(r, ref))


def beaten_by(r, rows, ram=True):
    """The first of rows that pushes r out of the race: one that dominates it, and only a trusted one (the
    reference's quality) can. None when none does."""
    return next((k for k in rows if k is not r and trusted(k) and dominates(k, r, ram)), None)


def objective_depths(objective) -> list[int]:
    """The prefill depths a study's objective reads: a round measures them right after the decode probes."""
    return sorted(int(d) for d in ((objective or {}).get("prefill") or {}))


def deep_depths(depths, objective) -> list[int]:
    """Of a study's prefill depths, those deeper than every depth its objective reads (every depth when it reads
    none). They show how a setup holds up at long context; no decision reads them (`_Rounds.skip`)."""
    return [d for d in depths if d > max(objective_depths(objective), default=0)]


def _objective_probes(objective) -> str:
    """The probes a candidate is cut after (`cut`), in words."""
    if (objective or {}).get("turn"):
        return "turn"
    return ", ".join(["decode", "long", *(f"prefill:{d}" for d in objective_depths(objective))])


def _objective_failed(con, cand_ids, rnd, objective) -> bool:
    """Whether a probe the objective reads failed for one of these candidates, in a round up to rnd."""
    if (objective or {}).get("turn"):
        probes, decode = ["turn:prefix", "turn"], "0"
    else:
        probes, decode = ["long", *(f"prefill:{d}" for d in objective_depths(objective))], "probe LIKE 'decode:%'"
    return bool(con.execute(
        f"SELECT 1 FROM explore_measure WHERE candidate_id IN ({','.join('?' * len(cand_ids))}) AND round<=?"
        f" AND status='error' AND ({decode} OR probe IN ({','.join('?' * len(probes))})) LIMIT 1",
        (*cand_ids, rnd, *probes)).fetchone())


def cut(con, run_id: int, cand_id: int, rnd: int, one_at_a_time: bool) -> str | None:
    """The check within a round: once a candidate's probes the objective reads are stored (run_candidate), the reason
    it stops now, or None. Its value is then the one the race will see after the round (`summary` up to this round).
    It never applies with RAM counted (a slower candidate that holds less RAM can stay), to the reference, or when a
    probe the objective reads failed or is missing, for it or for the reference.
      - one_at_a_time (stage 1 of a planned study, every candidate changes one option): it stops when it is not
        clearly faster than the reference (`improves`). It cannot win, as within TIE the reference changes fewer
        options, and stage 2 combines only options that helped.
      - else: it stops when a trusted candidate still in the race beats it (`beaten_by`, as `eliminate`)."""
    s = summary(con, run_id, max_round=rnd)
    rspec = json.loads(s["run"]["spec"] or "{}")
    if ram_counts(rspec):
        return None
    rows = next(gs["rows"] for gs in s["groups"].values() if any(r["candidate_id"] == cand_id for r in gs["rows"]))
    r, ref = next(r for r in rows if r["candidate_id"] == cand_id), _reference(rows)
    objective = rspec.get("objective")
    if r is ref or ref is None or not ref["rounds"] or not _valued(r, ref) \
            or _objective_failed(con, [cand_id, ref["candidate_id"]], rnd, objective):
        return None
    after = f"cut after {_objective_probes(objective)} in round {rnd}"
    if one_at_a_time:
        if improves(r, ref, ram=False):
            return None
        return (f"{after}: not clearly faster than the reference ({_speed_versus(r, ref)}; an option helps when"
                f" it is more than {TIE:.0%} faster)")
    alive = [k for k in rows if k is not r and k["out_after_round"] is None and k["rounds"]]
    by = beaten_by(r, alive, ram=False)
    return f"{after}: beaten by {by['name']} ({_speed_versus(by, r)})" if by else None


def race_out(rows, ram=True, objective=None) -> dict:
    """{candidate id: why} for the candidates of one group the race stops (`eliminate`): failed ones, duplicates
    (the simplest of equivalent candidates stays) and dominated ones (`beaten_by`). rows: the group's summary rows."""
    rows = comparable([r for r in rows if r["out_after_round"] is None], objective)
    ref = _reference(rows)
    out = {}
    for r in rows:
        if not r["rounds"] or not speed(r):
            err = (r["errors"] or ["no complete round"])[-1]
            out[r["candidate_id"]] = f"failed: {err[:160]}"
    alive = [r for r in rows if r["candidate_id"] not in out]
    # duplicates: keep the simplest (fewest options changed from the reference), then the earliest
    alive.sort(key=lambda r: (not r["is_reference"], _changed_axes(r, ref), r["candidate_id"]))
    kept = []
    for r in alive:
        twin = next((k for k in kept if equivalent(k, r, ram)), None)
        if twin and not r["is_reference"]:
            out[r["candidate_id"]] = (f"same as {twin['name']} (speed and RAM within noise, same quality)" if ram
                                      else f"same as {twin['name']} (speed within noise, same quality)")
        else:
            kept.append(r)
    for r in kept:
        if r["is_reference"]:
            continue
        by = beaten_by(r, kept, ram)
        if by:
            out[r["candidate_id"]] = f"beaten by {by['name']} ({versus(by, r)})"
    return out


def eliminate(con, run_id: int, after_round: int):
    """Racing, after a round: duplicates and dominated candidates stop; failed ones stop (`race_out`). Stored in
    explore_candidate.out_after_round / out_reason, so a resumed study keeps the same decisions."""
    s = summary(con, run_id, max_round=after_round)
    rspec = json.loads(s["run"]["spec"] or "{}")
    ram = ram_counts(rspec)
    for g, gs in s["groups"].items():
        rows = [r for r in gs["rows"] if r["out_after_round"] is None]
        out = race_out(rows, ram, rspec.get("objective"))
        for cid, why in out.items():
            con.execute("UPDATE explore_candidate SET out_after_round=?, out_reason=? WHERE id=? AND out_after_round IS NULL",
                        (after_round, why, cid))
        left = [r["name"] for r in rows if r["candidate_id"] not in out]
        if out:
            print(f"race after round {after_round}, {g}: {len(out)} out, still running: {', '.join(left)}", flush=True)
    con.commit()


# ---------- adaptive rounds: another round only where it can change a decision ----------

def decisions(rows, ram=True, race=True, one_at_a_time=False, pick_of=None) -> tuple:
    """What a group's measurements decide, as one comparable value: with `race`, who the race stops (`race_out`); for
    stage 1 of a planned study, the options that helped on their own (explore_plan.helped_options, what stage 2
    combines); with `pick_of` (the study's run spec), the candidate the pick prefers before quality is known
    (`ranking`), last."""
    out = [frozenset(race_out(rows, ram, (pick_of or {}).get("objective")))] if race else []
    if one_at_a_time:
        out.append(frozenset((o, lv) for o, lvs in explore_plan.helped_options(
            rows, ram, (pick_of or {}).get("objective")).items() for lv, _ in lvs))
    if pick_of is not None:
        budget = pick_of["ram_budget_gib"] * 1024 if pick_of.get("ram_budget_gib") else None
        top = ranking([r for r in rows if r["out_after_round"] is None], budget, pick_of.get("min_context"),
                      ram_counts(pick_of), pick_of.get("objective"))
        out.append(top[0]["candidate_id"] if top else None)
    return tuple(out)


def near_boundary(r, rows, noise, **how) -> bool:
    """Whether one more round of r can change a decision (`decisions`): moving its value by the engine's noise
    (explore_plan.value_noise) either way changes what the race, stage 2 or the pick would decide. The rules are the
    race's own: nothing here compares values."""
    if not _valued(r):
        return True
    seen = set()
    for f in (1 - noise, 1, 1 + noise):
        moved = {**r, "merit": value(r) * f}
        seen.add(decisions([moved if k is r else k for k in rows], **how))
    return len(seen) > 1


def reference_moved(con, ref_id: int, rnd: int, noise: dict, keys) -> str | None:
    """How the reference's speeds the objective reads (explore_plan.objective_speeds) changed between its round 1 and
    round rnd, in words, when one moved more than the engine's noise for it (`noise`: one engine's entry of
    explore_plan.engine_noise), or when one is missing; None when none did. The protection interleaving gave against
    drift (heat, other load), now that most candidates run one round."""
    per = explore_plan.round_speeds(con, [ref_id])[ref_id]
    a, b = per.get(1) or {}, per.get(rnd) or {}
    for k in keys:
        if not a.get(k) or not b.get(k):
            return f"{k} is missing in round 1 or {rnd}"
        change = b[k] / a[k] - 1
        if abs(change) > noise[k]["max"]:
            return f"{k} {change:+.1%} since round 1, more than the noise ({noise[k]['max']:.1%})"
    return None


def group_noise(rspec: dict, engine: str) -> float | None:
    """The noise a study's group runs adaptive rounds with (explore_plan.value_noise), or None: every candidate runs
    every round. Only with racing and `ignore_ram` (with RAM counted, a decision also reads RAM, which changes between
    rounds by GiBs on some engines), and only for a run whose spec stored the history (`noise`) when it started."""
    if not rspec.get("race", True) or ram_counts(rspec):
        return None
    return explore_plan.value_noise(rspec.get("noise"), engine, rspec.get("objective"))


def rounds_note(rspec: dict, engine: str) -> str:
    """Which candidates of a group run the rounds after the first (`group_noise`), in words."""
    if not rspec.get("race", True):
        return "every candidate (no racing)"
    if ram_counts(rspec):
        return "every candidate still in the race (RAM counts: `ignore_ram` is not set)"
    if "noise" not in rspec:
        return "every candidate still in the race (the run started before adaptive rounds stored their history)"
    n = group_noise(rspec, engine)
    if n is None:
        per = ((rspec["noise"].get("engines") or {}).get(engine)) or {}
        seen = min((per.get(k) or {"candidates": 0})["candidates"]
                   for k in explore_plan.objective_speeds(rspec.get("objective")))
        return (f"every candidate still in the race ({engine}: {seen} earlier candidate(s) with two rounds on this GPU,"
                f" fewer than the {rspec['noise'].get('min_candidates', explore_plan.NOISE_MIN)} its noise needs)")
    return (f"only those one more round could move across a decision ({engine} moved at most {n:.1%} between two"
            f" rounds on this GPU), the pick and the reference")


def _med(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


# ---------- scores (evalkit/scoring.py) of a setup, kept across runs and studies ----------

def _stored_scores(con, setup_hash: str, version: str, run_id=None) -> list:
    """The `score` rows of a setup on a version of the text, newest first, without their positions: (id, text_hash,
    ids_hash, positions). From any run of any study, or only from run_id's (a run started with --new)."""
    return con.execute(
        "SELECT m.id, json_extract(m.extra, '$.text_hash') AS text_hash, json_extract(m.extra, '$.ids_hash') AS ids_hash,"
        " m.prompt_tokens AS positions FROM explore_measure m JOIN explore_candidate c ON c.id = m.candidate_id"
        " WHERE c.hash = ? AND m.probe = 'score' AND m.status = 'ok' AND json_extract(m.extra, '$.text') = ?"
        " AND (? IS NULL OR c.explore_run_id = ?) ORDER BY m.id DESC", (setup_hash, version, run_id, run_id)).fetchall()


def _own_scores(rspec: dict, run_id: int):
    """The run whose scores alone count: this one when it was started with --new (`score_fresh`), else any."""
    return run_id if rspec.get("score_fresh") else None


class _Scores:
    """The scores a summary compares, read once each."""

    def __init__(self, con, version, run_id=None):
        self.con, self.version, self.run_id, self.rows, self.loaded = con, version, run_id, {}, {}

    def of(self, setup_hash):
        if setup_hash not in self.rows:
            self.rows[setup_hash] = _stored_scores(self.con, setup_hash, self.version, self.run_id)
        return self.rows[setup_hash]

    def _load(self, mid):
        if mid not in self.loaded:
            extra = self.con.execute("SELECT extra FROM explore_measure WHERE id = ?", (mid,)).fetchone()[0]
            self.loaded[mid] = scoring.Score.from_extra(json.loads(extra))
        return self.loaded[mid]

    def compare(self, ref_hash, cand_hash) -> tuple[dict | None, str | None]:
        """(the comparison as a dict, None) of the newest scores of two setups on one text and one tokenizer, or (None,
        why there is none)."""
        refs, cands = self.of(ref_hash), self.of(cand_hash)
        if not refs:
            return None, "the reference has no score"
        if not cands:
            return None, "no score yet"
        for c in cands:
            r = next((r for r in refs if (r["text_hash"], r["ids_hash"]) == (c["text_hash"], c["ids_hash"])), None)
            if r is not None:
                d = dataclasses.asdict(scoring.compare(self._load(r["id"]), self._load(c["id"])))
                d["margin"] = None if math.isinf(d["margin"]) else d["margin"]
                return d, None
        return None, "its score is not comparable with the reference's (another text or tokenizer)"


def summary(con, run_id: int, max_round=None) -> dict:
    """The study's model variant (None for runs made before a study covered one), and per group: one row per
    candidate with medians over rounds (up to max_round), its quality against the
    reference (`judge`), whether it is still in the race, and the pick; with an `anchor`, each pick against the
    anchor group's."""
    run = con.execute("SELECT * FROM explore_run WHERE id=?", (run_id,)).fetchone()
    cands = con.execute("SELECT * FROM explore_candidate WHERE explore_run_id=? ORDER BY id", (run_id,)).fetchall()
    rspec = json.loads(run["spec"] or "{}")
    params = {**PROBE, **(rspec.get("probe") or {})}
    plan = rspec.get("plan") or {}   # of a planned study: what each option may change
    kinds = {g: {n["option"]: n.get("kind") for n in notes} for g, notes in plan.items()}
    scores = _Scores(con, params["score_text"], _own_scores(rspec, run_id))
    groups = {}
    for c in cands:
        ms = con.execute("SELECT * FROM explore_measure WHERE candidate_id=? AND round<=? ORDER BY round, id",
                         (c["id"], max_round or 10**6)).fetchall()
        ok = [m for m in ms if m["status"] == "ok"]
        dec = [m for m in ok if m["probe"].startswith("decode:")]
        per_round = {}
        for m in dec:
            per_round.setdefault(m["round"], []).append(m["gen_tps"])
        turns = [m for m in ok if m["probe"] == "turn"]
        depths = {}
        for m in ok:
            if m["probe"].startswith("prefill:"):
                depths.setdefault(int(m["probe"].split(":")[1]), []).append(m)
        loads = [m for m in ok if m["probe"] == "load"]
        ends = [m for m in ok if m["probe"] == "end"]
        recalls = [json.loads(m["extra"])["passed"] for m in ok if m["probe"] == "recall"]
        rounds_done = len({m["round"] for m in ends})
        spec = json.loads(c["spec"]) if c["spec"] else None
        row = {"candidate_id": c["id"], "name": c["name"], "axes": json.loads(c["axes"] or "{}"),
               "is_reference": c["is_reference"], "rounds": rounds_done, "stage": c["stage"] or 1,
               "rationale": c["rationale"], "hash": c["hash"],
               "context": engines.of(spec).settings(spec).get("context") if spec else None,
               "can_score": bool(spec) and engines.of(spec).scores, "weights": _weights(spec),
               "out_after_round": c["out_after_round"], "out_reason": c["out_reason"],
               "errors": [m["error"] for m in ms if m["status"] == "error"],
               "load_s": _med([m["load_s"] for m in loads]),
               "first_tps": _med([m["gen_tps"] for m in ok if m["probe"] == "first"]),
               "decode_tps": _med([m["gen_tps"] for m in dec]),
               "decode_rounds": [round(_med(v), 1) for _, v in sorted(per_round.items())],
               "long_tps": _med([m["gen_tps"] for m in ok if m["probe"] == "long"]),
               "prefill": {d: {"prompt_tps": _med([m["prompt_tps"] for m in v]), "gen_tps": _med([m["gen_tps"] for m in v]),
                               "prompt_tokens": _med([m["prompt_tokens"] for m in v])} for d, v in sorted(depths.items())},
               "turn": {"prompt_tps": _med([m["prompt_tps"] for m in turns]), "gen_tps": _med([m["gen_tps"] for m in turns]),
                        "seconds": None} if turns else None,
               "rss_anon_mib": max((m["rss_anon_mib"] or 0 for m in ends), default=None),
               "rss_file_mib": max((m["rss_file_mib"] or 0 for m in ends), default=None),
               "rss_peak_mib": max((m["rss_mib"] or 0 for m in ok), default=None),
               # RAM the server holds after the probes: its own memory plus the mapped model files it keeps in
               # memory (the n-gram table in RAM shows up here; read from SSD, it does not)
               "ram_held_mib": max((m["rss_mib"] or 0 for m in ends), default=None),
               "ram_rounds": {rd: max(m["rss_mib"] or 0 for m in ends if m["round"] == rd)
                              for rd in sorted({m["round"] for m in ends})},
               "speed_rounds": _speed_rounds(ok),
               "ram_used_peak_mib": max((m["ram_used_mib"] or 0 for m in ok), default=None),
               "vram_mib": max((m["vram_mib"] or 0 for m in loads), default=None),
               "resident_end_mib": _med([m["resident_mib"] for m in ends]),
               "buffers": (json.loads(loads[0]["extra"] or "{}").get("buffers") if loads else None),
               "recall": all(recalls) if recalls else None,
               "texts": {(m["probe"], m["rep"], m["round"]): m["text"] for m in ok if m["probe"].startswith(("decode:", "long"))},
               "checks": answer_checks(ms, params),
               "dists": [json.loads(m["extra"]) for m in ok if m["probe"] == "dist"],
               "_spec": spec}
        groups.setdefault(c["grp"], []).append(row)
    objective, min_context = rspec.get("objective"), rspec.get("min_context")
    budget = rspec["ram_budget_gib"] * 1024 if rspec.get("ram_budget_gib") else None
    for g, rows in groups.items():
        ref = next((r for r in rows if r["is_reference"]), None)
        # the reference against itself: greedy answers should not change between its rounds; if they do, the
        # server is not deterministic and differing answers mean little
        ref_stable = None
        if ref:
            first = {}
            ref_stable = True
            for (p, rep, rnd), t in sorted(ref["texts"].items(), key=lambda kv: kv[0][2]):
                ref_stable &= first.setdefault((p, rep), t) == t
        for r in rows:   # shown, never judged: one different token changes every word after it
            same = total = 0
            if ref and r is not ref:
                rt = {}
                for (p, rep, rnd), t in sorted(ref["texts"].items(), key=lambda kv: kv[0][2]):
                    rt.setdefault((p, rep), t)
                for (p, rep, _), t in r["texts"].items():
                    if (p, rep) in rt:
                        total += 1
                        same += t == rt[(p, rep)]
            r["same_answers"] = (same, total) if ref and r is not ref else None
        noise = kl_compare(ref["dists"][0], ref["dists"][-1]) if ref and len(ref["dists"]) > 1 else None
        for r in rows:
            r["kl"] = None if r is ref or not ref or not ref["dists"] or not r["dists"] else \
                kl_compare(ref["dists"][0], r["dists"][0])
            r["recall_needed"] = bool(ref and r is not ref and r["_spec"] and ref["_spec"]
                                      and changes_positions(r["_spec"], ref["_spec"]))
            r["answer_issues"] = answer_issues(r["checks"], ref["checks"]) if ref and r is not ref else []
            r["score"], r["score_note"] = (None, None) if r is ref or not ref else scores.compare(ref["hash"], r["hash"])
            r["quality"], r["quality_why"] = judge(r, ref, params["kl_max"], params["loss_max"])
            r["pending"] = r["quality"] == NOT_MEASURED and r["score"] is None and r["can_score"] and bool(ref) \
                and ref["can_score"]
            r["moves_data"] = bool(r["axes"]) and all(kinds.get(g, {}).get(o) == "data" for o in r["axes"])
            r["merit"] = merit(r, ref, objective)
            if r["turn"] and (objective or {}).get("turn"):
                r["turn"]["seconds"] = turn_seconds(r, objective["turn"])
        for r in rows:
            for k in ("texts", "dists", "checks", "_spec"):
                del r[k]
        groups[g] = {"rows": rows, "pick": pick(rows, budget, min_context, objective, ram_counts(rspec)),
                     "reference_stable": ref_stable,
                     "kl_noise": noise, "kl_max": params["kl_max"], "loss_max": params["loss_max"]}
    out = {"run": dict(run), "variant": rspec.get("variant"), "groups": groups}
    if rspec.get("anchor") in groups:
        out["anchor"] = anchor(groups, rspec["anchor"], scores, objective)
    return out


def _eligible(rows, budget_mib=None, min_context=None):
    """Complete candidates still in the race that may be chosen on speed, before their quality is known: a candidate
    the race stopped is out, and so is one over the RAM budget or under the minimum context."""
    return [r for r in rows if r["rounds"] and speed(r) and value(r) is not None
            and r.get("out_after_round") is None
            and not (budget_mib and (r["ram_held_mib"] or 0) > budget_mib)
            and not (min_context and r.get("context") and r["context"] < min_context)]


def _choose(rows, ref=None, ram=True):
    """The best by value(); within TIE of it, the one holding the least RAM, or without `ram` the one changing the
    fewest options from the reference `ref`. (winner, the others within TIE)."""
    best = max(value(r) for r in rows)
    close = [r for r in rows if value(r) >= best * (1 - TIE)]
    if not ram:
        return min(close, key=lambda r: (_changed_axes(r, ref), -value(r))), close
    held = dict(zip(map(id, close), _ram_over(close)))
    return min(close, key=lambda r: (held[id(r)], -value(r))), close


def _reference(rows):
    return next((r for r in rows if r["is_reference"]), None)


def ranking(rows, budget_mib=None, min_context=None, ram=True, objective=None) -> list:
    """The eligible candidates in the order the pick would prefer them if all had the reference's quality."""
    left = comparable(_eligible(rows, budget_mib, min_context), objective)
    out, ref = [], _reference(left)
    while left:
        win, _ = _choose(left, ref, ram)
        out.append(win)
        left = [r for r in left if r is not win]
    return out


def pick(rows, budget_mib=None, min_context=None, objective=None, ram=True):
    """The best by the objective (the speed without one) among complete candidates still in the race whose quality
    may win (trusted); speeds are compared over the rounds those candidates both ran. Within TIE, the one holding
    the least RAM (without `ram`: the one changing the fewest options). Also the trade-offs: other candidates nobody
    beats on both speed and RAM (the Pareto front; on speed alone without `ram`)."""
    ok = [r for r in comparable(_eligible(rows, budget_mib, min_context), objective) if trusted(r)]
    if not ok:
        return None
    win, close = _choose(ok, _reference(rows), ram)
    best = max(value(r) for r in ok)
    why = (f"{value(win):.2f}x the reference on the objective, " if objective else "") + \
        f"{speed(win):.1f} tok/s, holds {(win['ram_held_mib'] or 0) / 1024:.1f} GiB RAM"
    if len(close) > 1:
        why += (f"; {len(close) - 1} other(s) within {TIE:.0%} of the "
                + (f"best ({best:.2f}x)" if objective else f"fastest ({best:.1f})")
                + (", this one holds the least RAM" if ram else ", this one changes the fewest options"))
    front = [r for r in ok if r is not win and not any(dominates(o, r, ram) for o in ok if o is not r)
             and not equivalent(r, win, ram)]
    alts = [f"{r['name']}: {versus(r, win)}" for r in front]
    if budget_mib:
        why += f"; within the RAM budget of {budget_mib / 1024:.0f} GiB"
    if min_context:
        why += f"; at least {min_context} tokens of context"
    return {"name": win["name"], "candidate_id": win.get("candidate_id"), "why": why, "alternatives": alts}


def _weights(spec) -> list:
    """The hashes of a resolved setup's model files: what says whether two setups run the same weights."""
    return sorted(f["sha256"] for f in (spec or {}).get("files") or [] if str(f.get("role", "")).startswith("model"))


def anchor(groups: dict, name: str, scores: "_Scores", objective=None) -> dict:
    """Every group's pick against the anchor group's pick: the score difference (on the same tokenizer only), the
    speed and the RAM, and whether the weights differ too (then the comparison is of engine and weights together)."""
    a = groups[name]["pick"]
    out = {"group": name, "pick": a and a["name"], "groups": {}}
    if not a:
        return out
    arow = next(r for r in groups[name]["rows"] if r["candidate_id"] == a["candidate_id"])
    for g, gs in groups.items():
        p = gs["pick"]
        if g == name or not p:
            out["groups"][g] = {"pick": p and p["name"], "note": "the anchor" if g == name else "no pick yet"}
            continue
        r = next(x for x in gs["rows"] if x["candidate_id"] == p["candidate_id"])
        comp, note = scores.compare(arow["hash"], r["hash"])
        ratio = merit(r, arow, objective) if objective else (speed(r) / speed(arow) if speed(arow) else None)
        ra, rb = _ram_over([r, arow])
        out["groups"][g] = {"pick": p["name"], "score": comp, "note": note, "speed_ratio": ratio,
                            "ram_held_mib": ra - rb, "same_weights": bool(r["weights"]) and r["weights"] == arow["weights"]}
    return out


def _depth_label(rows, d):
    """Column name of a prefill depth: the prompt length the server measured (the document is cut to the named
    token count; the chat template and the question add a little)."""
    n = _med([(x["prefill"].get(d) or {}).get("prompt_tokens") for x in rows])
    return f"pp@{round((n or d) / 1024)}k"


def _quality_cell(x) -> str:
    """A candidate's quality in a few characters: the state and its main number."""
    if x["is_reference"]:
        return "reference"
    c, q = x["score"], x["quality"]
    num = f" {c['difference']:+.3f}±{c['margin']:.3f}" if c and c["margin"] is not None else ""
    if q == SAME:
        return "same" + (f" (KL {x['kl']['kl']:.4f})" if x["kl"] else "")
    if q == NOT_MEASURED:
        return ("pending" if x["pending"] else "not measured") + num
    return {HOLDS: "holds", DIFFERS: "DIFFERS"}[q] + num


def _group_options(con, run_id: int, group: str, rspec: dict, root: Path | None) -> dict:
    """The options a planned run's group considered, as the catalogue of its engine (explore/options/<engine>.yaml)
    and the run's study describe them now."""
    from . import paths
    engine = con.execute("SELECT json_extract(spec, '$.engine') FROM explore_candidate WHERE explore_run_id=?"
                         " AND grp=? AND is_reference=1", (run_id, group)).fetchone()
    if not engine:
        return {}
    opts = specs.merged_options(explore_plan.catalogues(root or paths.root()).get(engine[0]), rspec)
    return {k: opts[k] for k in specs.considered(rspec, opts) if k in opts}


def report(con, name: str, run_id=None, as_json=False, root: Path | None = None):
    """A study run's tables per group. `root` (paths.root() when not given) gives the catalogues the plan's online
    priors are read from: as they are now, since they decided nothing in the run."""
    q = "SELECT id FROM explore_run WHERE study=?" + (" AND id=?" if run_id else "") + " ORDER BY id DESC LIMIT 1"
    row = con.execute(q, (name, run_id) if run_id else (name,)).fetchone()
    if not row:
        print(f"no exploration run of {name} yet")
        return None
    s = summary(con, row["id"])
    if as_json:
        print(json.dumps(s, indent=1, default=str))
        return s
    r = s["run"]
    print(f"study {name}" + (f" of {s['variant']}" if s.get("variant") else "")
          + f", exploration run {r['id']} ({r['status']}, started {time.strftime('%F %H:%M', time.localtime(r['started_at']))})")
    f = lambda x, nd=1: "-" if x is None else (f"{x:.{nd}f}" if isinstance(x, float) else str(x))
    rspec = json.loads(r["spec"] or "{}")
    objective = rspec.get("objective")
    if (objective or {}).get("turn"):
        t = {**TURN, **((rspec.get("probe") or {}).get("turn") or {})}
        print(f"objective: {explore_plan.turn_text(objective['turn'])}; the turn probe adds {t['new_tokens']} tokens"
              f" of code to a cached prefix of ~{t['depth']} and answers up to {t['out_tokens']}")
    for g, gs in s["groups"].items():
        rows = gs["rows"]
        depths = sorted({d for x in rows for d in x["prefill"]})
        turned = any(x["turn"] for x in rows)
        print(f"\n== {g}")
        if rspec.get("facts", {}).get(g):   # a planned study: what the plan was based on
            online = {g: explore_plan.online_priors(_group_options(con, s["run"]["id"], g, rspec, root), rspec,
                                                    rspec["facts"][g])}
            for line in explore_plan.describe({g: rspec["facts"][g]}, rspec.get("plan") or {}, online=online):
                print("plan: " + line.removeprefix(f"{g}: "))
            st2 = (rspec.get("stage2") or {}).get(g)
            if st2:
                helped = ", ".join(f"{o} ({', '.join(l)})" for o, l in st2["helped"].items()) or "none"
                print(f"plan: stage 2 combined what helped on its own: {helped}; {st2['combinations']} combination(s)")
        hdr = ["candidate", "rounds", "load s", "decode tok/s", "per round", "long tok/s", "first tok/s",
               *[_depth_label(rows, d) for d in depths],
               *(["turn prompt tok/s", "turn decode tok/s", "turn s"] if turned else []),
               *(["objective"] if objective else []), "RAM held MiB",
               "own MiB", "files in RAM MiB", "VRAM MiB", "KL", "top-1 same", "greedy same", "quality", "race"]
        out = [hdr]
        for x in rows:
            k, sa = x["kl"], x["same_answers"]
            out.append([x["name"], str(x["rounds"]), f(x["load_s"], 0), f(x["decode_tps"]),
                        "/".join(map(str, x["decode_rounds"])) or "-", f(x["long_tps"]), f(x["first_tps"]),
                        *[f((x["prefill"].get(d) or {}).get("prompt_tps"), 0) for d in depths],
                        *([f((x["turn"] or {}).get("prompt_tps"), 0), f((x["turn"] or {}).get("gen_tps")),
                           f((x["turn"] or {}).get("seconds"), 2)] if turned else []),
                        *([f(x["merit"], 3)] if objective else []),
                        f(x["ram_held_mib"]), f(x["rss_anon_mib"]), f(x["resident_end_mib"], 0), f(x["vram_mib"]),
                        "reference" if x["is_reference"] else (f"{k['kl']:.5f}" if k else "-"),
                        f"{k['top1_same']:.1%}" if k else "-",
                        "reference" if x["is_reference"] else (f"{sa[0]}/{sa[1]}" if sa else "-"),
                        _quality_cell(x),
                        "dropped" if (x["out_reason"] or "").startswith("dropped") else
                        f"out after r{x['out_after_round']}" if x["out_after_round"] else "in"])
        w = [max(len(r[i]) for r in out) for i in range(len(hdr))]
        for i, r in enumerate(out):
            print("  ".join(c.ljust(w[j]) if j == 0 else c.rjust(w[j]) for j, c in enumerate(r)))
            if i == 0:
                print("  ".join("-" * x for x in w))
        deep = deep_depths(depths, objective) if rspec.get("race", True) else []
        if any(d not in x["prefill"] for x in rows if x["rounds"] for d in deep):   # older runs measured them all
            print(f"  prefill at {', '.join(map(str, deep))}: measured for the reference and in a candidate's rounds"
                  " after its first (the pick's second round): no decision reads it")
        ref = _reference(rows)
        for x in rows:   # what each option did here, beside what it did in the earlier studies the plan read
            evidence = ((rspec.get("priors") or {}).get(g) or {}).get(next(iter(x["axes"]), None)) or []
            if x["stage"] != 1 or len(x["axes"]) != 1 or not evidence:
                continue
            here = merit(x, ref, objective or {"decode": 1.0}) if ref and x["rounds"] else None
            shown, more = evidence[:explore_plan.PRIORS_SHOWN], len(evidence) - explore_plan.PRIORS_SHOWN
            print(f"  {x['name']}: " + ("not measured here" if here is None else f"{here - 1:+.1%} here")
                  + "; earlier: " + "; ".join(map(explore_plan.prior_text, shown)) + (f"; {more} more" if more > 0 else ""))
        for x in rows:
            for e in dict.fromkeys(x["errors"]):
                print(f"  {x['name']}: error: {e[:200]}")
            if x["out_reason"]:
                print(f"  {x['name']}: out after round {x['out_after_round']}: {x['out_reason']}")
        for x in rows:
            if x["is_reference"] or x["quality"] == NOT_MEASURED and not x["score"] and not x["recall_needed"]:
                continue
            c = x["score"]
            line = f"  {x['name']}: {x['quality']}: {x['quality_why']}"
            if c:
                line += (f" [{c['n']} positions; changed predictions where the reference was sure: {c['changed']} of"
                         f" {c['sure']}; KL {c['kl']:.4f}]")
            if x["recall_needed"]:
                line += {True: " [recall task passed]", False: " [recall task FAILED]", None: " [recall task not run]"}[x["recall"]]
            print(line)
        p = gs["pick"]
        print(f"pick: {p['name']} ({p['why']})" if p else "pick: none yet (no complete candidate whose quality may win)")
        for a in (p or {}).get("alternatives", []):
            print(f"  trade-off: {a}")
        if gs["reference_stable"] is False:
            print("  note: the reference's own greedy answers changed between rounds: its server is not deterministic")
        n = gs.get("kl_noise")
        if any(x["kl"] for x in rows):
            print(f"  KL: mean KL divergence of the next-token distribution from the reference's on short text; within"
                  f" {gs['kl_max']} is the same quality, above it the score decides"
                  + (f"; the reference against itself (noise floor): {n['kl']:.5f}, top-1 same {n['top1_same']:.1%}"
                     if n else ""))
        pending = [x["name"] for x in rows if x["pending"] and x["rounds"]]
        if pending:
            print(f"  quality pending: {', '.join(pending)}: scored after the last stage, the best first, until one"
                  " holds; only the candidates ranked above the reference are scored")
        unknown = [x["name"] for x in rows if x["quality"] == NOT_MEASURED and not x["pending"] and x["rounds"]]
        if unknown:
            print(f"  quality not measured: {', '.join(unknown)}: they cannot win unless their options only move data")
        if any(x["score"] for x in rows):
            print(f"  score: mean -log p of the fixed text's next tokens against the reference's, ± its 95% margin;"
                  f" positive is worse. holds: no loss beyond the margin, and at most {gs['loss_max']} with it")
    a = s.get("anchor")
    if a:
        print(f"\n== picks against the anchor, {a['group']}'s pick {a['pick'] or '(none yet)'}")
        for g, x in a["groups"].items():
            if g == a["group"]:
                continue
            if not x.get("score") and x.get("note") == "no pick yet":
                print(f"  {g}: no pick yet")
                continue
            c = x["score"]
            sc = (f"score {c['difference']:+.3f} ± {c['margin']:.3f} on {c['n']} positions" if c and c["margin"] is not None
                  else f"score: {x['note']}")
            sp = f"{x['speed_ratio']:.2f}x the anchor's {'objective' if objective else 'speed'}" if x["speed_ratio"] else "speed not compared"
            print(f"  {g} ({x['pick']}): {sc}; {sp}; {x['ram_held_mib'] / 1024:+.1f} GiB RAM held"
                  + ("" if x["same_weights"] else "; other weights too: this compares engine and weights together"))
    return s
