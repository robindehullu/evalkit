"""Studies: find the fastest way to run one model locally, without adding configs to the leaderboards.

A study (explore/<name>.yaml) tunes one set of weights (configs.display_name: model, quant, mode): one base config per
group, an engine or base setup of those weights; one of them may take no images (a text-only variant). `consider:` names options from the engine's catalogue; without it
each group's base is measured as it is. Candidates are compared only within their group. Other quants are other
studies: a smaller quant trades accuracy for speed, which a pick by speed cannot weigh. Measurement is in two passes.

Pass 1 measures what the objective reads. Pass 2 measures the rest, and only for the reference and the candidates
still in the race. RAM is reported and never decides. Quality is judged against the group's reference on a fixed
text (evalkit/scoring.py). The pick is chosen among the candidates still in the race.

`consider:` (evalkit/explore_plan.py) names options from explore/options/<engine>.yaml. Without `consider`, each
group's base is the only candidate. Defaults: two rounds, the standard probe, `min_context` the lowest context of
the groups' base configs.

Results go to explore_run / explore_candidate / explore_measure (SCHEMA.md), not to sample.
"""
import ctypes
import dataclasses
import http.client
import json
import math
import mmap
import os
import statistics
import subprocess
import sys
import time
import uuid
from pathlib import Path

import yaml

from . import code_state, configs, db, engines, explore_plan, explore_race, hw, runner, runqueue, scoring, server_args, site_config, specs, stream, support
from .engines import llama_server

MAX_FAILED = 3  # candidate rounds failing one after another: something is wrong beyond one candidate, stop

PROBE = {"kl_positions": 256, "kl_top": 20, "kl_max": 0.003, "decode_tokens": 1024, "long_tokens": 4096, "reps": 2, "depths": [4096, 16384, 32768, 65536], "cold": True,
         "reasoning_effort": "low", "seed": 42, "score_text": scoring.VERSION, "loss_max": 0.05}
# Probe settings that judge quality without changing what the rounds measure: left out of the study's hash, so a
# study whose quality settings change continues its run. (score_positions: a cap on the positions scored.)
JUDGING = ("kl_", "score_", "loss_max")
FIRST_TOKENS = PREFILL_TOKENS = 64   # max_tokens of the first answer and of the answer at each prefill depth


def probe_params(study: dict) -> dict:
    """A study's probe settings: PROBE with the study's `probe` over it."""
    return {**PROBE, **(study.get("probe") or {})}


SPEED_SUITE = "speed-memory"   # the decode probes ask this suite's questions

LONG_PROMPT = ("Write a detailed history of computing, from mechanical calculators to today's GPUs, in clear "
               "sections with headings. Be thorough.")

KL_WARMUP = 32   # tokens of context before the first measured position
# What makes a probe an error row instead of a crash: the server failed the request or answered something evalkit
# cannot read (runner.AnswerError). Anything else is a bug and crashes.
PROBE_ERRORS = (runner.AnswerError,)
# What makes a candidate round "failed" (it stops racing) instead of a crash: its server would not start, its
# requests failed (two in a row end the round: ServerDown), or reading its process state failed.
CANDIDATE_ERRORS = (runner.ServerStartError, runner.ServerDown, runner.AnswerError, OSError)

STAGE2_ESTIMATE = 2   # combinations a planned study's stage 2 is assumed to try per group (at most 8 are ever tried)
SCORE_ESTIMATE = 2    # setups scored per group whose engine scores: the reference and the best candidate, typically
SCORE_S = 90          # s per scored setup: a start and the text (llama.cpp ~1.5-2 min, Strata and QEngine ~1 min)

TIE = 0.03          # speeds within 3% count as equal: then the candidate changing the fewest options wins. A run that
                    # knows its engine's spread (spec `compare`) measures its margin instead (`_margin`)
RAM_TOL = 0.05      # RAM within 5% (and at least RAM_TOL_MIB) counts as equal, for the report
RAM_TOL_MIB = 512

# ---------- study files ----------

def load_all(root: Path, check=True) -> dict:
    """Every study by name. check: the option catalogue and every study against their schemas (spec_errors);
    SpecError lists the problems of all files."""
    out = {}
    for f in sorted((site_config.files_root(root) / "explore").glob("*.yaml")):
        s = yaml.safe_load(f.read_text())
        s.setdefault("name", f.stem)
        out[s["name"]] = s
    if check:
        specs.raise_if(spec_errors(root, out, configs.load_all(root)))
    return out


def apply_defaults(study: dict, cfgs: dict | None) -> dict:
    """Fill two rounds, the standard probe, and `min_context` from the groups' base configs when the file omits them."""
    study.setdefault("rounds", 2)
    study["probe"] = probe_params(study)
    if study.get("min_context") is None and cfgs:
        ctxs = []
        for grp in (study.get("groups") or {}).values():
            base = (cfgs or {}).get(grp.get("base") if isinstance(grp, dict) else None)
            if base is None:
                continue
            ctx = engines.of(apply_change(base, grp.get("change"))).settings(apply_change(base, grp.get("change"))).get("context")
            if ctx is not None:
                ctxs.append(ctx)
        if ctxs:
            study["min_context"] = min(ctxs)
    return study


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
    are depths the study measures, and no group's base setup has less context than `min_context`."""
    where, errs = f"study {study.get('name')}", []
    params = probe_params(study)
    depths = params["depths"]
    for d in ((study.get("objective") or {}).get("prefill") or {}):
        if d not in depths:
            errs.append(f"{where}.objective.prefill: depth {d} is not one the study measures ({', '.join(map(str, depths))})")
    if study.get("min_context") and cfgs is not None:
        for g, grp in study["groups"].items():
            if grp["base"] not in cfgs:
                continue
            base = apply_change(cfgs[grp["base"]], grp.get("change"))
            ctx = engines.of(base).settings(base).get("context")
            if study.get("min_context") and ctx is not None and ctx < study["min_context"]:
                errs.append(f"{where}.groups.{g}: base {study['groups'][g]['base']} has {ctx} tokens of context, less"
                            f" than min_context {study['min_context']}")
    return errs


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
    """[{group, name, axes, cfg, is_reference}] in run order: one candidate per group, the group's base after its
    `change`. That candidate is the reference. A study with `consider` builds its candidates in explore_plan.plan."""
    out = []
    for group in study["groups"]:
        cfg = group_base(study, cfgs, group)
        name = "reference"
        cfg["name"] = f"explore-{study['name']}-{group}-{name}"
        out.append({"group": group, "name": name, "axes": {}, "cfg": cfg, "is_reference": 1})
    return out

def study_hash(study, params):
    """What makes measurements comparable: the probe settings and each group's base setup. Axes, exclusions,
    rounds and racing are left out, so changing them continues the same run: candidates are matched by their
    setup (config hash), so a measured setup is never run again under a new name, and setups no longer in the
    study file are reported as dropped."""
    return db.sha({"probe": {k: v for k, v in params.items() if not k.startswith(JUDGING)},
                   "groups": {g: {"base": v["base"], "change": v.get("change")} for g, v in study["groups"].items()}})

