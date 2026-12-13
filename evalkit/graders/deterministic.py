"""Deterministic graders: exact, numeric, regex, contains.

Common options:
  field: answer (default when the task uses answer_format: answer_line) | content
"""
import re
from fractions import Fraction

ANS = re.compile(r"^\W*ANSWER\W*[:：]\s*(.+?)\s*$", re.I | re.M)


def answer_of(sample, tv, gspec) -> str | None:
    import json
    content = sample["content"] or ""
    field = gspec.get("field") or ("answer" if json.loads(tv["spec"]).get("answer_format") == "answer_line" else "content")
    if field == "content":
        return content
    m = ANS.findall(content)
    return m[-1] if m else None


def norm(x) -> str:
    s = str(x).strip()
    s = re.sub(r"[*`$]|\\boxed\{|\\text\{|[{}]", "", s).strip()
    return s.rstrip(".").strip().casefold()


def to_num(x):
    s = norm(x).replace(",", "").replace(" ", "")
    try:
        return float(Fraction(s))
    except (ValueError, ZeroDivisionError):
        m = re.search(r"-?\d+(?:\.\d+)?(?:e-?\d+)?", s)
        return float(m.group()) if m else None


def _missing(ans):
    return (0.0, False, {"error": "no ANSWER line found"}) if ans is None else None


def exact(sample, tv, gspec, golden):
    ans = answer_of(sample, tv, gspec)
    if (r := _missing(ans)):
        return r
    accepted = golden if isinstance(golden, list) else [golden]
    a = norm(ans)
    ok = any(a == norm(g) for g in accepted)
    if not ok:  # 42 == 42.0
        na = to_num(ans)
        ok = na is not None and any(to_num(g) == na for g in accepted if to_num(g) is not None)
    return float(ok), ok, {"answer": ans, "golden": golden}


def numeric(sample, tv, gspec, golden):
    ans = answer_of(sample, tv, gspec)
    if (r := _missing(ans)):
        return r
    a, g = to_num(ans), float(golden)
    if a is None:
        return 0.0, False, {"answer": ans, "error": "not a number"}
    tol = max(gspec.get("tol_abs", 0), abs(g) * gspec.get("tol_rel", 1e-9))
    ok = abs(a - g) <= tol
    return float(ok), ok, {"answer": a, "golden": g, "tol": tol}


def regex(sample, tv, gspec, golden):
    text = answer_of(sample, tv, gspec) or ""
    pats = gspec["patterns"] if "patterns" in gspec else [gspec["pattern"]]
    hits = [bool(re.search(p, text, re.I | re.S)) for p in pats]
    score = sum(hits) / len(hits)
    return score, all(hits), {"hits": dict(zip(pats, hits))}


def contains(sample, tv, gspec, golden):
    text = (answer_of(sample, tv, gspec) or "").casefold()
    subs = gspec.get("all", []) or gspec.get("any", [])
    hits = [s.casefold() in text for s in subs]
    ok = all(hits) if "all" in gspec else any(hits)
    return (sum(hits) / len(hits) if "all" in gspec else float(ok)), ok, {"hits": dict(zip(subs, hits))}
