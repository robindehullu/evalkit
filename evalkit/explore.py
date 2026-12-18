"""Exploration studies: find the fastest way to run one model locally, without adding configs to the leaderboards.

A study (explore/<name>.yaml) takes one base config per group, usually one per size or quant of a model, and tries
every combination of the options on its axes: where a table lives, a cache size, a server flag. Candidates are
compared only within their group. For each candidate, in every round:

  1. the page cache of its model files is emptied (cold start, no root needed: posix_fadvise DONTNEED), then its
     server is started: load time, idle memory, how much of each model file sits in RAM, the GPU/CPU split
  2. one short first answer (the cost of a cold start on the first request)
  3. decode probes: the speed prompts, greedy (temperature 0), `decode_tokens` each, `reps` times
  4. one long answer of `long_tokens`
  5. prompt processing at growing depths (`depths`, in tokens; natural text from the long-context tasks, prompt
     cache off), with a short answer at that depth
  6. memory again at the end: peak RSS split into anonymous (the process's own) and file-backed (mapped model
     files, reclaimable), system RAM in use, model-file residency

Rounds interleave the candidates (round 2 runs them in reverse order) so drift such as heat or other load does not
favour one candidate. Studies race (`race: true`, the default): after each round, candidates that cannot win stop.
A candidate that matches a simpler one (fewer options changed from the reference) on speed and RAM within noise,
with the same answers, is a duplicate; one that another candidate beats on speed or RAM without losing on the other
is dominated. Only the rest, the reference always among them, run the next round. Greedy answers are compared with the group's reference candidate: options that only move
data (where a table lives, a cache) should give the same text; a candidate that changes answers is flagged, and
speed alone cannot pick it (run a quality suite first).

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
  axes:                         # every combination of one option per axis is a candidate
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

from . import code_state, configs, db, engines, explore_plan, hw, runner, runqueue, server_args, specs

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
        errs += explore_plan.check_study(study, explore_plan.study_options(study, cats, cfgs) if sound else None, cfgs)
    return errs


PROBE = {"kl_positions": 256, "kl_top": 20, "kl_max": 0.003, "decode_tokens": 1024, "long_tokens": 4096, "reps": 2, "depths": [4096, 16384, 32768], "cold": True,
         "reasoning_effort": "low", "seed": 42}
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
    """[{group, name, axes, cfg, is_reference}] in run order: per group, every combination of the axes."""
    axes = study.get("axes") or {}
    names = list(axes)
    combos = [dict(zip(names, vals)) for vals in itertools.product(*(list(axes[a]) for a in names))] or [{}]
    def excluded(group, c):
        return any(all(str({**c, "group": group}.get(k)) == str(v) for k, v in ex.items())
                   for ex in study.get("exclude") or [])
    ref = {k: str(v) for k, v in (study.get("reference") or {}).items()}
    out = []
    for group in study["groups"]:
        base = group_base(study, cfgs, group)
        for c in (c for c in combos if not excluded(group, c)):
            cfg = base
            for ch in [None, *(axes[a][v] for a, v in c.items())]:
                cfg = apply_change(cfg, ch)
            name = "-".join(str(v) for v in c.values()) or "base"
            cfg["name"] = f"explore-{study['name']}-{group}-{name}"
            out.append({"group": group, "name": name, "axes": c, "cfg": cfg,
                        "is_reference": int(bool(ref) and all(str(c.get(k)) == v for k, v in ref.items()))})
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

def speed_prompts(root: Path) -> list[tuple[str, str]]:
    out = []
    for f in sorted((root / "tasks" / "speed").glob("*/task.yaml")):
        t = yaml.safe_load(f.read_text())
        out.append((t["id"].split(".")[-1], t["prompt"]))
    return out


LONG_PROMPT = ("Write a detailed history of computing, from mechanical calculators to today's GPUs, in clear "
               "sections with headings. Be thorough.")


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
    """POST body, the JSON reply. A failed request raises its runner.AnswerError (runner.answer_error)."""
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as f:
            return json.loads(f.read())
    except (OSError, http.client.HTTPException, ValueError) as e:
        raise (runner.answer_error(e) or runner.RequestRefused(f"{type(e).__name__}: {e}")) from e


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
        cp = {i: math.exp(l) for i, l in zip(ci, cl)}
        floor = math.exp(min(cl))
        p = [math.exp(l) for l in rl]
        q = [cp.get(i, floor) for i in ri]
        pr, qr = max(1 - sum(p), 1e-10), max(1 - sum(q), 1e-10)
        kls.append(max(0.0, sum(a * math.log(a / max(b, 1e-10)) for a, b in zip(p, q) if a > 0)
                       + pr * math.log(pr / qr)))   # rounded log-probs can give -1e-7 for identical lists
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


def run_candidate(con, root, spec, cand_id, rnd, params, label):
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

            ask("first", "Say hello in one short sentence.", 64)
            for rep in range(1, params["reps"] + 1):
                for name, prompt in speed_prompts(root):
                    ask(f"decode:{name}", prompt, params["decode_tokens"], rep)
            ask("long", LONG_PROMPT, params["long_tokens"])
            if params.get("kl_positions") and srv.engine.distributions:
                measure_dist(pr, srv, root, params)
            text = long_text(root)
            ctx = _ctx(spec)
            for depth in params["depths"]:
                if ctx and depth + 512 > ctx:
                    print(f"    prefill {depth}: skipped, context is {ctx}", flush=True)
                    continue
                chunk = text[:int(depth * 3.6)]
                while len(chunk) < depth * 3.6:
                    chunk += "\n\n" + text
                chunk = chunk[:int(depth * 3.6)]
                if not srv.engine.cache_control:   # a first line no prompt had: nothing of it can be in the cache
                    chunk = f"Document {uuid.uuid4().hex}\n\n{chunk}"
                ask(f"prefill:{depth}", chunk + "\n\nIn one sentence: what kind of document is this?", 64,
                    cache_prompt=False)
            snap = snapshot(srv, spec)
            pr.store({"probe": "end", "rep": 1, "status": "ok", "started_at": time.time(), **snap})
        return "ok"
    except CANDIDATE_ERRORS as e:
        print(f"  {label} round {rnd}: failed: {type(e).__name__}: {e}", flush=True)
        (pr or Probe(con, None, spec, cand_id, rnd, params)).store(
            {"probe": "load" if pr is None else "abort", "rep": 1, "status": "error", "started_at": t0,
             "error": f"{type(e).__name__}: {e}"[:2000], "wall_s": round(time.time() - t0, 1)})
        return "blocked" if isinstance(e, runner.PortBusy) else "error"


def _ctx(spec):
    return (spec.get("settings") or {}).get("context")


# ---------- a study ----------

def study_hash(study, params):
    """What makes measurements comparable: the probe settings and each group's base setup. Axes, exclusions,
    rounds and racing are left out, so changing them continues the same run: candidates are matched by their
    setup (config hash), so a measured setup is never run again under a new name, and setups no longer in the
    study file are reported as dropped."""
    return db.sha({"probe": {k: v for k, v in params.items() if not k.startswith("kl_")},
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
    params = {**PROBE, **(study.get("probe") or {})}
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
    facts = plan_notes = None
    if planned:   # decide what to try from the facts, measured once per run (a resumed run keeps its plan)
        facts = json.loads(prev["spec"]).get("facts") if prev else None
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
        p = explore_plan.plan(study, cfgs, facts, root)
        cands, plan_notes = p["candidates"], p["notes"]
        for line in explore_plan.describe(facts, plan_notes):
            print(line, flush=True)
    else:
        cands = candidates(study, cfgs)
    if only:
        cands = [c for c in cands if c["group"] in only or f"{c['group']}/{c['name']}" in only]
    n = len(cands) * rounds
    print(f"study {name}: {len(cands)} candidates in {len({c['group'] for c in cands})} groups x {rounds} rounds "
          f"= {n} server starts (~{eta_s(n) // 60} min)"
          + (", then stage 2: combinations of the options that help on their own" if planned else ""), flush=True)
    for c in cands:
        print(f"  {c['group']}/{c['name']}{' (reference)' if c['is_reference'] else ''}: "
              + setup_text(c["cfg"]), flush=True)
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
        spec = {**study, "probe": params, **({"facts": facts, "plan": plan_notes} if planned else {})}
        run_id = con.execute(
            "INSERT INTO explore_run(study, study_hash, spec, environment_id, evalkit_commit, evalkit_dirty,"
            " evalkit_diff_sha, argv, notes, started_at, status, rounds, queue_item_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (name, h, db.jdump(spec), configs.environment_id(con), code["commit"], code["dirty"], code["diff_sha"],
             db.jdump(sys.argv), notes, time.time(), "running", rounds, lease.queue_item_id)).lastrowid
    con.commit()
    lease.attach(explore_run_id=run_id)
    status = "interrupted"
    try:
        status = _run_stage(con, root, run_id, study, cands, 1, rounds, params, drop=not only, lease=lease)
        if planned and status == "done":
            c2, n2 = explore_plan.combine(study, cfgs, facts, root, cands, summary(con, run_id))
            if only:
                c2 = [c for c in c2 if c["group"] in only]
            for g, x in n2.items():
                helped = ", ".join(f"{o} ({', '.join(l)})" for o, l in x["helped"].items()) or "none"
                print(f"stage 2, {g}: helped on their own: {helped}; {x['combinations']} combination(s)"
                      + (f", the first {x['combinations'] - x['capped']} tried" if x["capped"] else ""), flush=True)
            spec = json.loads(con.execute("SELECT spec FROM explore_run WHERE id=?", (run_id,)).fetchone()[0])
            con.execute("UPDATE explore_run SET spec=? WHERE id=?", (db.jdump({**spec, "stage2": n2}), run_id))
            con.commit()
            if c2:
                status = _run_stage(con, root, run_id, study, c2, 2, rounds, params, drop=not only, lease=lease)
    finally:
        con.execute("UPDATE explore_run SET status=?, finished_at=? WHERE id=?", (status, time.time(), run_id))
        con.commit()
    return run_id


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


def estimate_starts(study, cfgs, root: Path | None = None) -> int:
    """Server starts before racing: a grid study's candidates x rounds; for a planned study an upper bound, as the
    plan needs the survey: per group the reference and every level of every option the study considers (read from
    the option catalogue under `root`), plus a few stage-2 combinations."""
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
    """The rounds of one stage, interleaved, raced at every round boundary and after the last round. Between
    candidates it stops when another process took the GPU lease (runqueue.LeaseLost) or, for a queue item, when the
    queue is on hold."""
    ids = _register(con, run_id, study, cands, stage, drop)
    units = [(r, c) for r in range(1, rounds + 1) for c in (cands if r % 2 else cands[::-1])]
    queued = runqueue.queue_item_env() is not None   # a queue item's process stops between candidates on a hold
    race, raced, failed_in_a_row = study.get("race", True), set(), 0
    tag = f"stage {stage} " if stage > 1 else ""
    for i, (rnd, c) in enumerate(units, 1):
        cid, spec = ids[(c["group"], c["name"])]
        if race and rnd > 1 and rnd not in raced:
            eliminate(con, run_id, rnd - 1)   # once per round boundary; decisions are stored
            raced.add(rnd)
        if con.execute("SELECT 1 FROM explore_measure WHERE candidate_id=? AND round=? AND probe='end'",
                       (cid, rnd)).fetchone():
            continue   # done in an earlier, interrupted invocation (failed rounds are tried again)
        out = con.execute("SELECT out_after_round FROM explore_candidate WHERE id=?", (cid,)).fetchone()[0]
        if out is not None and out < rnd:
            continue
        if lease is not None:
            lease.check()
        if queued and runqueue.on_hold(db.db_path(con)):
            print("queue on hold: stopping between candidates", flush=True)
            con.execute("UPDATE explore_run SET status='interrupted' WHERE id=?", (run_id,))
            con.commit()
            sys.exit(runqueue.HELD_RC)
        con.execute("DELETE FROM explore_measure WHERE candidate_id=? AND round=?", (cid, rnd))  # a half round
        con.commit()   # before the server starts: an open write would lock out the lease's renewal for minutes
        print(f"[{tag}{i}/{len(units)}] {c['group']}/{c['name']} round {rnd}", flush=True)
        res = run_candidate(con, root, spec, cid, rnd, params, f"{c['group']}/{c['name']}")
        failed_in_a_row = failed_in_a_row + 1 if res != "ok" else 0
        if res == "blocked" or failed_in_a_row >= MAX_FAILED:
            print(f"stopped: {'the server port is taken' if res == 'blocked' else f'{failed_in_a_row} candidate rounds in a row failed'}"
                  " (see the errors above); run the study again to continue", flush=True)
            return "failed"
    if race:
        eliminate(con, run_id, rounds)   # the last round decides too: the next stage builds on what is left
    return "done"


def quality(con, root: Path, name: str, run_id=None):
    """Measure the next-token distributions of every candidate of a run that lacks them (round 0), the reference
    first and, as the noise floor, once more at the end. For runs from before the check; a study run measures them
    in every round itself. Holds the GPU lease meanwhile, or refuses (runqueue.GpuBusy)."""
    with runqueue.gpu_lease(db.db_path(con), "study", queue_item_id=runqueue.queue_item_env()) as lease:
        return _quality(con, root, name, run_id, lease)


def _quality(con, root: Path, name: str, run_id=None, lease=None):
    study = load_all(root)[name]
    params = {**PROBE, **(study.get("probe") or {})}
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


def eta_s(units: int) -> int:
    return units * 240   # ~4 min per server start: cold load, ~10k decoded tokens, three prefill depths


# ---------- report ----------

TIE = 0.03          # speeds within 3% count as equal: then the candidate holding less RAM wins
RAM_TOL = 0.05      # RAM within 5% (and at least RAM_TOL_MIB) counts as equal
RAM_TOL_MIB = 512


def speed(r):
    """One speed per candidate: the median of its short-answer and long-answer decode speeds."""
    return _med([r["decode_tps"], r["long_tps"]])


SAME, DIFFERS, NOT_MEASURED = "same", "differs", "not measured"   # a candidate's answers against the reference's


def trusted(r) -> bool:
    """May this candidate win, push another out or be combined? Its quality is the reference's, or nobody measured it
    and its options only move data (kind `data` in the option catalogue)."""
    return r["quality"] == SAME or (r["quality"] == NOT_MEASURED and bool(r.get("moves_data")))


def _quality_of(r, ref_stable, kl_max) -> str:
    """Next-token distributions decide when there are any. Without them: equal greedy answers are the same quality,
    different ones are not, unless the reference's own answers vary too. Nothing to compare is not measured."""
    if r["is_reference"]:
        return SAME
    if r["kl"]:
        return DIFFERS if r["kl"]["kl"] > kl_max else SAME
    same, total = r["same_answers"] or (0, 0)
    if total and same == total:
        return SAME
    return DIFFERS if total and ref_stable else NOT_MEASURED


