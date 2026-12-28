"""Race helpers for studies: which options helped, and how much an engine's speeds vary from round to round.

These used to live in explore_plan, which imported explore, which imported explore_plan. They sit here so the
planner only plans.
"""
import json
import math
import statistics

def helped_options(rows: list, objective=None) -> dict:
    """{option: [(level, row)]}: the options that helped on their own, among a group's summary rows (explore.summary)
    of stage 1: faster than the reference as explore.improves says, whose quality is not known to differ (a candidate
    whose quality is still pending counts: the scoring after the last stage judges it), and without another level of
    the same option beating it. What stage 2 combines (`combine`)."""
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
        if r.get("out_code") in ("same_as", "failed", "dropped"):
            continue
        if ex.improves(r, ref):
            (opt, lv), = r["axes"].items()
            helped.setdefault(opt, []).append((lv, r))
    # within one option, keep the levels no other level of it beats
    return {opt: [(lv, r) for lv, r in lvs if not any(o is not r and ex.dominates(o, r) for _, o in lvs)]
            for opt, lvs in helped.items()}


# ---------- history: what earlier studies measured on this machine ----------

NOISE_MIN = 10   # earlier candidates with two complete rounds an engine needs before its spread counts
GAIN = 0.01      # the gain that matters: rounds are added until one this large is shown or ruled out
Z = 2.4          # standard errors two speeds must differ by. Checked after every round, 2.4 lets an option without any
                 # gain win about 1 time in 50 and finds a gain of GAIN 98 times in 100 (llama.cpp's spread)
MAX_ROUNDS = 6   # pass-1 rounds a candidate gets at most
HISTORY_WEIGHT = 10   # the history counts as this many rounds at most, so a study that is noisier itself shows it


def gpu_names(environment_spec: dict) -> list:
    """The GPUs of an `environment` row's spec (configs.environment), by name: what "the same GPU" compares."""
    return [g.get("name") for g in (environment_spec or {}).get("gpus") or []]


def round_speeds(con, cand_ids) -> dict:
    """{candidate id: {round: {speed: tok/s}}}, per complete round (one with its `end` snapshot), for the speeds an
    objective reads: `decode` (the median of the round's decode probes), `long` and `prefill:<depth>` (prompt
    processing). What the spread is measured on (`engine_spread`)."""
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
            f" ({marks}) AND status='ok' AND (probe LIKE 'decode:%' OR probe = 'long'"
            " OR probe LIKE 'prefill:%')", cand_ids):
        if (cid, rnd) not in done:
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


def round_value(speeds: dict, objective) -> float | None:
    """The log of one round's value on the objective: the weighted mean of the logs of its speeds (keys as in
    `round_speeds`), the decode part being the median of the decode and long speeds, as in explore.merit. The
    difference of two is the log of their ratio. None when a speed is missing."""
    objective = objective or {"decode": 1.0}
    parts = []
    if objective.get("decode"):
        xs = [speeds[k] for k in ("decode", "long") if speeds.get(k)]
        parts.append((objective["decode"], statistics.median(xs) if xs else None))
    parts += [(w, speeds.get(f"prefill:{int(d)}")) for d, w in (objective.get("prefill") or {}).items()]
    if any(not v for _, v in parts):
        return None
    return sum(w * math.log(v) for w, v in parts) / sum(w for w, _ in parts)


def paces(speed_rounds: dict, objective) -> dict:
    """{round: round_value} of a summary row's `speed_rounds`, for the rounds that have one."""
    out = {rd: round_value({"decode": x["decode_tps"], "long": x["long_tps"],
                            **{f"prefill:{d}": p["prompt_tps"] for d, p in x["prefill"].items()}}, objective)
           for rd, x in speed_rounds.items()}
    return {rd: v for rd, v in out.items() if v is not None}


def _squares(groups) -> tuple:
    """(the sum of squares around each group's own mean, the degrees of freedom), over groups of two or more."""
    groups = [g for g in groups if len(g) > 1]
    return (sum((x - statistics.mean(g)) ** 2 for g in groups for x in g), sum(len(g) - 1 for g in groups))


def engine_spread(con, gpus: list, objective) -> dict:
    """{engine: {"sd": the standard deviation, from one round to the next, of the difference between two candidates'
    values on this objective (a fraction), "candidates": how many it was seen over}}: over every study run stored so
    far on the same GPUs (`gpu_names`), the candidates with two or more complete rounds that have every speed the
    objective reads. Each candidate varies on its own, so a difference has twice the variance of one."""
    runs = [r[0] for r in con.execute("SELECT r.id, e.spec FROM explore_run r JOIN environment e"
                                      " ON e.id = r.environment_id").fetchall()
            if gpus and gpu_names(json.loads(r[1])) == list(gpus)]
    if not runs:
        return {}
    engine = dict(con.execute(f"SELECT id, json_extract(spec, '$.engine') FROM explore_candidate WHERE explore_run_id IN"
                              f" ({','.join('?' * len(runs))}) AND spec IS NOT NULL", runs).fetchall())
    need, seen = objective_speeds(objective), {}
    for cid, per in round_speeds(con, engine).items():
        values = [round_value(x, objective) for x in per.values() if all(x.get(k) for k in need)]
        if engine[cid] and len(values) > 1:
            seen.setdefault(engine[cid], []).append(values)
    out = {}
    for e, groups in sorted(seen.items()):
        squares, dof = _squares(groups)
        out[e] = {"sd": round(math.sqrt(2 * squares / dof), 6), "candidates": len(groups)}
    return out


def compare_spec(con, gpus: list, objective) -> dict:
    """What a new study run compares speeds with, stored in its spec (`compare`), so a resumed run and its report keep
    their decisions after later studies add history or the rule changes."""
    return {"gain": GAIN, "z": Z, "max_rounds": MAX_ROUNDS, "min_candidates": NOISE_MIN, "gpus": gpus,
            "engines": engine_spread(con, gpus, objective)}


def own_spread(history: dict, differences: list) -> float:
    """The spread of a difference in this study: the history's (`engine_spread`, counted as at most HISTORY_WEIGHT
    rounds) pooled with what the study's own candidates show. differences: per candidate, its value minus the
    reference's in each round both ran."""
    squares, dof = _squares(differences)
    n = min(history["candidates"], HISTORY_WEIGHT)
    return math.sqrt((n * history["sd"] ** 2 + squares) / (n + dof))


def objective_speeds(objective) -> list:
    """The speeds (`round_speeds`) an objective reads: `decode` and `long` for its decode part (explore.speed is their
    median), `prefill:<depth>` for each depth. Without an objective, the decode speed alone."""
    objective = objective or {"decode": 1.0}
    return ((["decode", "long"] if objective.get("decode") else [])
            + [f"prefill:{int(d)}" for d in sorted(int(d) for d in objective.get("prefill") or {})])


def value_noise(noise: dict | None, engine: str, objective) -> float | None:
    """The margin of a run whose spec holds a `noise` (stored before runs had a `compare`): the largest change its
    engine showed between two rounds, over the speeds the objective reads; None with fewer than NOISE_MIN candidates
    for one of them."""
    per = ((noise or {}).get("engines") or {}).get(engine) or {}
    need = (noise or {}).get("min_candidates", NOISE_MIN)
    xs = [per.get(k) for k in objective_speeds(objective)]
    if not xs or any(x is None or x["candidates"] < need for x in xs):
        return None
    return max(x["max"] for x in xs)
