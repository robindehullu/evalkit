"""How sure a difference between two scores is, who is tied for best, and which config stands for a model variant.

Two configs are compared task by task. The difference of their scores is the weighted sum of the task differences; its 95%
margin takes the spread of those within a category, pooled over the categories. Two are tied when the difference is no larger than
the margin: no difference was shown, which does not say there is none. DESIGN.md says why this margin and not another."""
import math

from . import curve

FEWEST = 10   # degrees of freedom (tasks minus categories) below which there is no margin
CLOSE = .05   # the most a config may be behind the highest score to be the mark (`fastest`)
UNKNOWN = {"behind": None, "margin": None, "tied": None}


def t975(df):
    """The 97.5% point of Student's t (a series in 1/df, right to 0.01 from 10 degrees of freedom on)."""
    z = 1.959964
    return z + (z**3 + z) / (4 * df) + (5 * z**5 + 16 * z**3 + 3 * z) / (96 * df**2)


def compare(tasks, a, b):
    """(difference, margin) of the scores of a and b; the margin is None with too few tasks. tasks: [(category, weight,
    {config: score})], the weights as the board has them."""
    diffs, total, squares = {}, 0, 0
    for category, w, scores in tasks:
        d = scores[a] - scores[b]
        diffs.setdefault(category, []).append(d)
        total += w * d
        squares += w * w
    df = len(tasks) - len(diffs)
    if df < FEWEST:
        return total, None
    spread = sum((d - sum(v) / len(v)) ** 2 for v in diffs.values() for d in v) / df
    return total, t975(df) * math.sqrt(spread * squares)


def _within(answers, x):
    """The score of a task's reps [(duration, score)] when only those within x seconds count (None: all)."""
    return sum(s for d, s in answers if x is None or d <= x) / len(answers)


def groups(tasks, configs, among, x=None, whole=None):
    """Each config's score within x seconds, how far it is behind the highest of `among`, and whether it is tied with it:
    {highest, rows: {config: {score, behind, margin, tied}}}. tasks: [(category, weight, {config: [(duration, score)]})];
    among: the ones that can be the best; whole: the ones to judge (default: `among`), of the others only the score is said."""
    whole = among if whole is None else whole
    now = [(c, w, {k: _within(by[k], x) for k in configs}) for c, w, by in tasks]
    score = {k: sum(w * by[k] for _, w, by in now) for k in configs}
    top = max(among, key=lambda k: score[k], default=None)
    rows = {}
    for k in configs:
        rows[k] = {"score": score[k], **UNKNOWN}
        if top is not None and k in whole:
            d, e = compare(now, top, k)
            rows[k].update(behind=d, margin=e, tied=None if e is None else d <= e + 1e-12)
    return {"highest": top, "rows": rows}


def fastest(tasks, configs, duration, whole):
    """Which of `configs` to use for these tasks: {highest, mark, rows: {config: {score, behind, margin, tied, duration}}}. mark: the
    fastest that is tied with the highest score and at most CLOSE behind it, or None when no margin can be given. Tied alone is
    not enough: with few tasks the margin is wide, and CLOSE is less than one task of 19. tasks, whole: as `groups`;
    duration: {config: seconds or None}."""
    if not tasks:
        return {"highest": None, "mark": None, "rows": {}}
    g = groups(tasks, configs, [k for k in configs if k in whole], whole=whole)
    good = [k for k, r in g["rows"].items() if r["tied"] and r["behind"] <= CLOSE + 1e-12 and duration[k] is not None]
    return {"highest": g["highest"], "mark": min(good, key=lambda k: (duration[k], k), default=None),
            "rows": {k: {**r, "duration": duration[k]} for k, r in g["rows"].items()}}


def pick(configs, score, duration):
    """The config that is the main entry of a model variant: its highest score; of those within curve.LEAD of it, the
    fastest. The same rule for every model, so nothing depends on which effort its maker chose as the default."""
    of = {k: -1 if score[k] is None else score[k] for k in configs}
    best = max(of.values())
    return min((k for k in configs if of[k] >= best - curve.LEAD),
               key=lambda k: (math.inf if duration[k] is None else duration[k], k))


def order(rows):
    """{config: (its place in its model variant, the config that heads it)} for the rows of one suite's leaderboard:
    [{config, variant, status, score, duration, whole}]. The head (place 1) is the main entry (`pick`), of the configs in
    use with every answer scored; when there is none, of those in use, else of all. The others keep the order given."""
    groups = {}
    for r in rows:
        groups.setdefault(r["variant"], []).append(r)
    out = {}
    for rs in groups.values():
        scored = [r for r in rs if r["score"] is not None]
        used = [r for r in scored if r["status"] != "archived"]
        among = [r for r in used if r["whole"]] or used or scored or rs
        head = pick([r["config"] for r in among], {r["config"]: r["score"] for r in among},
                    {r["config"]: r["duration"] for r in among})
        for i, k in enumerate(sorted((r["config"] for r in rs), key=lambda k: k != head), 1):
            out[k] = (i, head)
    return out


def board(tasks, variants, curves, duration, whole, within=None):
    """What the page says of model variants. variants: {variant: [config]}; curves: curve.curve of each config; duration:
    {config: seconds or None}; whole: the configs with every answer. Returns picks: {variant: its main entry}; rows and
    highest: as `groups`, within the limit, best among the main entries; sections: [{from, to, highest, tied}] over the
    durations, the last without an end; leads: curve.leads of the main entries. A config without a curve (an answer without a
    duration) is in the sections and the score within a limit of nobody."""
    if not tasks or not variants:
        return {"picks": {}, "highest": None, "rows": {}, "sections": [], "leads": []}
    every = [k for ks in variants.values() for k in ks]
    timed = [k for k in every if curves[k] is not None]
    if within is None:
        final = {k: sum(w * _within(by[k], None) for _, w, by in tasks) for k in every}
    else:
        final = {k: curve.at(curves[k], within) for k in every}
    picks = {v: pick(ks, final, duration) for v, ks in variants.items()}
    # a variant whose main entry is not complete yet cannot be the best; when none is complete, nothing is said
    best = [k for k in picks.values() if k in whole]
    drawn = [k for k in best if k in timed]
    sections = []
    for x in sorted({s[0] for k in drawn for s in curves[k]}):
        g = groups(tasks, drawn, drawn, x)
        tied = sorted(k for k, r in g["rows"].items() if r["tied"])
        if sections and (sections[-1]["highest"], sections[-1]["tied"]) == (g["highest"], tied):
            continue
        if sections:
            sections[-1]["to"] = x
        sections.append({"from": x, "to": None, "highest": g["highest"], "tied": tied})
    known = every if within is None else timed
    g = groups(tasks, known, best if within is None else drawn, within, whole)
    rows = {k: g["rows"].get(k, {"score": None, **UNKNOWN}) for k in every}
    return {"picks": picks, "highest": g["highest"], "rows": rows, "sections": sections,
            "leads": curve.leads({k: curves[k] for k in drawn})}