def _ram_eq(a, b):
    return abs(a - b) <= max(RAM_TOL_MIB, RAM_TOL * max(a, b))


def _faster(a, b):     # a clearly faster than b
    return speed(a) > speed(b) * (1 + TIE)


def _no_slower(a, b):  # a not clearly slower than b
    return speed(a) >= speed(b) * (1 - TIE)


def dominates(a, b) -> bool:
    """a is at least as good as b on speed and RAM held, and clearly better on one of them."""
    ra, rb = a["ram_held_mib"] or 0, b["ram_held_mib"] or 0
    return _no_slower(a, b) and (ra <= rb or _ram_eq(ra, rb)) and (_faster(a, b) or (ra < rb and not _ram_eq(ra, rb)))


def equivalent(a, b) -> bool:
    return (_no_slower(a, b) and _no_slower(b, a) and _ram_eq(a["ram_held_mib"] or 0, b["ram_held_mib"] or 0)
            and trusted(a) and trusted(b))


def versus(a, b) -> str:
    """How a compares with b, in words: '3.6% slower, 10.2 GiB less RAM held'."""
    sa, sb = speed(a), speed(b)
    sp = ("as fast within noise" if _no_slower(a, b) and _no_slower(b, a) else
          f"{sa / sb - 1:.1%} faster" if sa > sb else f"{1 - sa / sb:.1%} slower")
    ra, rb = a["ram_held_mib"] or 0, b["ram_held_mib"] or 0
    ram = ("same RAM within noise" if _ram_eq(ra, rb) else
           f"{(rb - ra) / 1024:.1f} GiB less RAM held" if ra < rb else f"{(ra - rb) / 1024:.1f} GiB more RAM held")
    return f"{sp}, {ram}"


