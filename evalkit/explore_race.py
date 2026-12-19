"""Race helpers for exploration studies: which options helped, and how far an engine's speeds moved between rounds.

These used to live in explore_plan, which imported explore, which imported explore_plan. They sit here so the
planner only plans.
"""
import json
import statistics

def helped_options(rows: list, objective=None) -> dict:
    """{option: [(level, row)]}: the options that helped on their own, among a group's summary rows (explore.summary)
    of stage 1: faster than the reference as explore.improves says, whose quality is not known to differ (a candidate
    whose quality is still pending counts: the scoring after the last stage judges it), and without another level of
    the same option beating it. What stage 2 combines (`combine`), and one of the decisions a second round can
    change (explore.decisions)."""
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

NOISE_MIN = 10   # earlier candidates with two complete rounds an engine needs, per speed, before its noise counts


def gpu_names(environment_spec: dict) -> list:
    """The GPUs of an `environment` row's spec (configs.environment), by name: what "the same GPU" compares."""
    return [g.get("name") for g in (environment_spec or {}).get("gpus") or []]


def round_speeds(con, cand_ids) -> dict:
    """{candidate id: {round: {speed: tok/s}}}, per complete round (one with its `end` snapshot), for the speeds an
    objective reads: `decode` (the median of the round's decode probes), `long` and `prefill:<depth>` (prompt
    processing). What a round-to-round change is measured on, in history (`engine_noise`) and for the reference
    within a study (explore.reference_moved)."""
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
    median), `prefill:<depth>` for each depth. Without an objective, the decode speed alone."""
    objective = objective or {"decode": 1.0}
    return ((["decode", "long"] if objective.get("decode") else [])
            + [f"prefill:{int(d)}" for d in sorted(int(d) for d in objective.get("prefill") or {})])


def value_noise(noise: dict | None, engine: str, objective) -> float | None:
    """How far one more round can move a candidate's value (explore.value) for this engine, or None when the history
    in `noise` (a run's spec, from `engine_noise`) is not enough: fewer than NOISE_MIN candidates for one of the speeds
    the objective reads. The largest of those speeds' noise: the value is a weighted geometric mean of them, against
    the reference's. With two rounds a median moves by half of a round's change, the candidate's and the
    reference's together by at most the change itself."""
    per = ((noise or {}).get("engines") or {}).get(engine) or {}
    need = (noise or {}).get("min_candidates", NOISE_MIN)
    xs = [per.get(k) for k in objective_speeds(objective)]
    if not xs or any(x is None or x["candidates"] < need for x in xs):
        return None
    return max(x["max"] for x in xs)


