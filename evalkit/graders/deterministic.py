"""Deterministic graders: exact, regex.

Common options:
  field: answer (default when the task uses answer_format: answer_line) | content

exact compares the answer with the task's `expected` (graders.TASK_KEYS); regex reads only its spec.

The options each grader reads are checked when a task is linted (evalkit/specs.py GRADERS), so the functions below
trust their spec.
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
    if m:
        return m[-1]
    return last_boxed(content)   # fallback; the grade records the format via answer_format()


def last_boxed(text: str) -> str | None:
    """Contents of the last \\boxed{...}, with nested braces."""
    i = text.rfind("\\boxed{")
    if i < 0:
        return None
    j, depth = i + len("\\boxed{"), 1
    for k in range(j, len(text)):
        depth += {"{": 1, "}": -1}.get(text[k], 0)
        if depth == 0:
            return text[j:k]
    return None


def answer_format(sample) -> str:
    content = sample["content"] or ""
    return "answer_line" if ANS.findall(content) else ("boxed" if last_boxed(content) is not None else "none")


# What may stand around a value: spaces, markdown, and emoji (symbols and dingbats, arrows and stars, emoji with their skin
# tones, and the characters that join and style them). A strip, not a pattern: a model that loops writes thousands of them.
AROUND = " \t\n\r*`\ufe0f\u200d" + "".join(chr(c) for span in ((0x2600, 0x27C0), (0x2B00, 0x2C00), (0x1F000, 0x1FB00)) for c in range(*span))


def norm(x) -> str:
    """A value without capitals, markdown, a full stop and the emoji beside it; a value of emoji alone keeps them."""
    s = str(x).strip()
    s = s.rstrip(".").strip(AROUND) or s
    s = re.sub(r"[*`$]|\\boxed\{|\\text\{|[{}]", "", s).strip()
    return s.rstrip(".").strip().casefold()


def to_num(x):
    """The whole normalised value as a number, or None: `42.0` is 42, `42 or 43` is not a number."""
    s = norm(x).replace(",", "").replace(" ", "")
    try:
        return float(Fraction(s))
    except (ValueError, ZeroDivisionError):
        return None


def _missing(ans):
    return (0.0, False, {"error": "no ANSWER line found"}) if ans is None else None


def exact(sample, tv, gspec, expected):
    """expected: the accepted answer, or a list of them."""
    ans = answer_of(sample, tv, gspec)
    if (r := _missing(ans)):
        return r
    accepted = expected if isinstance(expected, list) else [expected]
    a = norm(ans)
    ok = any(a == norm(g) for g in accepted)
    if not ok:  # 42 == 42.0
        na = to_num(ans)
        ok = na is not None and any(to_num(g) == na for g in accepted if to_num(g) is not None)
    return float(ok), ok, {"answer": ans, "expected": expected, "format": answer_format(sample)}


def regex(sample, tv, gspec):
    text = answer_of(sample, tv, gspec) or ""
    pats = gspec["patterns"] if "patterns" in gspec else [gspec["pattern"]]
    hits = [bool(re.search(p, text, re.I | re.S)) for p in pats]
    score = sum(hits) / len(hits)
    return score, all(hits), {"hits": dict(zip(pats, hits))}