def _changed_axes(r, ref):
    return sum(1 for k, v in r["axes"].items() if ref and str(ref["axes"].get(k)) != str(v))


def eliminate(con, run_id: int, after_round: int):
    """Racing, after a round: duplicates and dominated candidates stop; failed ones stop. Stored in
    explore_candidate.out_after_round / out_reason, so a resumed study keeps the same decisions."""
    s = summary(con, run_id, max_round=after_round)
    for g, gs in s["groups"].items():
        rows = [r for r in gs["rows"] if r["out_after_round"] is None]
        ref = next((r for r in gs["rows"] if r["is_reference"]), None)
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
            twin = next((k for k in kept if equivalent(k, r)), None)
            if twin and not r["is_reference"]:
                out[r["candidate_id"]] = f"same as {twin['name']} (speed and RAM within noise, same quality)"
            else:
                kept.append(r)
        # dominated: only candidates with the reference's answers can push others out
        for r in kept:
            if r["is_reference"]:
                continue
            by = next((k for k in kept if k is not r and trusted(k) and dominates(k, r)), None)
            if by:
                out[r["candidate_id"]] = f"beaten by {by['name']} ({versus(by, r)})"
        for cid, why in out.items():
            con.execute("UPDATE explore_candidate SET out_after_round=?, out_reason=? WHERE id=? AND out_after_round IS NULL",
                        (after_round, why, cid))
        left = [r["name"] for r in rows if r["candidate_id"] not in out]
        if out:
            print(f"race after round {after_round}, {g}: {len(out)} out, still running: {', '.join(left)}", flush=True)
    con.commit()


