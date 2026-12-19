"""Planned exploration studies: decide which options can matter before starting anything, instead of a grid.

A planned study (explore/<name>.yaml with `consider:` instead of `axes:`) names the options worth asking about;
what each option does, what it trades and when it can matter at all is in explore/options/<engine>.yaml. Before the first
start the planner:

  1. surveys each group's base setup without loading it: evalkit/hw.py gives the card and the RAM and, where the
     engine has the tool (Engine.fit_tool), `llama-fit-params --fit-print on` estimates the GPU memory for weights,
     KV cache and compute with every layer on the GPU, and the engine's adapter reads the model's architecture from
     its files (Engine.architecture); what an engine cannot tell stays unknown.
     From that: how much of the model will run from RAM (spill), how big the experts, KV cache and side table are;
  2. keeps the options whose `when` holds for those facts, sizes their levels from the facts (a cache as big as the
     spill, a context that removes it), and records why for every option it keeps or skips;
  3. stage 1: the reference (the base setup) and each kept option on its own;
  4. stage 2, after stage 1's rounds: combinations of only the options that helped on their own (faster, or less RAM
     held, with the reference's quality); options that did nothing are never combined.

An option's `when` is an expression over the facts (FACTS, plus what `_vars` derives: min_context, ram_budget_mib,
...). A name that is not one is a specs.SpecError, never "the condition does not hold"; a fact that is None for a setup
(no -c in the base config) skips the option with that said. `evalkit lint` checks every study and the catalogue
(evalkit/specs.py).

History priors (`history_priors`): what each option did in earlier planned runs on this GPU and engine whose facts
match (`matches`). They order the options and are shown with the plan; they never skip one. Online priors
(`online_priors`): what upstream sources say about an option, the catalogue's `prior:` entries, which a person
collected and reviewed. They are shown apart, with whether the facts they were seen under hold here; they decide
nothing.

Racing (explore.eliminate) prunes within each stage as in grid studies. The facts and the plan are stored with the
run (explore_run.spec), so a resumed study keeps its plan; `evalkit explore NAME --dry-run` shows it.

explore/<name>.yaml (planned)
  description: ...
  groups: {iq4xs: {base: qwen4-35b-a3b-iq4xs-ngram-iq4nl-ram}}
  consider: [table_place, moe_cache, mmproj_cpu, kv_q8]   # options from explore/options/<engine>.yaml ("weights" and
                                                          # "capability" options only when listed)
  options:                      # per-study additions to the catalogue, e.g. the files of another table quant
    table_quant: {levels: {q8: {set: {--ple: ~/models/Qwen4-35B-A3B-engram-Q8_0.gguf}}}}
  min_context: 65536            # lets the `context` option shorten -c down to this
  ram_budget_gib: 40            # the pick must hold at most this much RAM
  rounds: 2
  probe: {...}                  # as in grid studies
"""
import itertools
import json
import math
import os
import re
import statistics
import subprocess
from functools import lru_cache
from pathlib import Path

import yaml

from . import engines, hw, server_args, specs


def is_planned(study: dict) -> bool:
    return "consider" in study


def catalogues(root: Path) -> dict:
    """{engine: its option catalogue} (explore/options/<engine>.yaml)."""
    return {f.stem: yaml.safe_load(f.read_text()) for f in sorted((root / "explore" / "options").glob("*.yaml"))}


def study_options(study: dict, cats: dict, cfgs: dict | None) -> dict:
    """One catalogue with every option some group of the study can use: those of the groups' engines (of every engine
    when the base configs are not known)."""
    bases = [(cfgs or {}).get(g.get("base")) for g in (study.get("groups") or {}).values()]
    names = [b["engine"] for b in bases] if bases and all(bases) else list(cats)
    out = {}
    for name in dict.fromkeys(names):
        for k, opt in ((cats.get(name) or {}).get("options") or {}).items():
            out.setdefault(k, opt)
    return {"options": out}


# What an option's `when`, `sizes`, `why`, `why_not` and `trades` can use: the facts `survey` measures per group, and
# what `_vars` derives from them and from the study's own settings.
FACTS = frozenset({
    "gpu_total_mib", "gpu_other_mib", "gpu_servers_ignored_mib", "gpu_usable_mib", "gpu_need_mib", "spill_mib",
    "spill_raw_mib", "experts_mib", "kv_mib", "kv_q8_saving_mib", "context", "kv_mib_per_token", "has_table",
    "table_mib", "mmproj_mib", "mmproj_on_gpu", "has_drafter", "ram_total_mib", "ram_available_mib", "estimate",
    "architecture"})
DERIVED = frozenset({"min_context", "ram_budget_mib", "spill_gib", "table_mib_gib", "kv_mib_per_4k"})
VARS = FACTS | DERIVED


def check_catalogue(cat: dict, engine: str = "llama-server") -> list[str]:
    where = f"explore/options/{engine}.yaml"
    if engine not in engines.ENGINES or not engines.get(engine).studies:
        return [f"{where}: {engine} is not an engine whose setups studies can change"]
    return specs.check_catalogue(cat, VARS, where)


