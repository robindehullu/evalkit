"""harness_cases grader: scores the per-case results an external harness stored with the sample
(partial credit = passed cases / all cases, as in the original reports)."""
import json


def harness_cases(sample, tv, gspec, golden):
    rec = json.loads(sample["extra"] or "{}").get("harness_record") or {}
    res = rec.get("results") or []
    info = {"stop": rec.get("stop"), "refused": rec.get("refused") or None, "turns": rec.get("turns")}
    if not res:
        return 0.0, False, {**info, "error": "no case results"}
    ok = sum(bool(x[1]) for x in res)
    return ok / len(res), ok == len(res), {**info, "passed": ok, "total": len(res),
                                           "failed": [x[0] for x in res if not x[1]][:30]}
