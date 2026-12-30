"""Score over duration: the score a config reaches (y) when an answer earns its score only if it finished within x
seconds. A failure never adds to it, so it needs no duration that stands for "never", and a slow but right answer adds
late. The right end of the line is the leaderboard's score.

A curve is a list of steps [x, y], x rising: from x seconds on, the score is y (0 before the first step). It is None when
one of the answers has no duration (imported). The boards (dashboard/server.py for a suite, combined.py) give each answer
its share of the score, so a curve always ends at the score they show; `board` is what both send to the page."""
import bisect
import math

from . import views

LEAD = 0.01   # another config takes the lead when it is more than this ahead (1 point), so near ties make no slivers
SHORTEST = 1.05   # and it keeps it for more than this ratio of durations: a shorter lead would not show on a log axis


class BadLimit(ValueError):
    """A limit that is not a number of seconds above 0."""


def curve(parts):
    """The steps of a curve. parts: (duration_s, what the answer adds to the score) of every answer that counts."""
    parts = list(parts)
    if not parts or any(x is None for x, _ in parts):
        return None
    steps, y = [], 0
    for x, gain in sorted(parts):
        if not gain:
            continue
        y += gain
        if steps and steps[-1][0] == x:
            steps[-1][1] = y
        else:
            steps.append([x, y])
    return steps


def at(c, x):
    """The score reached within x seconds (None: no limit); None without a curve."""
    if c is None:
        return None
    i = len(c) if x is None else bisect.bisect_right(c, x, key=lambda s: s[0])
    return c[i - 1][1] if i else 0


def leads(curves) -> list[dict]:
    """Which config leads where: [{config, from, to}] in seconds, without gaps, from the first score anyone reaches; the
    last has no end (to: None). The one that leads keeps the lead until another is more than LEAD ahead; a
    lead shorter than SHORTEST goes to the one before it (the first: to the one after it)."""
    cs = {k: c for k, c in curves.items() if c}
    out = []
    for x in sorted({s[0] for c in cs.values() for s in c}):
        y = {k: at(c, x) for k, c in cs.items()}
        best = max(sorted(cs), key=lambda k: (y[k], at(cs[k], None)))
        if out and y[best] - y[out[-1]["config"]] <= LEAD + 1e-9:
            continue
        if out:
            out[-1]["to"] = x
        out.append({"config": best, "from": x, "to": None})
    kept = []
    for s in out:
        brief = s["to"] is not None and s["to"] < SHORTEST * s["from"]
        if kept and (brief or kept[-1]["config"] == s["config"]):
            kept[-1]["to"] = s["to"]
        elif not brief:
            kept.append({**s, "from": s["from"] if kept else out[0]["from"]})
    return kept


def of_scope(con, scope, off=()) -> dict:
    """{config: curve} of a suite or collection, over the answers its leaderboard's score is the mean of
    (views.leaderboard_sql). off: the capabilities whose questions do not count."""
    parts = {}
    for config, duration, score in con.execute(
            "SELECT f.config, f.duration_s, f.score FROM scope_answer f WHERE f.counts AND f.score IS NOT NULL AND f.scope = ?"
            + views.dropped_sql(off, "f.task_version_id"), (scope,)):
        parts.setdefault(config, []).append((duration, score))
    return {k: curve((x, s / len(v)) for x, s in v) for k, v in parts.items()}


def limit(text) -> float | None:
    """The limit a request asks for, in seconds; None when it names none."""
    if text is None:
        return None
    try:
        x = float(text)
    except ValueError:
        x = math.nan
    if not (math.isfinite(x) and x > 0):
        raise BadLimit(f"within must be a number of seconds above 0, not {text!r}")
    return x


def board(curves, within=None) -> dict:
    """What a board says of its configs' curves: the curves, who leads where, and each one's score within the limit."""
    return {"curves": curves, "leads": leads(curves), "within": within,
            "scores": {} if within is None else {k: at(c, within) for k, c in curves.items()}}