def check_study(study: dict, cat: dict | None = None, cfgs: dict | None = None) -> list[str]:
    return specs.check_study(study, names=VARS, catalogue=cat, configs=cfgs, where=f"study {study.get('name')}")


def stage1_candidates(study: dict, cat: dict) -> int:
    """Most candidates one group can have in stage 1, before the survey says which options apply: the reference and
    every level (listed or sized) of every option the study considers."""
    opts = specs.merged_options(cat, study)
    return 1 + sum(specs.levels_of(opts[k]) for k in specs.considered(study, opts) if k in opts)


# ---------- survey ----------

def _is_flag(tok: str) -> bool:
    return tok.startswith("-") and not re.fullmatch(r"-?\d+(\.\d+)?", tok)


@lru_cache(maxsize=4)
def _accepted_flags(tool: str) -> frozenset:
    h = subprocess.run([tool, "-h"], capture_output=True, text=True, timeout=60).stdout
    return frozenset(re.findall(r"(?<![\w-])(--?[a-zA-Z][\w-]*)", h))


# placement flags the estimate must not take over: it measures "everything on the GPU"
_PLACEMENT = {"-ngl", "--n-gpu-layers", "--gpu-layers", "-ot", "--override-tensor", "--n-cpu-moe", "-ncmoe",
              "--cpu-moe", "-cmoe", "-fit", "--fit", "-fitp", "--fit-print", "--moe-cache-mib"}


def fit_estimate(binary: str, model: str, args: list, extra=()) -> dict | None:
    """{gpu_model, gpu_ctx, gpu_compute, host_model, host_ctx, host_compute} in MiB, every layer on the GPU, from the
    fork's llama-fit-params next to the server binary (None when it is not built: ninja -C build llama-fit-params).
    `extra` arguments are passed as they are (after the placement flags of `args` are dropped)."""
    tool = str(Path(os.path.expanduser(binary)).parent / "llama-fit-params")
    if not Path(tool).exists():
        return None
    ok, keep, a = _accepted_flags(tool), [], [os.path.expanduser(str(x)) for x in args]
    i = 0
    while i < len(a):
        tok, val = a[i], (a[i + 1] if i + 1 < len(a) and not _is_flag(a[i + 1]) else None)
        if _is_flag(tok) and tok in ok and tok not in _PLACEMENT:
            keep += [tok] + ([val] if val is not None else [])
        i += 1 + (val is not None and _is_flag(tok))
    cmd = [tool, "-m", os.path.expanduser(model), *keep, *extra, "-ngl", "999", "-fitp", "on"]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=300).stdout
    res = {}
    for line in out.splitlines():
        p = line.split()
        if len(p) == 4 and all(x.isdigit() for x in p[1:]):
            dev = "host" if p[0] == "Host" else "gpu"
            res[f"{dev}_model"], res[f"{dev}_ctx"], res[f"{dev}_compute"] = (res.get(f"{dev}_model", 0) + int(p[1]),
                                                                             res.get(f"{dev}_ctx", 0) + int(p[2]),
                                                                             res.get(f"{dev}_compute", 0) + int(p[3]))
    return res if "gpu_model" in res else None


def _gpu(datadir: Path):
    """MiB of VRAM: the GPU's total, what other programs hold, and what model servers hold (stopped before the
    candidates start)."""
    from . import runner
    total = hw.gpu_memory_total(timeout=30)
    used, _ = runner.gpu_processes()
    foreign, others = runner.foreign_vram(datadir)
    return total, sum(m for _, m in others), used - foreign


def _model_args(cfg: dict) -> list[str]:
    """The arguments a config's llama-server gets, without the model and where it listens."""
    args = engines.of(cfg).argv(cfg, "", 0)[1:]
    for flag in ("-m", "--host", "--port"):
        args = server_args.drop(args, flag)
    return args


def survey(study: dict, cfgs: dict, root: Path) -> dict:
    """Facts per group about its base setup (listed in explore/options/llama-server.yaml), measured without loading the
    model. What cannot be measured for its engine is None: an option that depends on it is skipped, with that reason."""
    from . import explore
    cats = catalogues(root)
    total, other, servers = _gpu(root / "data")
    mem = hw.meminfo_mib()
    facts = {}
    for group in study["groups"]:
        cfg = explore.group_base(study, cfgs, group)
        eng = engines.of(cfg)
        f = {**dict.fromkeys(FACTS), "gpu_total_mib": total, "gpu_other_mib": other, "gpu_servers_ignored_mib": servers,
             "context": eng.settings(cfg).get("context"), "has_drafter": bool(eng.settings(cfg).get("drafter")),
             "ram_total_mib": mem.get("MemTotal"), "ram_available_mib": mem.get("MemAvailable"),
             "architecture": eng.architecture(cfg)}
        if eng.fit_tool:
            f.update(_fit_facts(cfg, (cats.get(eng.name) or {}).get("survey") or {}, total, other))
        if set(f) != FACTS:
            raise RuntimeError(f"survey facts differ from explore_plan.FACTS: {sorted(set(f) ^ FACTS)}")
        facts[group] = f
    return facts