def variants(study, cfgs) -> dict:
    """{weights: [groups]}: the weights (configs.display_name: model, quant, mode) of each group's base config
    after its change. A study covers one (specs checks it); a group that takes no images is a variant of its own on
    the leaderboards (configs.variant) but has the same name. Groups whose base is unknown or names no model
    (`info.model`, so no weights are known) are left out."""
    out = {}
    for g, grp in study["groups"].items():
        base = cfgs.get(grp.get("base"))
        if base is not None and (base.get("info") or {}).get("model"):
            out.setdefault(configs.display_name(apply_change(base, grp.get("change"))), []).append(g)
    return out


def without_thinking(study, cfgs) -> list:
    """The groups of `variants` whose setup answers without thinking (support.thinks). models.yaml is not asked: a model
    that has none is the same in every group."""
    return [g for gs in variants(study, cfgs).values() for g in gs
            if not support.thinks(apply_change(cfgs[study["groups"][g]["base"]], study["groups"][g].get("change")), {})]


def group_base(study, cfgs, group) -> dict:
    """A copy of a group's base config with the group's own `change` applied."""
    g = study["groups"][group]
    if g["base"] not in cfgs:
        raise KeyError(f"group {group}: unknown base config {g['base']}")
    base = cfgs[g["base"]]
    if not engines.of(base).studies:
        raise ValueError(f"group {group}: studies cannot change the setup of base {g['base']} (engine {base['engine']})")
    return apply_change(base, g.get("change"))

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
    """The model server's process id."""
    return srv.pid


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
        try:
            listed = llama_server.next_tokens(lambda body: _post_json(base + "/completion", body), toks[:k], top, seed)
        except llama_server.NoProbabilities as e:
            raise runner.RequestRefused(str(e)) from None
        ids.append([t for t, _ in listed])
        lps.append([round(lp, 5) for _, lp in listed])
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
        pr.store({"probe": "dist", "rep": 1, "status": "ok", "started_at": t0, "duration_s": round(time.time() - t0, 1),
                  "prompt_tokens": len(d["ids"]), "extra": d})
        print(f"    dist: {len(d['ids'])} positions in {time.time() - t0:.0f}s", flush=True)
    except PROBE_ERRORS as e:
        pr.store({"probe": "dist", "rep": 1, "status": "error", "started_at": t0, "duration_s": round(time.time() - t0, 1),
                  "error": f"{type(e).__name__}: {e}"[:2000]})
        print(f"    dist: failed: {type(e).__name__}: {e}"[:300], flush=True)


# ---------- the long-context recall task: for options that change the KV cache, the context or positions ----------
#
# A score on ordinary text cannot clear such an option: most of a text can be predicted from nearby words, so damage
# far back in the context does not show (explore/LEARNINGS.md, "Scoring a fixed text"). The candidate, and its group's
# reference, answer the suite's recall task in pass 2. The task's own grader scores both, and a candidate may not
# score lower than its reference (`recall_verdict`).

RECALL_SUITE = "contract-recall-2000-clauses"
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
    row["duration_s"] = round(time.time() - t0, 1)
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
            r = runner.common_reply(self.srv.engine, r)
            msg, tm = r["choices"][0]["message"], r.get("timings", {})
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
        row.update(duration_s=round(time.time() - t0, 2), vram_mib=c["vram_peak_mib"], rss_mib=c["rss_peak_mib"],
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


def prefill_prompt(eng, cfg: dict, text: str, depth: int, base: str) -> str:
    """A prefill probe's prompt: `depth` tokens of `text` (repeated when it is shorter) and a question. cfg: the
    candidate's config, not its resolved setup, which has no paths: an engine's tokenizer may be a program of its own."""
    cfg = configs.expand(cfg)
    chunk = text
    while len(eng.tokenize(cfg, [chunk], base)[0]) < depth:
        chunk += "\n\n" + text
    chunk = eng.prefix_by_tokens(cfg, chunk, depth, base)
    if not eng.cache_control:   # a first line no prompt had: nothing of it can be in the cache
        chunk = f"Document {uuid.uuid4().hex}\n\n{chunk}"
    return chunk + "\n\nIn one sentence: what kind of document is this?"


def run_candidate(con, root, spec, cfg, cand_id, rnd, params, label, lead=()):
    """Pass 1 of one candidate (spec: its resolved setup, cfg: its config): the probes the objective reads. lead: the
    prefill depths the study's objective reads (objective_depths); they run right after the decode probes. Dist, the
    other depths and the recall task are pass 2 (`_pass2`)."""
    files = model_files(spec)
    pr = None
    if params.get("cold", True):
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
                      "duration_s": srv.load_s, **snap})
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
            decode()
            text = long_text(root)

            def prefill(depth):
                if ctx and depth + 512 > ctx:
                    print(f"    prefill {depth}: skipped, context is {ctx}", flush=True)
                    return
                ask(f"prefill:{depth}", prefill_prompt(srv.engine, cfg, text, depth, srv.base), PREFILL_TOKENS,
                    cache_prompt=False)

            first = [d for d in params["depths"] if d in lead]
            for depth in first:
                prefill(depth)
            snap = snapshot(srv, spec)
            pr.store({"probe": "end", "rep": 1, "status": "ok", "started_at": time.time(), **snap})
        return "ok"
    except CANDIDATE_ERRORS as e:
        print(f"  {label} round {rnd}: failed: {type(e).__name__}: {e}", flush=True)
        (pr or Probe(con, None, spec, cand_id, rnd, params)).store(
            {"probe": "load" if pr is None else "abort", "rep": 1, "status": "error", "started_at": t0,
             "error": f"{type(e).__name__}: {e}"[:2000], "duration_s": round(time.time() - t0, 1)})
        return "blocked" if isinstance(e, runner.PortBusy) else "error"


def _ctx(spec):
    return (spec.get("settings") or {}).get("context")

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
    row["duration_s"] = round(time.time() - t0, 1)
    Probe(con, None, spec, cand_id, 0, params).store(row)
    return row["status"] == "ok"