def _med(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def summary(con, run_id: int, max_round=None) -> dict:
    """Per group: one row per candidate with medians over rounds (up to max_round), its answers against the
    reference, whether it is still in the race, and the pick."""
    run = con.execute("SELECT * FROM explore_run WHERE id=?", (run_id,)).fetchone()
    cands = con.execute("SELECT * FROM explore_candidate WHERE explore_run_id=? ORDER BY id", (run_id,)).fetchall()
    plan = json.loads(run["spec"] or "{}").get("plan") or {}   # of a planned study: what each option may change
    kinds = {g: {n["option"]: n.get("kind") for n in notes} for g, notes in plan.items()}
    groups = {}
    for c in cands:
        ms = con.execute("SELECT * FROM explore_measure WHERE candidate_id=? AND round<=? ORDER BY round, id",
                         (c["id"], max_round or 10**6)).fetchall()
        ok = [m for m in ms if m["status"] == "ok"]
        dec = [m for m in ok if m["probe"].startswith("decode:")]
        per_round = {}
        for m in dec:
            per_round.setdefault(m["round"], []).append(m["gen_tps"])
        depths = {}
        for m in ok:
            if m["probe"].startswith("prefill:"):
                depths.setdefault(int(m["probe"].split(":")[1]), []).append(m)
        loads = [m for m in ok if m["probe"] == "load"]
        ends = [m for m in ok if m["probe"] == "end"]
        rounds_done = len({m["round"] for m in ends})
        row = {"candidate_id": c["id"], "name": c["name"], "axes": json.loads(c["axes"] or "{}"),
               "is_reference": c["is_reference"], "rounds": rounds_done, "stage": c["stage"] or 1,
               "rationale": c["rationale"],
               "out_after_round": c["out_after_round"], "out_reason": c["out_reason"],
               "errors": [m["error"] for m in ms if m["status"] == "error"],
               "load_s": _med([m["load_s"] for m in loads]),
               "first_tps": _med([m["gen_tps"] for m in ok if m["probe"] == "first"]),
               "decode_tps": _med([m["gen_tps"] for m in dec]),
               "decode_rounds": [round(_med(v), 1) for _, v in sorted(per_round.items())],
               "long_tps": _med([m["gen_tps"] for m in ok if m["probe"] == "long"]),
               "prefill": {d: {"prompt_tps": _med([m["prompt_tps"] for m in v]), "gen_tps": _med([m["gen_tps"] for m in v]),
                               "prompt_tokens": _med([m["prompt_tokens"] for m in v])} for d, v in sorted(depths.items())},
               "rss_anon_mib": max((m["rss_anon_mib"] or 0 for m in ends), default=None),
               "rss_file_mib": max((m["rss_file_mib"] or 0 for m in ends), default=None),
               "rss_peak_mib": max((m["rss_mib"] or 0 for m in ok), default=None),
               # RAM the server holds after the probes: its own memory plus the mapped model files it keeps in
               # memory (the n-gram table in RAM shows up here; read from SSD, it does not)
               "ram_held_mib": max((m["rss_mib"] or 0 for m in ends), default=None),
               "ram_used_peak_mib": max((m["ram_used_mib"] or 0 for m in ok), default=None),
               "vram_mib": max((m["vram_mib"] or 0 for m in loads), default=None),
               "resident_end_mib": _med([m["resident_mib"] for m in ends]),
               "buffers": (json.loads(loads[0]["extra"] or "{}").get("buffers") if loads else None),
               "texts": {(m["probe"], m["rep"], m["round"]): m["text"] for m in ok if m["probe"].startswith(("decode:", "long"))},
               "dists": [json.loads(m["extra"]) for m in ok if m["probe"] == "dist"]}
        groups.setdefault(c["grp"], []).append(row)
    for g, rows in groups.items():
        ref = next((r for r in rows if r["is_reference"]), None)
        # the reference against itself: greedy answers should not change between its rounds; if they do, the
        # server is not deterministic and "DIFFER" means little
        ref_stable = None
        if ref:
            first = {}
            ref_stable = True
            for (p, rep, rnd), t in sorted(ref["texts"].items(), key=lambda kv: kv[0][2]):
                ref_stable &= first.setdefault((p, rep), t) == t
        for r in rows:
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
        # the quality check: next-token distributions against the reference's (see distributions())
        kl_max = (json.loads(run["spec"] or "{}").get("probe") or {}).get("kl_max", PROBE["kl_max"])
        noise = kl_compare(ref["dists"][0], ref["dists"][-1]) if ref and len(ref["dists"]) > 1 else None
        for r in rows:
            r["kl"] = None if r is ref or not ref or not ref["dists"] or not r["dists"] else \
                kl_compare(ref["dists"][0], r["dists"][0])
            r["quality"] = _quality_of(r, ref_stable, kl_max)
            r["moves_data"] = bool(r["axes"]) and all(kinds.get(g, {}).get(o) == "data" for o in r["axes"])
        for r in rows:
            del r["texts"], r["dists"]
        rspec = json.loads(run["spec"] or "{}")
        budget = rspec["ram_budget_gib"] * 1024 if rspec.get("ram_budget_gib") else None
        groups[g] = {"rows": rows, "pick": pick(rows, budget), "reference_stable": ref_stable, "kl_noise": noise,
                     "kl_max": kl_max}
    return {"run": dict(run), "groups": groups}


def pick(rows, budget_mib=None):
    """Fastest among complete candidates that give the reference's answers; within TIE, the one holding the least
    RAM. Also the trade-offs: other candidates nobody beats on both speed and RAM (the Pareto front)."""
    ok = [r for r in rows if r["rounds"] and speed(r) and trusted(r)
          and not (r["out_reason"] or "").startswith(("same as", "dropped"))
          and not (budget_mib and (r["ram_held_mib"] or 0) > budget_mib)]   # duplicates add nothing; dropped
    #                                                                            setups are no longer in question
    if not ok:
        return None
    best = max(speed(r) for r in ok)
    close = [r for r in ok if speed(r) >= best * (1 - TIE)]
    win = min(close, key=lambda r: (r["ram_held_mib"] or 0, -speed(r)))
    why = f"{speed(win):.1f} tok/s, holds {(win['ram_held_mib'] or 0) / 1024:.1f} GiB RAM"
    if len(close) > 1:
        why += f"; {len(close) - 1} other(s) within {TIE:.0%} of the fastest ({best:.1f}), this one holds the least RAM"
    front = [r for r in ok if r is not win and not any(dominates(o, r) for o in ok if o is not r)
             and not equivalent(r, win)]
    alts = [f"{r['name']}: {versus(r, win)}" for r in front]
    if budget_mib:
        why += f"; within the RAM budget of {budget_mib / 1024:.0f} GiB"
    return {"name": win["name"], "why": why, "alternatives": alts}


def _depth_label(rows, d):
    """Column name of a prefill depth: the prompt length the server measured (the text is cut by characters, so
    the nominal depth is only approximate: 3.6 characters a token undercounts the contract text, ~1.5x)."""
    n = _med([(x["prefill"].get(d) or {}).get("prompt_tokens") for x in rows])
    return f"pp@{round((n or d) / 1024)}k"


def report(con, name: str, run_id=None, as_json=False):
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
    print(f"study {name}, exploration run {r['id']} ({r['status']}, started {time.strftime('%F %H:%M', time.localtime(r['started_at']))})")
    f = lambda x, nd=1: "-" if x is None else (f"{x:.{nd}f}" if isinstance(x, float) else str(x))
    rspec = json.loads(r["spec"] or "{}")
    for g, gs in s["groups"].items():
        rows = gs["rows"]
        depths = sorted({d for x in rows for d in x["prefill"]})
        print(f"\n== {g}")
        if rspec.get("facts", {}).get(g):   # a planned study: what the plan was based on
            for line in explore_plan.describe({g: rspec["facts"][g]}, rspec.get("plan") or {}):
                print("plan: " + line.removeprefix(f"{g}: "))
            st2 = (rspec.get("stage2") or {}).get(g)
            if st2:
                helped = ", ".join(f"{o} ({', '.join(l)})" for o, l in st2["helped"].items()) or "none"
                print(f"plan: stage 2 combined what helped on its own: {helped}; {st2['combinations']} combination(s)")
        hdr = ["candidate", "rounds", "load s", "decode tok/s", "per round", "long tok/s", "first tok/s",
               *[_depth_label(rows, d) for d in depths], "RAM held MiB", "own MiB", "files in RAM MiB", "VRAM MiB",
               "KL", "top-1 same", "greedy answers", "race"]
        out = [hdr]
        for x in rows:
            k = x["kl"]
            sa = x["same_answers"]
            verdict = "" if x["is_reference"] else {DIFFERS: "DIFFER ", NOT_MEASURED: "not measured "}.get(
                x["quality"], "same " if not k or not sa or sa[0] == sa[1] else "close ")
            ans = "reference" if x["is_reference"] else ("-" if not x["same_answers"] else
                  f"{verdict if not k else ''}{x['same_answers'][0]}/{x['same_answers'][1]} same")
            kl_col = "reference" if x["is_reference"] else (f"{verdict}{k['kl']:.5f}" if k else
                                                                "not measured" if x["quality"] == NOT_MEASURED else "-")
            top1 = f"{k['top1_same']:.1%}" if k else "-"
            out.append([x["name"], str(x["rounds"]), f(x["load_s"], 0), f(x["decode_tps"]),
                        "/".join(map(str, x["decode_rounds"])) or "-", f(x["long_tps"]), f(x["first_tps"]),
                        *[f((x["prefill"].get(d) or {}).get("prompt_tps"), 0) for d in depths],
                        f(x["ram_held_mib"]), f(x["rss_anon_mib"]), f(x["resident_end_mib"], 0), f(x["vram_mib"]),
                        kl_col, top1, ans,
                        "dropped" if (x["out_reason"] or "").startswith("dropped") else
                        f"out after r{x['out_after_round']}" if x["out_after_round"] else "in"])
        w = [max(len(r[i]) for r in out) for i in range(len(hdr))]
        for i, r in enumerate(out):
            print("  ".join(c.ljust(w[j]) if j == 0 else c.rjust(w[j]) for j, c in enumerate(r)))
            if i == 0:
                print("  ".join("-" * x for x in w))
        for x in rows:
            for e in dict.fromkeys(x["errors"]):
                print(f"  {x['name']}: error: {e[:200]}")
            if x["out_reason"]:
                print(f"  {x['name']}: out after round {x['out_after_round']}: {x['out_reason']}")
        p = gs["pick"]
        print(f"pick: {p['name']} ({p['why']})" if p else "pick: none yet (no complete candidate with the reference's answers)")
        for a in (p or {}).get("alternatives", []):
            print(f"  trade-off: {a}")
        if gs["reference_stable"] is False:
            print("  note: the reference's own greedy answers changed between rounds, so answer differences are not"
                  " a reliable sign of a numerical change here")
        n = gs.get("kl_noise")
        if any(x["kl"] for x in rows):
            print(f"  quality: KL = mean KL divergence of the next-token distribution from the reference's on a fixed"
                  f" text; DIFFER above {gs['kl_max']}" + (f"; the reference against itself (noise floor): "
                  f"{n['kl']:.5f}, top-1 same {n['top1_same']:.1%}" if n else ""))
        unknown = [x["name"] for x in rows if x["quality"] == NOT_MEASURED and x["rounds"]]
        if unknown:
            print(f"  quality not measured: {', '.join(unknown)}. Nothing showed whether their answers stay the"
                  " reference's, so they cannot win unless their option only moves data: run a quality suite"
                  " (quality-all) on one before choosing it")
        if any(x["quality"] == DIFFERS for x in rows):
            print("  candidates marked DIFFER change the model's predictions (or, without a KL measurement, its greedy"
                  " answers): check their quality with a suite before choosing them on speed")
    return s