def _fit_facts(cfg: dict, sv: dict, total: int, other: int) -> dict:
    """Where the model would go, from llama-fit-params. sv: the catalogue's `survey` calibration."""
    from . import explore
    estimate = lambda c, extra=(): fit_estimate(c["build"], c["model"]["file"], _model_args(c), extra)
    args, settings = _model_args(cfg), engines.of(cfg).settings(cfg)
    est = estimate(cfg)
    if est is None:
        raise RuntimeError("llama-fit-params is missing next to the server binary: ninja -C build llama-fit-params")
    cpu_moe = estimate(cfg, ["--n-cpu-moe", "999"]) or est
    kv8 = estimate(explore.apply_change(cfg, {"settings": {"kv": "q8_0"}})) or est
    mmproj = cfg["model"]["vision"] if "vision" in settings else None
    mmproj_mib = Path(os.path.expanduser(mmproj)).stat().st_size // 2**20 if mmproj else 0
    mmproj_on_gpu = settings.get("vision") == "gpu"
    margin = int(server_args.get(args, "--fit-target") or sv.get("fit_margin_mib", 1024))
    usable = total - margin - other - int(sv.get("gpu_overhead_mib", 0))
    need = est["gpu_model"] + est["gpu_ctx"] + est["gpu_compute"] + \
        ((mmproj_mib + int(sv.get("mmproj_compute_mib", 0))) if mmproj_on_gpu else 0)
    spill = need - usable if need - usable >= int(sv.get("spill_noise_mib", 0)) else 0
    context = settings.get("context")
    has_table = server_args.has(args, "--lazy-mode")
    return {"gpu_usable_mib": usable, "gpu_need_mib": need, "spill_mib": spill, "spill_raw_mib": need - usable,
            "experts_mib": max(0, est["gpu_model"] - cpu_moe["gpu_model"]),
            "kv_mib": est["gpu_ctx"], "kv_q8_saving_mib": max(0, est["gpu_ctx"] - kv8["gpu_ctx"]),
            "kv_mib_per_token": (est["gpu_ctx"] / context) if context else None,
            "has_table": has_table, "table_mib": est["host_model"] if has_table else 0,
            "mmproj_mib": mmproj_mib, "mmproj_on_gpu": mmproj_on_gpu, "estimate": est}


# ---------- plan ----------

class UnknownFact(Exception):
    """A condition needed a fact that is not known for this setup (e.g. `context` when the config sets no -c)."""

    def __init__(self, name):
        super().__init__(name)
        self.name = name


class _Unknown:
    """The value of a fact that could not be measured: any use of it in a condition raises UnknownFact (so
    `spill_mib > 0 and context > 4096` is still False when nothing spills, whatever `context` is)."""

    def __init__(self, name):
        self.name = name

    def _raise(self, *_):
        raise UnknownFact(self.name)

    __bool__ = __eq__ = __ne__ = __lt__ = __le__ = __gt__ = __ge__ = _raise
    __add__ = __radd__ = __sub__ = __rsub__ = __mul__ = __rmul__ = __truediv__ = __rtruediv__ = __neg__ = _raise
    __hash__ = None

    def __str__(self):
        return "unknown"


def _gib(mib):
    return None if mib is None else round(mib / 1024, 1)


def _vars(study, facts):
    v = {**dict.fromkeys(FACTS), **facts}   # facts a run stored before a fact was added are unknown
    v.update(min_context=study.get("min_context") or facts.get("context") or 0,
             ram_budget_mib=(study["ram_budget_gib"] * 1024) if study.get("ram_budget_gib") else None,
             spill_gib=_gib(facts["spill_mib"]), table_mib_gib=_gib(facts["table_mib"]),
             kv_mib_per_4k=None if facts.get("kv_mib_per_token") is None else round(facts["kv_mib_per_token"] * 4096))
    return {k: (_Unknown(k) if x is None else x) for k, x in v.items()}


def _eval(expr, v):
    """An option expression over the vars `v`. An unknown name is a SpecError: studies are checked by `evalkit lint`
    before they run."""
    code = specs.expression(expr, set(v))
    return eval(code, {"__builtins__": {}, "ceil": math.ceil, "floor": math.floor, "min": min, "max": max}, v)


def _fmt(text, v):
    return str(text).format(**v)


def _fill(obj, v):
    if isinstance(obj, dict):
        return {k: _fill(x, v) for k, x in obj.items()}
    if isinstance(obj, list):
        return [_fill(x, v) for x in obj]
    if obj == "{value}":   # the size itself stays a number: a setting like `context` takes nothing else
        return v["value"]
    return _fmt(obj, v) if isinstance(obj, str) else obj