def _store_plan(con, run_id: int, study: dict, notes: dict):
    """Give a continued run's spec the options its study file names now: stage 2 and the quality verdicts read them
    there. An option the file no longer considers keeps its note, for the candidates already measured."""
    spec = json.loads(con.execute("SELECT spec FROM explore_run WHERE id=?", (run_id,)).fetchone()[0])
    old = spec.get("plan") or {}
    spec["consider"] = study["consider"]
    spec["options"] = {**(spec.get("options") or {}), **(study.get("options") or {})}
    spec["plan"] = {g: new + [n for n in old.get(g, []) if n["option"] not in {x["option"] for x in new}]
                    for g, new in notes.items()}
    con.execute("UPDATE explore_run SET spec=? WHERE id=?", (db.jdump(spec), run_id))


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
    cfgs = configs.load_all(root)
    apply_defaults(study, cfgs)
    params = {**probe_params(study), "speed_prompts": speed_prompts(root)}
    rounds = rounds or study.get("rounds", 2)
    planned = explore_plan.is_planned(study)
    h = study_hash(study, params)
    prev = None if new else con.execute(
        "SELECT id, spec FROM explore_run WHERE study=? AND study_hash=? AND status!='done' ORDER BY id DESC LIMIT 1",
        (name, h)).fetchone()
    if prev:
        stored = json.loads(prev["spec"])
        study = with_stored_limits({**study, "objective": stored.get("objective", study.get("objective"))}, stored)
    facts = plan_notes = None
    if planned:   # decide what to try from the facts, measured once per run (a resumed run keeps its facts)
        prev_spec = json.loads(prev["spec"]) if prev else {}
        facts = prev_spec.get("facts")
        if facts is None and dry_run and not survey:   # the survey needs the GPU to itself
            consider = study["consider"] if isinstance(study["consider"], str) else ", ".join(study["consider"])
            print(f"study {name}: considers {consider} in groups {', '.join(study['groups'])}; the"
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
        if planned:
            _store_plan(con, run_id, study, plan_notes)
        print(f"continuing study run {run_id}", flush=True)
    else:
        code = code_state.code_state()
        if code["dirty"]:
            print(f"warning: evalkit's code has uncommitted changes; this study records commit {code['commit']}"
                  f" + changes {code['diff_sha'][:12]}", flush=True)
        env_id = configs.environment_id(con)
        gpus = explore_race.gpu_names(json.loads(con.execute("SELECT spec FROM environment WHERE id=?",
                                                             (env_id,)).fetchone()[0]))
        spec = {**study, "probe": params, "variant": next(iter(variants(study, cfgs)), None),
                **({"facts": facts, "plan": plan_notes} if planned else {}),
                # what speeds are compared with, as it stood when the run started (explore_race.compare_spec)
                "compare": explore_race.compare_spec(con, gpus, study.get("objective")),
                # an engine without enough history: any gain over the reference gets every round (`_ahead`)
                "beat_noise": True,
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
            print(f"rounds after the first, {g}: {rounds_note(rspec, eng, rounds)}", flush=True)
    lease.attach(explore_run_id=run_id)
    status = "interrupted"   # until every step has returned: a run saved as done is never continued
    try:
        ended = _run_stage(con, root, run_id, study, cands, 1, rounds, params, drop=not only, lease=lease)
        if ended == "done":
            ended = _pass2(con, root, run_id, study, cands, params, lease=lease)
            if ended == "done" and study.get("race", True):
                eliminate(con, run_id, _last_round(con, run_id), rounds_left=False)
        if planned and ended == "done":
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
            _recall_references(cands + c2)
            if c2:
                ended = _run_stage(con, root, run_id, study, c2, 2, rounds, params, drop=not only, lease=lease,
                                   earlier=cands)
                if ended == "done":
                    ended = _pass2(con, root, run_id, study, cands + c2, params, lease=lease)
                    if ended == "done" and study.get("race", True):
                        eliminate(con, run_id, _last_round(con, run_id), rounds_left=False)
            cands = cands + c2
        if ended == "done":
            ended = _score_stage(con, root, run_id, study, cands, params, lease=lease)
        status = ended
    finally:
        con.execute("UPDATE explore_run SET status=?, finished_at=? WHERE id=?", (status, time.time(), run_id))
        con.commit()
    return run_id

def scored_estimate(candidates_per_group: dict, anchor=False) -> int:
    """Setups scored after the speed rounds: per group whose engine scores, SCORE_ESTIMATE (or as many candidates as
    it has); a group of the reference alone scores nothing, unless an anchor compares its pick."""
    return sum(min(SCORE_ESTIMATE, n) if n > 1 else int(anchor) for n in candidates_per_group.values())


def estimate(study, cfgs, root: Path | None = None) -> dict:
    """{starts, scored, eta_s}: the server starts of the speed rounds (estimate_starts) and the setups scored after
    them (scored_estimate; a planned study's groups count as having several candidates)."""
    study = apply_defaults(dict(study), cfgs)
    starts = estimate_starts(study, cfgs, root)
    scores = lambda g: engines.of(cfgs[study["groups"][g]["base"]]).scores
    if explore_plan.is_planned(study):
        per_group = {g: SCORE_ESTIMATE for g in study["groups"] if scores(g)}
    else:
        per_group = {g: 1 for g in study["groups"] if scores(g)}
    scored = scored_estimate(per_group, bool(study.get("anchor")))
    return {"starts": starts, "scored": scored, "eta_s": eta_s(starts, scored)}


def estimate_starts(study, cfgs, root: Path | None = None) -> int:
    """Server starts of the speed rounds before racing: a study without `consider` measures each group's base;
    with `consider`, an upper bound, as the plan needs the survey: per group the reference and every level of every
    option the study considers (read from the option catalogue under `root`), plus a few stage-2 combinations."""
    rounds = study.get("rounds") or 2
    if explore_plan.is_planned(study):
        if root is None:
            raise ValueError("estimating a study with consider needs the repo root, to read its option catalogue")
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
            con.execute("UPDATE explore_candidate SET out_after_round=?, out_code=?, out_reason=?, is_reference=0 WHERE id=?",
                        (done, "dropped", "dropped from the study file", r["id"]))
            print(f"  {r['grp']}/{r['name']}: dropped from the study file (its {done} round(s) stay in the report)",
                  flush=True)
    con.commit()
    return ids


def _run_stage(con, root, run_id, study, cands, stage, rounds, params, drop=True, lease=None, earlier=()) -> str:
    """Pass 1 of one stage, raced at every round boundary and after the last round. Round 1 runs every candidate;
    a later round, in reverse order, runs those still in the race (a group whose only candidate left is its reference
    runs no more rounds). A group whose engine's spread is known (`compares`) runs a later round only for the
    comparisons still open (`open_pairs`), both sides of each and the reference, up to `max_rounds` of them: also
    candidates of the `earlier` stage. Between candidates it stops when another process took the GPU lease
    (runqueue.LeaseLost)."""
    ids = _register(con, run_id, study, cands, stage, drop)
    rspec = {**json.loads(con.execute("SELECT spec FROM explore_run WHERE id=?", (run_id,)).fetchone()[0] or "{}"),
             "race": study.get("race", True)}
    race, tag = rspec["race"], f"stage {stage} " if stage > 1 else ""
    lead = objective_depths(study.get("objective"))
    # stage 1 of a planned study tries one option at a time: one that does not help on its own is out
    one_at_a_time = explore_plan.is_planned(study) and stage == 1
    engine = {c["group"]: ids[(c["group"], c["name"])][1].get("engine") for c in cands}
    last = {g: last_round(rspec, e, rounds) for g, e in engine.items()}
    pool = [c for c in earlier if c["group"] in engine] + list(cands)
    for c in earlier:
        r = con.execute("SELECT id, spec FROM explore_candidate WHERE explore_run_id=? AND grp=? AND name=?",
                        (run_id, c["group"], c["name"])).fetchone()
        ids.setdefault((c["group"], c["name"]), (r["id"], json.loads(r["spec"])))
    mine = {ids[(c["group"], c["name"])][0] for c in cands}
    runs = _Rounds(con, root, run_id, params, lease, f"{tag}", len(cands) * rounds)
    for rnd in range(1, max(last.values(), default=rounds) + 1):
        chosen = mine   # the candidates that run this round
        if race and rnd > 1:
            eliminate(con, run_id, rnd - 1)   # once per round boundary; decisions are stored
            if one_at_a_time:
                prune_unhelpful(con, run_id, rnd - 1)
            s, chosen = summary(con, run_id, max_round=rnd - 1), set()
            for g in engine:
                if rnd > last[g]:
                    continue
                rows = [r for r in s["groups"][g]["rows"] if r["out_after_round"] is None]
                left = [r for r in rows if r["candidate_id"] in mine]
                if not any(not r["is_reference"] for r in left):
                    if left:
                        print(f"round {rnd}, {g}: only the reference is left, it runs no more rounds", flush=True)
                    continue
                if not compares(rspec, engine[g]):
                    chosen |= {r["candidate_id"] for r in left}
                    continue
                pairs = open_pairs(rows, rspec.get("min_context"))
                again = {r["candidate_id"]: r["name"] for pair in pairs for r in pair}
                ref = _reference(rows)
                if again and ref:   # in every round: what a round's speeds are read against
                    again[ref["candidate_id"]] = ref["name"]
                chosen |= set(again)
                print(f"round {rnd}, {g}: " + ("; ".join(f"{a['name']} against {b['name']}: {_speed_versus(a, b)}"
                                                         for a, b in pairs) + ": still open, they run again"
                                               if pairs else "every comparison is settled"), flush=True)
        if not chosen:
            break
        for c in pool if rnd % 2 else pool[::-1]:
            if ids[(c["group"], c["name"])][0] in chosen and runs.one(rnd, c, ids, lead) == "failed":
                return "failed"
        if race:
            eliminate(con, run_id, rnd)
            if one_at_a_time:
                prune_unhelpful(con, run_id, rnd)
    return "done"


class _Rounds:
    """Runs pass-1 candidate rounds one at a time and counts the ones that fail in a row (MAX_FAILED)."""

    def __init__(self, con, root, run_id, params, lease, tag, total):
        self.con, self.root, self.run_id, self.params, self.lease, self.tag, self.total = \
            con, root, run_id, params, lease, tag, total
        self.queued = runqueue.queue_item_env() is not None
        self.i = self.failed_in_a_row = 0

    def one(self, rnd, c, ids, lead=()) -> str | None:
        """Pass 1 of round rnd of candidate c (`ids` from _register), unless it was done in an earlier, interrupted
        invocation or the candidate is out of the race. "failed" when the stage must stop."""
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
        res = run_candidate(con, self.root, spec, c["cfg"], cid, rnd, self.params, f"{c['group']}/{c['name']}",
                            lead=lead)
        self.failed_in_a_row = self.failed_in_a_row + 1 if res != "ok" else 0
        if res == "blocked" or self.failed_in_a_row >= MAX_FAILED:
            print(f"stopped: {'the server port is taken' if res == 'blocked' else f'{self.failed_in_a_row} candidate rounds in a row failed'}"
                  " (see the errors above); run the study again to continue", flush=True)
            return "failed"
        return None


def _recall_references(cands):
    """A group's reference answers the recall task too when one of its candidates does: the verdict compares them."""
    groups = {c["group"] for c in cands if c.get("recall")}
    for c in cands:
        if c["is_reference"] and c["group"] in groups:
            c["recall"] = True


def _between(con, run_id, lease, queued):
    """Between two server starts: stop when another process took the GPU lease (runqueue.LeaseLost)."""
    if lease is not None:
        lease.check()


def _pass2(con, root, run_id, study, cands, params, lease=None) -> str:
    """Pass 2: the probes the objective does not read (KL, the other prefill depths, the recall task), only for the
    reference and the candidates still in the race. A resumed study skips a candidate that already has them."""
    s = summary(con, run_id)
    lead = set(objective_depths(study.get("objective")))
    rest = [d for d in params["depths"] if d not in lead]
    queued = runqueue.queue_item_env() is not None
    todo = []
    for c in cands:
        row = next((r for r in (s["groups"].get(c["group"]) or {}).get("rows", []) if r["name"] == c["name"]), None)
        if row is None or row["out_after_round"] is not None or not row["rounds"]:
            continue
        cid = row["candidate_id"]
        spec = json.loads(con.execute("SELECT spec FROM explore_candidate WHERE id=?", (cid,)).fetchone()[0] or "{}")
        have = {r[0] for r in con.execute("SELECT probe FROM explore_measure WHERE candidate_id=? AND status='ok'",
                                          (cid,))}
        need_dist = bool(params.get("kl_positions") and "dist" not in have)
        need_depth = any(f"prefill:{d}" not in have for d in rest)
        need_recall = c.get("recall") and "recall" not in have
        if need_dist or need_depth or need_recall:
            todo.append((c, cid, row["rounds"], need_dist, need_depth, need_recall, spec))
    print(f"pass 2: {len(todo)} candidate(s) still in the race", flush=True)
    failed = 0
    for i, (c, cid, rnd, need_dist, need_depth, need_recall, spec) in enumerate(todo, 1):
        _between(con, run_id, lease, queued)
        print(f"[pass 2 {i}/{len(todo)}] {c['group']}/{c['name']}", flush=True)
        try:
            runner.stop_kept(root / "data")
            with runner.Server(spec, root / "data" / "logs", con=con) as srv:
                pr = Probe(con, srv, spec, cid, rnd, params)
                if need_dist and srv.engine.distributions:
                    measure_dist(pr, srv, root, params)
                if need_depth:
                    text = long_text(root)
                    ctx = _ctx(spec)
                    for depth in rest:
                        if f"prefill:{depth}" in {r[0] for r in con.execute(
                                "SELECT probe FROM explore_measure WHERE candidate_id=? AND status='ok'", (cid,))}:
                            continue
                        if ctx and depth + 512 > ctx:
                            print(f"    prefill {depth}: skipped, context is {ctx}", flush=True)
                            continue
                        pr.ask(f"prefill:{depth}", prefill_prompt(srv.engine, c["cfg"], text, depth, srv.base),
                               PREFILL_TOKENS, cache_prompt=False)
                if need_recall:
                    measure_recall(pr, srv, spec, root)
            failed = 0
        except CANDIDATE_ERRORS as e:
            print(f"  {c['group']}/{c['name']} pass 2: failed: {type(e).__name__}: {e}", flush=True)
            failed += 1
            if isinstance(e, runner.PortBusy) or failed >= MAX_FAILED:
                return "failed"
    return "done"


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
    row["duration_s"] = round(time.time() - t0, 1)
    Probe(con, None, spec, cand_id, 0, params).store(row)
    return row["status"] == "ok"


def with_stored_limits(study: dict, stored: dict) -> dict:
    """A resumed study keeps `min_context` as the run stored it."""
    out = dict(study)
    for k in ("min_context",):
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
    cands = con.execute("SELECT id, out_after_round, (SELECT COUNT(DISTINCT m.round) FROM explore_measure m WHERE"
                        " m.candidate_id = c.id AND m.probe = 'end') AS ran FROM explore_candidate c"
                        " WHERE explore_run_id=?", (run_id,)).fetchall()
    done = con.execute("SELECT COUNT(*) FROM (SELECT DISTINCT m.candidate_id, m.round FROM explore_measure m"
                       " JOIN explore_candidate c ON c.id = m.candidate_id WHERE c.explore_run_id=? AND m.probe='end')",
                       (run_id,)).fetchone()[0]
    total = 0
    for c in cands:
        total += c["out_after_round"] if c["out_after_round"] is not None else max(rounds, c["ran"])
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
            nxt = None
            for r in ranking(gs["rows"], stored.get("min_context"), stored.get("objective")):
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


def eta_s(units: int, scored: int = 0) -> int:
    """~4 min per server start (cold load, ~10k decoded tokens, three prefill depths), ~1.5 min per scored setup."""
    return units * 240 + scored * SCORE_S

def speed(r):
    """One speed per candidate: the median of its short-answer and long-answer decode speeds."""
    return _med([r["decode_tps"], r["long_tps"]])


def value(r):
    """What the pick maximises: the study's objective (summary's `merit`, against the reference), else the speed."""
    return r["merit"] if "merit" in r else speed(r)


def merit(r, ref, objective) -> float | None:
    """The weighted geometric mean of a candidate's speeds against its reference's: `decode` weighs speed(), and
    `prefill: {depth: weight}` the prompt processing at that depth. None when one of them was not measured.
    Without an objective, the speed itself."""
    if not objective:
        return speed(r)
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
        x["loop"] |= stream.loops(text)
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


def recall_verdict(r, ref) -> tuple[str, str]:
    """What the long-context recall task says about a candidate against its reference, and why. HOLDS: it does not need
    the task, passed it, or scored no lower than the reference. A reference that scores 0 shows nothing, since no
    candidate can score lower."""
    score, theirs = r["recall_score"], ref["recall_score"]
    if not r["recall_needed"] or r["recall"]:
        return HOLDS, ""
    if score is None:
        return NOT_MEASURED, "the long-context recall task has not run"
    if theirs is None:
        return DIFFERS, f"scores {score:.0%} on the long-context recall task, which the reference has not run"
    if score < theirs:
        return DIFFERS, f"scores {score:.0%} on the long-context recall task, the reference {theirs:.0%}"
    if theirs == 0:
        return NOT_MEASURED, "the long-context recall task shows nothing: the reference scores 0% too"
    return HOLDS, ""


def recall_text(r) -> str:
    """A candidate's result on the recall task, in words."""
    return "not run" if r["recall"] is None else "passed" if r["recall"] else f"scored {r['recall_score']:.0%}"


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
    recall, recall_why = recall_verdict(r, ref)
    if recall == DIFFERS:
        return DIFFERS, recall_why
    if r["kl"] and r["kl"]["kl"] <= kl_max:
        if recall == NOT_MEASURED:
            return NOT_MEASURED, f"predictions as the reference's on short text, but {recall_why}"
        return SAME, f"KL {r['kl']['kl']:.5f}, within {kl_max}"
    c = r["score"]
    if c is None:
        return NOT_MEASURED, r["score_note"] or "no text loss measured yet"
    if c["difference"] > c["margin"]:
        return DIFFERS, f"text loss {c['difference']:+.3f} ± {c['margin']:.3f}: worse beyond the margin"
    if c["difference"] + c["margin"] > loss_max:
        return NOT_MEASURED, (f"text loss {c['difference']:+.3f} ± {c['margin']:.3f}: a loss up to"
                              f" {c['difference'] + c['margin']:.3f} cannot be ruled out (loss_max {loss_max})")
    if recall == NOT_MEASURED:
        return NOT_MEASURED, f"no loss found on the text, but {recall_why}"
    return HOLDS, f"no loss found: text loss {c['difference']:+.3f} ± {c['margin']:.3f}, within loss_max {loss_max}"


def _ram_eq(a, b):
    return abs(a - b) <= max(RAM_TOL_MIB, RAM_TOL * max(a, b))


def _speed_rounds(ok) -> dict:
    """Per round: decode and long tok/s, and prefill prompt tok/s by depth."""
    out = {}
    for m in ok:
        slot = out.setdefault(m["round"], {"decode": [], "long": [], "prefill": {}})
        if m["probe"].startswith("decode:"):
            slot["decode"].append(m["gen_tps"])
        elif m["probe"] == "long":
            slot["long"].append(m["gen_tps"])
        elif m["probe"].startswith("prefill:"):
            slot["prefill"].setdefault(int(m["probe"].split(":")[1]), []).append(m["prompt_tps"])
    return {rd: {"decode_tps": _med(v["decode"]), "long_tps": _med(v["long"]),
                 "prefill": {d: {"prompt_tps": _med(ps), "gen_tps": None, "prompt_tokens": None}
                             for d, ps in v["prefill"].items()}}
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
    return out


def comparable(rows, objective=None) -> list:
    """The rows with speeds (and merit) over the rounds they all ran, as RAM is already compared. Rows with a
    `compare` are compared in pairs, over the rounds each pair ran (`gain`), and stay as they are."""
    if any(r.get("compare") for r in rows):
        return list(rows)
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


def margin(rspec: dict, engine: str) -> float:
    """The margin of a run without a measured spread (`compares`): in one started when evalkit stored the engine's
    largest move between two rounds (`noise` in its spec), that move (explore_race.value_noise), never more than TIE;
    else TIE."""
    noise = explore_race.value_noise(rspec.get("noise"), engine, rspec.get("objective")) \
        if rspec.get("beat_noise") else None
    return TIE if noise is None else min(noise, TIE)


def compares(rspec: dict, engine: str) -> dict | None:
    """What a run compares this engine's speeds with (explore_race.compare_spec), or None when the engine had too
    little history when the run started: then the margin is fixed (`margin`) and every round runs."""
    c = rspec.get("compare")
    s = c and c["engines"].get(engine)
    return {**{k: c[k] for k in ("gain", "z", "max_rounds")}, **s} if s and s["candidates"] >= c["min_candidates"] else None


def last_round(rspec: dict, engine: str, rounds: int) -> int:
    """The last pass-1 round a group may run: the study's `rounds`, or up to `max_rounds` while a comparison is
    open. A study of one round, or without racing, runs what it says."""
    c = compares(rspec, engine) if rspec.get("race", True) and rounds > 1 else None
    return max(rounds, c["max_rounds"]) if c else rounds


def _shared(a, b) -> list:
    return sorted(a["pace"].keys() & b["pace"].keys())


def gain(a, b) -> float:
    """How much faster a is than b (0.01: 1%) in a run with a `compare`: the mean over the rounds both ran of the log
    ratio of their values, so what moved both in a round (heat, other load) cancels. Without a round in common (one
    failed), each over its own rounds."""
    shared = _shared(a, b)
    over = lambda r: statistics.mean(r["pace"][k] for k in shared or r["pace"])
    return math.exp(over(a) - over(b)) - 1


def _margin(a, b) -> float:
    """How far apart two rows' speeds must be to count as different. With a `compare`: z standard errors of the mean
    over the rounds both ran, twice that after one round (one odd round looks like a gain), at least half the gain
    that matters and at most TIE. Otherwise the group's fixed margin (`margin`)."""
    c = a.get("compare")
    if not c:
        return max(r.get("margin", TIE) for r in (a, b))
    n = len(_shared(a, b))
    return min(TIE, max(c["gain"] / 2, c["z"] * c["sd"] * (2 if n < 2 else 1 / math.sqrt(n))))


def _pct(m) -> str:
    return f"{m:.0%}" if m == TIE else f"{m:.1%}"


def _faster(a, b):     # a clearly faster than b
    return gain(a, b) > _margin(a, b) if a.get("compare") else value(a) > value(b) * (1 + _margin(a, b))


def _no_slower(a, b):  # a not clearly slower than b
    return gain(a, b) >= -_margin(a, b) if a.get("compare") else value(a) >= value(b) * (1 - _margin(a, b))


def _ahead(r, ref) -> bool:
    """In a run with `beat_noise`, r scored above the reference at all, however little: it runs every round, so noise
    and a real gain can be told apart."""
    return bool(r.get("beat_noise")) and ref is not None and r is not ref and _valued(r, ref) \
        and value(r) > value(ref)


def could_gain(a, b) -> bool:
    """In a run with a `compare`: a is not clearly faster than b, but may still be faster by the gain that matters."""
    return _valued(a, b) and not _faster(a, b) and gain(a, b) + _margin(a, b) >= a["compare"]["gain"]


def _in_play(r, other, ref) -> bool:
    """While rounds are left: another round may still show that r beats `other`."""
    return could_gain(r, other) if r.get("compare") else _ahead(r, ref)


def open_pairs(rows, min_context=None) -> list:
    """The comparisons of a group another round can settle, as (a, b) where a must be faster than b to be preferred:
    every candidate against the reference, and the fastest against the others (the one changing fewer options wins a
    tie). rows: a group's summary rows still in the race, with a `compare`."""
    rows = [r for r in _eligible(rows, min_context) if r["quality"] != DIFFERS]
    ref, rest = _reference(rows), [r for r in rows if not r["is_reference"]]
    pairs = [(r, ref) for r in rest if ref and could_gain(r, ref)]
    if rest:
        top = max(rest, key=value)
        for r in rest:
            if r is not top:
                a, b = (r, top) if _changed_axes(r, ref) > _changed_axes(top, ref) else (top, r)
                if could_gain(a, b):
                    pairs.append((a, b))
    return pairs


def _valued(*rows):
    return all(value(r) is not None and (not r.get("compare") or r["pace"]) for r in rows)


def dominates(a, b) -> bool:
    """a is clearly faster than b on the objective."""
    return _valued(a, b) and _faster(a, b)


def equivalent(a, b) -> bool:
    """Speed within noise, and both trusted."""
    return _valued(a, b) and _no_slower(a, b) and _no_slower(b, a) and trusted(a) and trusted(b)


def improves(a, b) -> bool:
    """a is clearly faster than b: an option that helped on its own."""
    return _valued(a, b) and _faster(a, b)


def _speed_versus(a, b) -> str:
    """How a's speed (the objective) compares with b's, in words: '3.6% slower'."""
    if a.get("compare") and _valued(a, b):
        n = len(_shared(a, b))
        return f"{gain(a, b):+.1%} ± {_margin(a, b):.1%} over {n} round{'' if n == 1 else 's'}"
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


def beaten_by(r, rows):
    """The first of rows that pushes r out of the race: one that dominates it, and only a trusted one (the
    reference's quality) can. None when none does."""
    return next((k for k in rows if k is not r and trusted(k) and dominates(k, r)), None)


def objective_depths(objective) -> list[int]:
    """The prefill depths a study's objective reads: a round measures them right after the decode probes."""
    return sorted(int(d) for d in ((objective or {}).get("prefill") or {}))


def _objective_failed(con, cand_ids, rnd, objective) -> bool:
    """Whether a probe the objective reads failed for one of these candidates, in a round up to rnd."""
    probes, decode = ["long", *(f"prefill:{d}" for d in objective_depths(objective))], "probe LIKE 'decode:%'"
    return bool(con.execute(
        f"SELECT 1 FROM explore_measure WHERE candidate_id IN ({','.join('?' * len(cand_ids))}) AND round<=?"
        f" AND status='error' AND ({decode} OR probe IN ({','.join('?' * len(probes))})) LIMIT 1",
        (*cand_ids, rnd, *probes)).fetchone())


def _rounds_left(s, g, after_round: int) -> bool:
    """Whether group g may run another pass-1 round after this one (`last_round`)."""
    rspec = json.loads(s["run"]["spec"] or "{}")
    engine = next((r["engine"] for r in s["groups"][g]["rows"] if r["is_reference"]), None)
    return after_round < last_round(rspec, engine, s["run"]["rounds"] or 0)


def _last_round(con, run_id: int) -> int:
    """The last pass-1 round any candidate of the run finished."""
    return con.execute("SELECT MAX(m.round) FROM explore_measure m JOIN explore_candidate c ON c.id = m.candidate_id"
                       " WHERE c.explore_run_id=? AND m.probe='end'", (run_id,)).fetchone()[0] or 0


def prune_unhelpful(con, run_id: int, after_round: int):
    """Stage 1 of a planned study, after a pass-1 round: an option that is not clearly faster than the reference
    stops. It can neither win (within the margin the reference changes fewer options) nor be combined. A failed objective
    probe leaves the candidate in, so a later round can still measure it, and so does a comparison with the reference
    that is still open (`_in_play`) while rounds are left."""
    s = summary(con, run_id, max_round=after_round)
    rspec = json.loads(s["run"]["spec"] or "{}")
    objective = rspec.get("objective")
    for g, gs in s["groups"].items():
        rows = comparable([r for r in gs["rows"] if r["out_after_round"] is None], objective)
        ref = _reference(rows)
        if ref is None or not ref["rounds"]:
            continue
        for r in rows:
            if r["is_reference"] or r["stage"] != 1 or len(r["axes"]) != 1 or not r["rounds"]:
                continue
            if _objective_failed(con, [r["candidate_id"], ref["candidate_id"]], after_round, objective):
                continue
            if improves(r, ref) or (_rounds_left(s, g, after_round) and _in_play(r, ref, ref)):
                continue
            why = (f"not clearly faster than the reference ({_speed_versus(r, ref)}; an option helps when"
                   f" it is more than {_pct(_margin(r, ref))} faster)")
            con.execute("UPDATE explore_candidate SET out_after_round=?, out_code=?, out_reason=? WHERE id=? AND out_after_round IS NULL",
                        (after_round, "not_faster", why, r["candidate_id"]))
            print(f"  {g}/{r['name']}: out after round {after_round}: {why}", flush=True)
    con.commit()


def race_out(rows, objective=None, rounds_left=False) -> dict:
    """{candidate id: (code, why)} for the candidates of one group the race stops (`eliminate`): failed ones, duplicates
    (the simplest of equivalent candidates stays) and dominated ones (`beaten_by`). rows: the group's summary rows.
    rounds_left: more rounds follow, so a candidate that may still prove faster (`_in_play`) is no duplicate yet."""
    rows = comparable([r for r in rows if r["out_after_round"] is None], objective)
    ref = _reference(rows)
    out = {}
    for r in rows:
        if not r["rounds"] or not speed(r):
            err = (r["errors"] or ["no complete round"])[-1]
            out[r["candidate_id"]] = ("failed", f"failed: {err[:160]}")
    alive = [r for r in rows if r["candidate_id"] not in out]
    # duplicates: keep the simplest (fewest options changed from the reference), then the earliest
    alive.sort(key=lambda r: (not r["is_reference"], _changed_axes(r, ref), r["candidate_id"]))
    kept = []
    for r in alive:
        twin = next((k for k in kept if equivalent(k, r) and not (rounds_left and _in_play(r, k, ref))), None)
        if twin and not r["is_reference"]:
            out[r["candidate_id"]] = ("same_as", f"same as {twin['name']} (speed within noise, same quality)")
        else:
            kept.append(r)
    for r in kept:
        if r["is_reference"]:
            continue
        by = beaten_by(r, kept)
        if by:
            out[r["candidate_id"]] = ("beaten_by", f"beaten by {by['name']} ({versus(by, r)})")
    return out


def eliminate(con, run_id: int, after_round: int, rounds_left=None):
    """Racing, after a pass-1 round: duplicates and dominated candidates stop; failed ones stop (`race_out`). Stored
    in explore_candidate.out_after_round / out_reason, so a resumed study keeps the same decisions. rounds_left: whether
    another round may follow; by default what the group may still run (`_rounds_left`)."""
    s = summary(con, run_id, max_round=after_round)
    rspec = json.loads(s["run"]["spec"] or "{}")
    for g, gs in s["groups"].items():
        rows = [r for r in gs["rows"] if r["out_after_round"] is None]
        out = race_out(rows, rspec.get("objective"),
                       _rounds_left(s, g, after_round) if rounds_left is None else rounds_left)
        ran = {r["candidate_id"]: r["rounds"] for r in rows}
        for cid, (code, why) in out.items():
            con.execute("UPDATE explore_candidate SET out_after_round=?, out_code=?, out_reason=? WHERE id=? AND out_after_round IS NULL",
                        (min(after_round, ran[cid] or after_round), code, why, cid))
        left = [r["name"] for r in rows if r["candidate_id"] not in out]
        if out:
            print(f"race after round {after_round}, {g}: {len(out)} out, still running: {', '.join(left)}", flush=True)
    con.commit()


def rounds_note(rspec: dict, engine: str, rounds: int) -> str:
    """Which candidates of a group run the pass-1 rounds after the first, in words."""
    if not rspec.get("race", True):
        return "every candidate (no racing)"
    c = compares(rspec, engine)
    if c is None:
        seen = (((rspec.get("compare") or {}).get("engines") or {}).get(engine) or {"candidates": 0})["candidates"]
        return (f"every candidate still in the race ({engine}: {seen} earlier candidate(s) with two rounds on this GPU,"
                f" fewer than the {explore_race.NOISE_MIN} its spread needs); speeds within"
                f" {_pct(margin(rspec, engine))} count as equal")
    return (f"only for comparisons that may still hide a gain of {c['gain']:.0%}, up to round"
            f" {last_round(rspec, engine, rounds)} ({engine}: two candidates' difference varies by {c['sd']:.2%} from"
            " round to round)")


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
            return None, "the reference has no text loss measured"
        if not cands:
            return None, "no text loss measured yet"
        for c in cands:
            r = next((r for r in refs if (r["text_hash"], r["ids_hash"]) == (c["text_hash"], c["ids_hash"])), None)
            if r is not None:
                d = dataclasses.asdict(scoring.compare(self._load(r["id"]), self._load(c["id"])))
                d["margin"] = None if math.isinf(d["margin"]) else d["margin"]
                return d, None
        return None, "its text loss is not comparable with the reference's (another text or tokenizer)"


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
        depths = {}
        for m in ok:
            if m["probe"].startswith("prefill:"):
                depths.setdefault(int(m["probe"].split(":")[1]), []).append(m)
        loads = [m for m in ok if m["probe"] == "load"]
        ends = [m for m in ok if m["probe"] == "end"]
        recalls = [json.loads(m["extra"]) for m in ok if m["probe"] == "recall"]
        rounds_done = len({m["round"] for m in ends})
        spec = json.loads(c["spec"]) if c["spec"] else None
        if spec and spec.get("args"):   # stored as pairs; the adapters read a config's list
            spec["args"] = server_args.listed(spec["args"])
        row = {"candidate_id": c["id"], "name": c["name"], "axes": json.loads(c["axes"] or "{}"),
               "is_reference": c["is_reference"], "engine": (spec or {}).get("engine"),
               "rounds": rounds_done, "stage": c["stage"] or 1,
               "rationale": c["rationale"], "hash": c["hash"],
               "context": engines.of(spec).settings(spec).get("context") if spec else None,
               "can_score": bool(spec) and engines.of(spec).scores, "weights": _weights(spec),
               "out_after_round": c["out_after_round"], "out_code": c["out_code"], "out_reason": c["out_reason"],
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
               "ram_rounds": {rd: max(m["rss_mib"] or 0 for m in ends if m["round"] == rd)
                              for rd in sorted({m["round"] for m in ends})},
               "speed_rounds": _speed_rounds(ok),
               "ram_used_peak_mib": max((m["ram_used_mib"] or 0 for m in ok), default=None),
               "vram_mib": max((m["vram_mib"] or 0 for m in loads), default=None),
               "resident_end_mib": _med([m["resident_mib"] for m in ends]),
               "buffers": (json.loads(loads[0]["extra"] or "{}").get("buffers") if loads else None),
               "recall": all(x["passed"] for x in recalls) if recalls else None,
               "recall_score": min((x["score"] for x in recalls), default=None),   # of its worst round
               "texts": {(m["probe"], m["rep"], m["round"]): m["text"] for m in ok if m["probe"].startswith(("decode:", "long"))},
               "checks": answer_checks(ms, params),
               "dists": [json.loads(m["extra"]) for m in ok if m["probe"] == "dist"],
               "_spec": spec}
        groups.setdefault(c["grp"], []).append(row)
    objective, min_context = rspec.get("objective"), rspec.get("min_context")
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
        c = compares(rspec, ref["engine"]) if ref else None
        if c:
            for r in rows:   # complete rounds only, as in the history
                r["pace"] = explore_race.paces({rd: x for rd, x in r["speed_rounds"].items() if rd in r["ram_rounds"]},
                                               objective)
            c["sd"] = explore_race.own_spread(c, [[r["pace"][k] - ref["pace"][k] for k in _shared(r, ref)]
                                                  for r in rows if r is not ref])
            for r in rows:
                r["compare"] = c
                if objective:
                    r["merit"] = 1 + gain(r, ref) if r["pace"] and ref["pace"] else None
        elif rspec.get("beat_noise") and ref and ref["_spec"]:   # one margin per group: its engine's
            m = margin(rspec, ref["_spec"].get("engine"))
            for r in rows:
                r.update(beat_noise=True, margin=m)
        for r in rows:
            for k in ("texts", "dists", "checks", "_spec"):
                del r[k]
        groups[g] = {"rows": rows, "pick": pick(rows, min_context, objective),
                     "reference_stable": ref_stable,
                     "kl_noise": noise, "kl_max": params["kl_max"], "loss_max": params["loss_max"]}
    out = {"run": dict(run), "variant": rspec.get("variant"), "groups": groups}
    if rspec.get("anchor") in groups:
        out["anchor"] = anchor(groups, rspec["anchor"], scores, objective)
    return out


def _eligible(rows, min_context=None):
    """Complete candidates still in the race that may be chosen on speed, before their quality is known: a candidate
    the race stopped is out, and so is one under the minimum context."""
    return [r for r in rows if r["rounds"] and speed(r) and _valued(r)
            and r.get("out_after_round") is None
            and not (min_context and r.get("context") and r["context"] < min_context)]


def _choose(rows, ref=None):
    """The best by value(); within the margin of it, the one changing the fewest options from the reference `ref`.
    (winner, the others within the margin)."""
    best = max(rows, key=value)
    close = [r for r in rows if r is best or _no_slower(r, best)]
    return min(close, key=lambda r: (_changed_axes(r, ref), -value(r))), close


def _reference(rows):
    return next((r for r in rows if r["is_reference"]), None)


def ranking(rows, min_context=None, objective=None) -> list:
    """The eligible candidates in the order the pick would prefer them if all had the reference's quality."""
    left = comparable(_eligible(rows, min_context), objective)
    out, ref = [], _reference(left)
    while left:
        win, _ = _choose(left, ref)
        out.append(win)
        left = [r for r in left if r is not win]
    return out


def pick(rows, min_context=None, objective=None):
    """The best by the objective (the speed without one) among complete candidates still in the race whose quality
    may win (trusted); speeds are compared over the rounds those candidates both ran. Within the margin, the one changing
    the fewest options. Also the trade-offs: other candidates nobody beats on speed."""
    ok = [r for r in comparable(_eligible(rows, min_context), objective) if trusted(r)]
    if not ok:
        return None
    win, close = _choose(ok, _reference(rows))
    best = max(ok, key=value)
    why = (f"{value(win):.2f}x the reference on weighted speed, " if objective else "") + \
        f"{speed(win):.1f} tok/s, holds {(win['ram_held_mib'] or 0) / 1024:.1f} GiB RAM"
    if len(close) > 1:
        why += (f"; {len(close) - 1} other(s) within {_pct(_margin(win, best))} of the "
                + (f"best ({value(best):.2f}x)" if objective else f"fastest ({value(best):.1f})")
                + ", this one changes the fewest options")
    front = [r for r in ok if r is not win and not any(dominates(o, r) for o in ok if o is not r)
             and not equivalent(r, win)]
    alts = [f"{r['name']}: {versus(r, win)}" for r in front]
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
    return f"prompt tok/s @{round((n or d) / 1024)}k"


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
    """A study run's tables per group."""
    q = "SELECT id FROM explore_run WHERE study=?" + (" AND id=?" if run_id else "") + " ORDER BY id DESC LIMIT 1"
    row = con.execute(q, (name, run_id) if run_id else (name,)).fetchone()
    if not row:
        print(f"no study run of {name} yet")
        return None
    s = summary(con, row["id"])
    if as_json:
        print(json.dumps(s, indent=1, default=str))
        return s
    r = s["run"]
    print(f"study {name}" + (f" of {s['variant']}" if s.get("variant") else "")
          + f", study run {r['id']} ({r['status']}, started {time.strftime('%F %H:%M', time.localtime(r['started_at']))})")
    f = lambda x, nd=1: "-" if x is None else (f"{x:.{nd}f}" if isinstance(x, float) else str(x))
    rspec = json.loads(r["spec"] or "{}")
    objective = rspec.get("objective")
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
        hdr = ["candidate", "rounds", "load s", "generation tok/s", "per round", "long answer tok/s", "first answer tok/s",
               *[_depth_label(rows, d) for d in depths],
               *(["weighted speed"] if objective else []), "RAM held MiB",
               "own MiB", "files in RAM MiB", "VRAM MiB", "KL", "top-1 same", "greedy same", "quality", "race"]
        out = [hdr]
        for x in rows:
            k, sa = x["kl"], x["same_answers"]
            out.append([x["name"], str(x["rounds"]), f(x["load_s"], 0), f(x["decode_tps"]),
                        "/".join(map(str, x["decode_rounds"])) or "-", f(x["long_tps"]), f(x["first_tps"]),
                        *[f((x["prefill"].get(d) or {}).get("prompt_tps"), 0) for d in depths],
                        *([f(x["merit"], 3)] if objective else []),
                        f(x["ram_held_mib"]), f(x["rss_anon_mib"]), f(x["resident_end_mib"], 0), f(x["vram_mib"]),
                        "reference" if x["is_reference"] else (f"{k['kl']:.5f}" if k else "-"),
                        f"{k['top1_same']:.1%}" if k else "-",
                        "reference" if x["is_reference"] else (f"{sa[0]}/{sa[1]}" if sa else "-"),
                        _quality_cell(x),
                        "dropped" if x.get("out_code") == "dropped" else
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
        for x in rows:
            if x["is_reference"] or x["quality"] == NOT_MEASURED and not x["score"] and not x["recall_needed"]:
                continue
            c = x["score"]
            line = f"  {x['name']}: {x['quality']}: {x['quality_why']}"
            if c:
                line += (f" [{c['n']} positions; changed predictions where the reference was sure: {c['changed']} of"
                         f" {c['sure']}; KL {c['kl']:.4f}]")
            if x["recall_needed"]:
                line += f" [recall task {recall_text(x)}]"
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
                  f" {gs['kl_max']} is the same quality, above it the text loss decides"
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
            print(f"  text loss: mean -log p of the fixed text's next tokens against the reference's, ± its 95% margin;"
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
            sc = (f"text loss {c['difference']:+.3f} ± {c['margin']:.3f} on {c['n']} positions" if c and c["margin"] is not None
                  else f"text loss: {x['note']}")
            sp = f"{x['speed_ratio']:.2f}x the anchor's {'weighted speed' if objective else 'speed'}" if x["speed_ratio"] else "speed not compared"
            print(f"  {g} ({x['pick']}): {sc}; {sp}; {x['ram_held_mib'] / 1024:+.1f} GiB RAM held"
                  + ("" if x["same_weights"] else "; other weights too: this compares engine and weights together"))
    return s