def option_levels(name, opt, v) -> dict:
    """{level name: change} of one option, sized from the facts when it has `sizes`."""
    levels = dict(opt.get("levels") or {})
    for expr in opt.get("sizes") or []:
        x = _eval(expr, v)
        step = opt.get("round_to", 1)
        val = int((math.floor if opt.get("round_down") else math.ceil)(x / step) * step)
        if val <= 0:
            continue
        lv = {"value": val, "gib": val // 1024, "k": val // 1024}
        levels.setdefault(_fmt(opt.get("name", "{value}"), lv), _fill(opt["change"], lv))
    return levels


def plan(study: dict, cfgs: dict, facts: dict, root: Path, priors: dict | None = None) -> dict:
    """Stage-1 candidates and, per group, a note for every option considered: kept (with why) or skipped. With
    `priors` (`history_priors`) the options run in the order of what they did before, the best first and those
    without history in between; every option whose `when` holds is still tried."""
    from . import explore
    cats = catalogues(root)
    cands, notes, used = [], {}, {}
    for group in study["groups"]:
        base = explore.group_base(study, cfgs, group)
        opts = specs.merged_options(cats.get(base["engine"]), study)
        consider = specs.considered(study, opts)
        mine = (priors or {}).get(group) or {}
        consider.sort(key=lambda k: -expected_effect(mine.get(k) or []))
        used[group] = {k: opts[k] for k in consider if k in opts}
        v = _vars(study, facts[group])
        gnotes = notes.setdefault(group, [])
        cands.append(_cand(study, group, base, {}, [], 1, "the base setup"))
        for name in consider:
            opt = opts.get(name)
            if opt is None:
                if not any(name in (c.get("options") or {}) for c in cats.values()):
                    raise KeyError(f"option {name} is in no explore/options/<engine>.yaml nor in the study's `options`")
                gnotes.append({"option": name, "kept": False, "why": f"engine {base['engine']} has no such option"})
                continue
            try:
                applies, unknown = bool(_eval(opt.get("when", "True"), v)), None
            except UnknownFact as e:
                applies, unknown = False, e.name
            if not applies:
                gnotes.append({"option": name, "kept": False,
                               "why": f"{unknown} is not known for this setup" if unknown else
                               _fmt(opt.get("why_not", "its condition does not hold"), v)})
                continue
            levels = option_levels(name, opt, v)
            if not levels:
                gnotes.append({"option": name, "kept": False, "why": "the study gives it no levels"})
                continue
            kept = []
            for lv, ch in levels.items():
                if explore.apply_change(base, ch) == base:
                    continue   # the base setup already has this level: it is the reference
                kept.append(lv)
                cands.append(_cand(study, group, base, {name: lv}, [ch], 1,
                                   f"{name}={lv}: {_fmt(opt.get('why', ''), v)}"))
            gnotes.append({"option": name, "kept": bool(kept), "levels": kept, "kind": opt.get("kind"),
                           "why": _fmt(opt.get("why", ""), v) if kept else "the base setup already uses its only level",
                           "trades": _fmt(opt.get("trades", ""), v)})
    return {"candidates": cands, "notes": notes, "options": used}


def _cand(study, group, base, axes, changes, stage, why):
    from .explore import apply_change
    cfg = base
    for ch in [None, *changes]:
        cfg = apply_change(cfg, ch)
    name = "+".join(f"{k}={x}" for k, x in axes.items()) or "reference"
    cfg["name"] = f"explore-{study['name']}-{group}-{name}"
    return {"group": group, "name": name, "axes": axes, "cfg": cfg, "is_reference": int(not axes), "stage": stage,
            "rationale": why}


def combine(study: dict, cfgs: dict, facts: dict, root: Path, stage1: list, summ: dict, max_combos=8) -> tuple[list, dict]:
    """Stage 2: per group, every combination of two or more options that helped on their own: faster than the
    reference, or holding clearly less RAM, whose quality is not known to differ (a candidate whose quality is still
    pending is combined: the scoring after the last stage judges it) and without being beaten by another level
    of the same option. Returns (candidates, notes per group)."""
    from . import explore as ex
    p = plan(study, cfgs, facts, root)
    out, notes = [], {}
    for group in study["groups"]:
        names = {c["name"] for c in stage1 if c["group"] == group and len(c["axes"]) == 1}
        rows = (summ["groups"].get(group) or {}).get("rows", [])
        helped = helped_options([r for r in rows if r["name"] in names or r["is_reference"]], ex.ram_counts(study),
                               study.get("objective"))
        opts = sorted(helped)
        base = ex.group_base(study, cfgs, group)
        levels = {o: option_levels(o, p["options"][group][o], _vars(study, facts[group])) for o in opts}
        combos = []
        for k in range(len(opts), 1, -1):
            for sub in itertools.combinations(opts, k):
                for pick in itertools.product(*(helped[o] for o in sub)):
                    combos.append({o: lv for o, (lv, _) in zip(sub, pick)})
        notes[group] = {"helped": {o: [lv for lv, _ in helped[o]] for o in opts}, "combinations": len(combos),
                        "capped": max(0, len(combos) - max_combos)}
        for axes in combos[:max_combos]:
            out.append(_cand(study, group, base, axes, [levels[o][lv] for o, lv in axes.items()], 2,
                             "combines options that each helped: " + ", ".join(f"{o}={lv}" for o, lv in axes.items())))
    return out, notes


def helped_options(rows: list, ram=True, objective=None) -> dict:
    """{option: [(level, row)]}: the options that helped on their own, among a group's summary rows (explore.summary)
    of stage 1: faster than the reference (or with `ram`, holding clearly less RAM) as explore.improves says, whose
    quality is not known to differ (a candidate whose quality is still pending counts: the scoring after the last
    stage judges it), and without another level of the same option beating it. What stage 2 combines (`combine`),
    and one of the decisions a second round can change (explore.decisions)."""
    from . import explore as ex
    rows = ex.comparable(rows, objective)
    ref = next((r for r in rows if r["is_reference"]), None)
    helped = {}
    if not (ref and ref["rounds"] and ex.speed(ref)):
        return helped
    for r in rows:
        if r is ref or r["stage"] != 1 or len(r["axes"]) != 1:
            continue
        if not r["rounds"] or not ex.speed(r) or r["quality"] == ex.DIFFERS:
            continue
        if (r["out_reason"] or "").startswith(("same as", "failed", "dropped")):
            continue
        if ex.improves(r, ref, ram):
            (opt, lv), = r["axes"].items()
            helped.setdefault(opt, []).append((lv, r))
    # within one option, keep the levels no other level of it beats
    return {opt: [(lv, r) for lv, r in lvs if not any(o is not r and ex.dominates(o, r, ram) for _, o in lvs)]
            for opt, lvs in helped.items()}


# ---------- history: what earlier studies measured on this machine ----------

NOISE_MIN = 10   # earlier candidates with two complete rounds an engine needs, per speed, before its noise counts


def gpu_names(environment_spec: dict) -> list:
    """The GPUs of an `environment` row's spec (configs.environment), by name: what "the same GPU" compares."""
    return [g.get("name") for g in (environment_spec or {}).get("gpus") or []]


def round_speeds(con, cand_ids) -> dict:
    """{candidate id: {round: {speed: tok/s}}}, per complete round (one with its `end` snapshot), for the speeds an
    objective reads: `decode` (the median of the round's decode probes), `long` and `prefill:<depth>` (prompt
    processing), `turn:prefill` and `turn:decode` (the turn probe's new input and its answer). What a round-to-round
    change is measured on, in history (`engine_noise`) and for the reference within a study
    (explore.reference_moved)."""
    cand_ids = list(cand_ids)
    out = {cid: {} for cid in cand_ids}
    if not cand_ids:
        return out
    marks = ",".join("?" * len(cand_ids))
    done = {(r[0], r[1]) for r in con.execute(
        f"SELECT candidate_id, round FROM explore_measure WHERE candidate_id IN ({marks}) AND probe='end'"
        " AND status='ok'", cand_ids)}
    decode = {}
    for cid, rnd, probe, gen, prompt in con.execute(
            f"SELECT candidate_id, round, probe, gen_tps, prompt_tps FROM explore_measure WHERE candidate_id IN"
            f" ({marks}) AND status='ok' AND (probe LIKE 'decode:%' OR probe IN ('long', 'turn')"
            " OR probe LIKE 'prefill:%')", cand_ids):
        if (cid, rnd) not in done:
            continue
        if probe == "turn":
            for key, v in (("turn:prefill", prompt), ("turn:decode", gen)):
                if v:
                    out[cid].setdefault(rnd, {})[key] = v
            continue
        if probe.startswith("decode:"):
            if gen:
                decode.setdefault((cid, rnd), []).append(gen)
            continue
        v = gen if probe == "long" else prompt
        if v:
            out[cid].setdefault(rnd, {})[probe] = v
    for (cid, rnd), xs in decode.items():
        out[cid].setdefault(rnd, {})["decode"] = statistics.median(xs)
    return out


def engine_noise(con, gpus: list) -> dict:
    """{engine: {speed: {"max": the largest relative change between rounds 1 and 2 of one candidate, "candidates": how
    many candidates it was seen over}}}: over every study run stored so far on the same GPUs (`gpu_names`), the
    candidates with two complete rounds. Speeds as in `round_speeds`. Stored in the run's spec (`noise`), so a resumed
    run keeps its decisions after later studies add history."""
    runs = [r[0] for r in con.execute("SELECT r.id, e.spec FROM explore_run r JOIN environment e"
                                      " ON e.id = r.environment_id").fetchall()
            if gpus and gpu_names(json.loads(r[1])) == list(gpus)] if gpus else []
    if not runs:
        return {}
    cands = con.execute(f"SELECT id, json_extract(spec, '$.engine') FROM explore_candidate WHERE explore_run_id IN"
                        f" ({','.join('?' * len(runs))}) AND spec IS NOT NULL", runs).fetchall()
    engine = dict(cands)
    out = {}
    for cid, per in round_speeds(con, engine).items():
        if 1 not in per or 2 not in per or not engine[cid]:
            continue
        for key in per[1].keys() & per[2].keys():
            x = out.setdefault(engine[cid], {}).setdefault(key, {"max": 0.0, "candidates": 0})
            x["max"] = max(x["max"], abs(per[2][key] / per[1][key] - 1))
            x["candidates"] += 1
    return {e: {k: {"max": round(x["max"], 5), "candidates": x["candidates"]} for k, x in sorted(ks.items())}
            for e, ks in sorted(out.items())}


def objective_speeds(objective) -> list:
    """The speeds (`round_speeds`) an objective reads: `decode` and `long` for its decode part (explore.speed is their
    median), `prefill:<depth>` for each depth; `turn:prefill` and `turn:decode` for a turn objective. Without an
    objective, the decode speed alone."""
    objective = objective or {"decode": 1.0}
    if objective.get("turn"):
        return ["turn:prefill", "turn:decode"]
    return ((["decode", "long"] if objective.get("decode") else [])
            + [f"prefill:{int(d)}" for d in sorted(int(d) for d in objective.get("prefill") or {})])


def value_noise(noise: dict | None, engine: str, objective) -> float | None:
    """How far one more round can move a candidate's value (explore.value) for this engine, or None when the history
    in `noise` (a run's spec, from `engine_noise`) is not enough: fewer than NOISE_MIN candidates for one of the speeds
    the objective reads. The largest of those speeds' noise: the value is a weighted geometric mean of them, against
    the reference's (a turn's time is a sum of its parts' times, so it moves by at most the largest). With two rounds a median moves by half of a round's change, the candidate's and the
    reference's together by at most the change itself."""
    per = ((noise or {}).get("engines") or {}).get(engine) or {}
    need = (noise or {}).get("min_candidates", NOISE_MIN)
    xs = [per.get(k) for k in objective_speeds(objective)]
    if not xs or any(x is None or x["candidates"] < need for x in xs):
        return None
    return max(x["max"] for x in xs)


# ---------- the turn mix: what an agent turn reads and writes ----------

def turn_mix(con) -> dict:
    """The turn mix of the agent tasks' answers: new (uncached) input and output tokens per turn, over every valid
    answer (answer_state.valid) of a task run through a harness that took more than one turn: an agent session, the
    model calling tools and reading what they return. The harness counts per session what the server reports: new
    input (`prompt_tokens`, timings.prompt_n: a prompt cache miss counts in full) and output (`tokens`, thinking
    included). Per turn: the totals over the turns, so a long session weighs by its turns. With `sessions`, `turns`
    and `configs` (how many config versions answered). ValueError when there is none: the study names a mix of its own
    (`objective: {turn: {new_tokens, out_tokens}}`)."""
    rec = "json_extract(s.extra, '$.harness_record.{}')".format
    row = con.execute(
        f"SELECT COUNT(*), SUM({rec('turns')}), SUM({rec('prompt_tokens')}), SUM({rec('tokens')}),"
        " COUNT(DISTINCT s.config_version_id) FROM sample s JOIN answer_state a ON a.sample_id = s.id AND a.valid"
        " JOIN task_version tv ON tv.id = s.task_version_id"
        f" WHERE json_extract(tv.spec, '$.harness') IS NOT NULL AND {rec('turns')} > 1").fetchone()
    sessions, turns, new, out, cfgs = row
    if not sessions or not new or not out:
        raise ValueError("no agent sessions to take the turn mix from (answers of harness tasks with more than one"
                         " turn): name one in the study, `objective: {turn: {new_tokens: N, out_tokens: M}}`")
    return {"new_tokens": round(new / turns), "out_tokens": round(out / turns), "sessions": sessions, "turns": turns,
            "configs": cfgs}


def run_objective(con, study: dict):
    """The study's objective as a run uses it: `turn: agent` becomes the agent tasks' mix now (`turn_mix`), and a mix
    the study names gets `from: study`. Stored in the run's spec (`objective`), so a resumed run keeps its mix after
    later answers change it."""
    objective = study.get("objective")
    turn = (objective or {}).get("turn")
    if not turn:
        return objective
    mix = turn_mix(con) if turn == "agent" else {**turn, "from": "study"}
    return {**objective, "turn": mix}


def turn_text(mix: dict) -> str:
    """A run's turn mix in words."""
    whence = ("the study's own mix" if mix.get("from") == "study" else
              f"from {mix['sessions']} agent sessions ({mix['turns']} turns, {mix['configs']} config versions)")
    return (f"seconds per agent turn: {mix['new_tokens']:g} new input and {mix['out_tokens']:g} output tokens per"
            f" turn, {whence}")


# ---------- history priors: what an option did in earlier planned studies here ----------

MOMENT_FACTS = frozenset({"ram_available_mib", "gpu_other_mib", "gpu_servers_ignored_mib", "estimate"})   # the
# moment's, not the model's or the machine's: never part of a match
PRIORS_SHOWN = 3   # evidence lines per option in the plan's words
SIZE_BAND = 2.0   # a size fact an option reads matches within this factor (PLAN-explore-shorter.md, decision 8.3)


def _plain(x):
    return None if isinstance(x, _Unknown) else x


def _answer(expr, v):
    """What a `when` says for the vars `v`: True, False, or None when it needs a fact that is not known."""
    try:
        return bool(_eval(expr, v))
    except UnknownFact:
        return None


def _read(opt) -> set:
    """The vars an option's `when` and `sizes` read."""
    return {n for expr in [opt.get("when", "True"), *(opt.get("sizes") or [])]
            for n in specs.expression(expr, VARS).co_names} - specs.FUNCTIONS


def _spills(facts):
    return None if facts.get("spill_mib") is None else facts["spill_mib"] > 0


def _within_band(a, b) -> bool:
    if a is None or b is None:
        return False   # not known on one side: nothing shows they match
    if a <= 0 or b <= 0:
        return a == b
    return max(a, b) / min(a, b) <= SIZE_BAND


def matches(opt: dict, study: dict, then: dict, now: dict) -> bool:
    """Does what an option did on an earlier group's facts (`then`) say something about it on today's (`now`)? The
    model spills on both or on neither (whatever the option reads: a drafter's loss where nothing spills says nothing
    where something does), its `when` gives the same answer, and each size fact its `when` and `sizes` read is within
    SIZE_BAND. Facts of the moment (MOMENT_FACTS) take no part. What is not known on either side does not match: an
    engine without a memory estimate (Strata, QEngine) cannot tell whether a model spills, so it has no history priors.
    The same engine and GPU are the caller's part."""
    if _spills(then) is None or _spills(then) != _spills(now):
        return False
    vt, vn = _vars(study, then), _vars(study, now)
    if _answer(opt.get("when", "True"), vt) != _answer(opt.get("when", "True"), vn):
        return False
    for name in _read(opt) - MOMENT_FACTS:
        a, b = _plain(vt.get(name)), _plain(vn.get(name))
        if isinstance(a, bool) or isinstance(b, bool) or not isinstance(a or 0, (int, float)) \
                or not isinstance(b or 0, (int, float)):
            continue   # not a size: the `when` answer covers it
        if not _within_band(a, b):
            return False
    return True


def history_priors(con, study: dict, cfgs: dict, facts: dict, root: Path, gpus: list, exclude=None) -> dict:
    """{group: {option: [evidence]}}: per option this study considers, every stage-1 candidate of an earlier planned
    run (one with `facts`, other than `exclude`) that changed only that option, on the same GPUs, the same engine,
    and facts that `matches`. Evidence: the run, its study and start, the level, the engine build, the architecture
    then, the effect on this study's objective against that run's reference (explore.merit; None when that run did
    not measure a speed it reads), the quality (explore.judge) and the score difference with its margin. The same
    architecture first, then the newest. Stored in the run's spec (`priors`), so a resumed run keeps its plan.
    A prior orders the plan and explains it (`plan`, `describe`, the report); it never skips an option or stands in
    for a measurement."""
    from . import explore
    out = {g: {} for g in study["groups"]}
    if not gpus:
        return out
    cats = catalogues(root)
    today = {}
    for g in study["groups"]:
        base = explore.group_base(study, cfgs, g)
        opts = specs.merged_options(cats.get(base["engine"]), study)
        today[g] = (base["engine"], {k: opts[k] for k in specs.considered(study, opts) if k in opts})
    objective = study.get("objective") or {"decode": 1.0}
    runs = con.execute("SELECT r.id, r.study, r.started_at, r.spec, e.spec AS env FROM explore_run r JOIN environment e"
                       " ON e.id = r.environment_id WHERE json_extract(r.spec, '$.facts') IS NOT NULL"
                       " ORDER BY r.id").fetchall()
    for run in runs:
        if run["id"] == exclude or gpu_names(json.loads(run["env"])) != list(gpus):
            continue
        then = json.loads(run["spec"])["facts"]
        made = {r[0]: (r[1], json.loads(r[2]) if r[2] else {}) for r in con.execute(
            "SELECT id, json_extract(spec, '$.engine'), json_extract(spec, '$.build') FROM explore_candidate"
            " WHERE explore_run_id=?", (run["id"],))}
        for g_then, gs in explore.summary(con, run["id"])["groups"].items():
            ref = next((r for r in gs["rows"] if r["is_reference"]), None)
            if not ref or not then.get(g_then):
                continue
            for r in gs["rows"]:
                if r is ref or r["stage"] != 1 or len(r["axes"]) != 1 or not r["rounds"]:
                    continue
                (opt, level), = r["axes"].items()
                engine, build = made[r["candidate_id"]]
                for g, (eng, opts) in today.items():
                    if eng != engine or opt not in opts or not matches(opts[opt], study, then[g_then], facts[g]):
                        continue
                    arch, c = then[g_then].get("architecture"), r["score"]
                    effect = explore.merit(r, ref, objective)
                    out[g].setdefault(opt, []).append({
                        "run": run["id"], "study": run["study"], "started_at": run["started_at"], "group": g_then,
                        "level": level, "build": (build.get("commit") or "")[:12] or None, "architecture": arch,
                        "same_architecture": bool(arch) and arch == facts[g].get("architecture"),
                        "effect": None if effect is None else round(effect, 4), "quality": r["quality"],
                        "score": {"difference": c["difference"], "margin": c["margin"]} if c else None})
    for opts in out.values():
        for evidence in opts.values():
            evidence.sort(key=lambda e: (not e["same_architecture"], -e["started_at"], -e["run"]))
    return out


def expected_effect(evidence: list) -> float:
    """What the evidence of one option says it will do, for ordering a plan: the best effect among the earlier
    candidates whose quality did not differ; 1.0 (no change) without one."""
    from . import explore
    xs = [e["effect"] for e in evidence if e["effect"] is not None and e["quality"] != explore.DIFFERS]
    return max(xs, default=1.0)


def prior_text(e: dict) -> str:
    """One piece of evidence in words."""
    import time
    when = time.strftime("%F", time.localtime(e["started_at"]))
    effect = "not measured on this objective" if e["effect"] is None else f"{e['effect'] - 1:+.1%}"
    score = f", score {e['score']['difference']:+.3f} ± {e['score']['margin']:.3f}" if e.get("score") else ""
    arch = "" if e["same_architecture"] else f", {e['architecture'] or 'architecture not recorded'}"
    build = f", build {e['build'][:9]}" if e.get("build") else ""
    return (f"run {e['run']} ({e['study']} {e['group']}, {when}{build}{arch}): {e['level']} {effect},"
            f" {e['quality']}{score}")


# ---------- online priors: what upstream sources say about an option ----------

CONFIDENCE = ("high", "medium", "low")


def online_priors(opts: dict, study: dict, facts: dict) -> dict:
    """{option: [entry]} for one group: the `prior:` entries of the options it can use (`opts`, the catalogue with the
    study's additions), each with `holds`: what its `when` (the facts the source's claim depends on) says on this
    group's facts: True, False, or None when it needs a fact not known here; True without a `when`. Those that hold
    first, then by confidence. A claim measured elsewhere, on other hardware and builds: it explains a plan and
    never orders, skips or decides anything."""
    out = {}
    for name, opt in opts.items():
        if not opt.get("prior"):
            continue
        v = _vars(study, facts)
        entries = [{**e, "date": str(e["date"]), "holds": _answer(e.get("when", "True"), v)} for e in opt["prior"]]
        out[name] = sorted(entries, key=lambda e: (e["holds"] is not True, CONFIDENCE.index(e["confidence"])))
    return out


def online_text(e: dict) -> str:
    """One online prior in words."""
    seen = ", ".join(x for x in (e.get("hardware"), e.get("version")) if x)
    where = "" if "when" not in e else f"; seen where {e['when']}: " + {
        True: "holds here", False: "does not hold here", None: "not known here"}[e["holds"]]
    return f"{e['confidence']} confidence: {e['claim']} ({seen + '; ' if seen else ''}{e['source']}, {e['date']}){where}"


def describe(facts: dict, notes: dict, priors: dict | None = None, online: dict | None = None) -> list[str]:
    """The plan in words, per group: the facts that decided it, every option kept or skipped, with `priors`
    (`history_priors`) what each option did in matching earlier studies, and with `online` ({group:
    `online_priors`}) what upstream sources say about it."""
    lines = []
    for group, f in facts.items():
        head = f"{group} ({f['architecture']})" if f.get("architecture") else group
        if f["gpu_need_mib"] is None:
            lines.append(f"{head}: GPU memory not estimated (its engine has no tool for it)"
                         + (f"; {f['context']} tokens of context" if f.get("context") else ""))
        else:
            lines.append(f"{head}: GPU needs ~{f['gpu_need_mib'] / 1024:.1f} GiB with everything on it, "
                         f"{f['gpu_usable_mib'] / 1024:.1f} GiB usable -> "
                         + (f"~{f['spill_mib'] / 1024:.1f} GiB runs from RAM" if f["spill_mib"] else
                            "everything fits" + (f" (within {f['spill_raw_mib']} MiB: estimate noise)" if f.get("spill_raw_mib", 0) > 0 else ""))
                         + (f"; experts {f['experts_mib'] / 1024:.1f} GiB" if f["experts_mib"] else "")
                         + (f"; KV {f['kv_mib'] / 1024:.1f} GiB at {f['context']} tokens" if f.get("context") else "")
                         + (f"; side table {f['table_mib'] / 1024:.1f} GiB in RAM" if f["has_table"] else ""))
        for n in notes.get(group, []):
            if n["kept"]:
                lines.append(f"  + {n['option']} ({', '.join(n['levels'])}; {n.get('kind')}): {n['why']}")
            else:
                lines.append(f"  - {n['option']}: skipped, {n['why']}")
            evidence = ((priors or {}).get(group) or {}).get(n["option"]) or []
            lines += [f"      earlier: {prior_text(e)}" for e in evidence[:PRIORS_SHOWN]]
            if len(evidence) > PRIORS_SHOWN:
                lines.append(f"      earlier: {len(evidence) - PRIORS_SHOWN} more (--report --json)")
            lines += [f"      upstream, {online_text(e)}" for e in ((online or {}).get(group) or {}).get(n["option"]) or []]
    return lines
