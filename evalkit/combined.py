"""The "All benchmarks combined" board: one comparison of model variants across suites, and the list of suites the
pages offer.

A question (a benchmark item: task x generation settings) counts in the combined score only if every selected config
that can take it has a graded answer to it, so no model is helped or hurt by what it has not run yet. A question a
config cannot take (evalkit/support.py: an image without vision, a prompt larger than its context) is n/a for that
config only: it leaves that config's score and still counts for the others. Score = mean over categories (each
category weighs the same) or the plain mean over questions. The columns show groups of categories
(catalog.CATEGORY_GROUPS), averaged the same way; they do not change the score. This depends on which suites and configs the person
selects, so it cannot be a view; it reads the benchmark_* views, config_task_na and config_na_kind, and for the answers
that wait for a score (`unscored`) scope_answer and graders.judge_waiting.
The dashboard calls `board` and draws what it returns."""
import json
from collections import Counter

from . import catalog, graders


VIEWS = ("all", "core", "full", "vision", "long_context")
WEIGHTS = ("category", "task")
KINDS = ("vision", "long_context")
BRUTE_FORCE_LIMIT = 14   # up to this many configs every subset is tried for the widest fair comparison


class BadSelection(ValueError):
    """A request for a view, weight, suite or config the board does not have."""


def listed_suites(con, leaves_only=False) -> list[dict]:
    """The suites and collections the pages offer, by name: description, reps, number of questions, and for a
    collection its suites. Retired suites (their file is gone, evalkit sync) are not in scope_summary; their numbers
    stay in the database. A suite without questions is left out. leaves_only: no collections."""
    out = []
    for r in con.execute("SELECT * FROM scope_summary ORDER BY scope"):
        s = {"name": r["scope"], "description": r["description"], "reps": r["reps"]}
        if r["kind"] == "collection":
            if leaves_only:
                continue
            s["collection"] = json.loads(r["collection"] or "[]")
        elif not r["n_tasks"]:
            continue
        s["n_tasks"] = r["n_tasks"]
        out.append(s)
    return out


def unscored(con, root, scopes) -> dict:
    """The counting answers of these scopes that wait for a score: {config: {scope: {"judge": n, "rejudge": n,
    "grader": n}}}, only where one waits. judge: never judged; rejudge: judged only by an older judge version or name
    (both graders.judge_waiting); grader: no automatic grader has graded it (fact_answer.grading)."""
    marks = ",".join("?" * len(scopes))
    answers = con.execute("SELECT DISTINCT config, scope, sample_id, grading FROM scope_answer"
                          f" WHERE counts AND scope IN ({marks})", list(scopes)).fetchall()
    judge = {sid: state for sid, _spec, _version, state in
             graders.judge_waiting(con, root, sorted({r["sample_id"] for r in answers}))}
    out = {}
    for r in answers:
        state = judge.get(r["sample_id"])
        kind = ("judge" if state == "new" else "rejudge") if state else \
            "grader" if r["grading"] == "awaiting_grader" else None
        if kind:
            n = out.setdefault(r["config"], {}).setdefault(r["scope"], {"judge": 0, "rejudge": 0, "grader": 0})
            n[kind] += 1
    return out


def _total(xs):
    """The sum, added left to right (the board's numbers do not depend on how the language rounds a sum)."""
    t = 0
    for x in xs:
        t += x
    return t


def _mean(xs):
    return _total(xs) / len(xs)


class Data:
    """What the board is computed from: the benchmark items with each config's scores, n/a reasons and coverage."""

    def __init__(self, con):
        self.na = {}   # task -> config -> why
        for r in con.execute("SELECT config, task_id, na FROM config_task_na ORDER BY config"):
            self.na.setdefault(r["task_id"], {})[r["config"]] = r["na"]
        self.items = {}
        for r in con.execute("SELECT * FROM benchmark_item ORDER BY suite, task_id"):
            key = f"{r['task_id']}@{r['params_hash']}"
            it = self.items.setdefault(key, {
                "task_id": r["task_id"], "category": r["category"], "suites": [], "reps": {},
                "kinds": [k for k in KINDS if r["needs_vision" if k == "vision" else k]],
                "na": self.na.get(r["task_id"], {}), "scores": {}, "graded": {}, "duration": {}, "tokens": {}})
            it["suites"].append(r["suite"])
            it["reps"][r["suite"]] = r["reps"]
        for r in con.execute("SELECT * FROM benchmark_score"):
            it = self.items[f"{r['task_id']}@{r['params_hash']}"]
            it["scores"][r["config"]] = r["score"]
            it["graded"][r["config"]] = json.loads(r["reps"])
            it["duration"][r["config"]] = r["task_duration_s"]
            it["tokens"][r["config"]] = r["tokens"]
        self.coverage = {}   # config -> suite -> (graded, askable) answers; askable 0: it can take none of the suite
        for r in con.execute("SELECT * FROM benchmark_coverage"):
            self.coverage.setdefault(r["config"], {})[r["suite"]] = (r["graded"], r["askable"])
        missing = {}
        for r in con.execute("SELECT config, kind, why FROM config_na_kind"):
            missing.setdefault(r["config"], {})[r["kind"]] = r["why"]
        info = {r["config"]: dict(r) for r in con.execute("SELECT * FROM config_summary")}
        old = {}   # config -> suite -> answers made with an older task, config or answer format
        for r in con.execute("SELECT config, scope, out_of_date FROM leaderboard WHERE out_of_date > 0 AND scope IN"
                             " (SELECT suite FROM benchmark_item)"):
            old.setdefault(r["config"], {})[r["scope"]] = r["out_of_date"]
        self.configs = {}   # config -> description, in name order
        for r in con.execute("SELECT config, tps FROM benchmark_config ORDER BY config"):
            c = info.get(r["config"], {})
            self.configs[r["config"]] = {**c, "tps": r["tps"], "missing": missing.get(r["config"], {}),
                                         "out_of_date": old.get(r["config"], {})}


def board(con, root, suites=None, configs=None, view="all", weight="category", archived=False) -> dict:
    """The combined board. root: the repo (the judge's version is a hash of its rules); suites: the suites to include
    (default: every suite with a graded answer or one that waits for a score); configs: the
    configs to compare (default: the widest fair comparison, see `_best_set`); view: which questions and models
    (VIEWS); weight: score by category or by question (WEIGHTS); archived: list archived configs too. Raises
    BadSelection for a name or option the board does not have."""
    if view not in VIEWS:
        raise BadSelection(f"view must be one of {', '.join(VIEWS)}")
    if weight not in WEIGHTS:
        raise BadSelection(f"weight must be one of {', '.join(WEIGHTS)}")
    d = Data(con)
    leaf = listed_suites(con, leaves_only=True)
    waiting = unscored(con, root, [s["name"] for s in leaf])
    wait_in = {s for by in waiting.values() for s in by}
    graded = [s for s in leaf
              if s["name"] in wait_in or any(s["name"] in i["suites"] and i["scores"] for i in d.items.values())]
    graded_names = [s["name"] for s in graded]
    if suites is None:
        sel_s = set(graded_names)
    else:
        unknown = [s for s in suites if s not in graded_names]
        if unknown:
            raise BadSelection(f"no graded suite {', '.join(unknown)}")
        sel_s = set(suites)
    kind_view = view in KINDS

    def can(i, c):
        return not i["na"].get(c)

    def in_view(i):
        return not i["kinds"] if view == "core" else view in i["kinds"] if kind_view else True

    def can_view(c):
        m = d.configs[c]["missing"]
        return not m if view == "full" else not m.get(view) if kind_view else True

    def visible(c):
        st = d.configs[c]["status"]
        return can_view(c) and st != "test" and (archived or st != "archived")

    pool = [i for i in d.items.values() if in_view(i) and any(s in sel_s for s in i["suites"])]

    def shared_by(i, cs):
        """How many of these configs answered it, 0 when one that can take it has not (answered by every one that
        can take it, and by at least one)."""
        n = 0
        for c in cs:
            if i["scores"].get(c) is not None:
                n += 1
            elif can(i, c):
                return 0
        return n

    def name_of(c):
        """The name of a config; with the config's name too when another shown config is of the same model variant
        (configs.variant). Two variants can share a name: the icon after it tells them apart."""
        variant = lambda x: (d.configs[x]["variant"], d.configs[x]["vision"])
        same = [x for x in d.configs if visible(x) and variant(x) == variant(c)]
        return f"{d.configs[c]['variant']} · {c}" if len(same) > 1 else d.configs[c]["variant"]

    if configs is None:
        sel_c = _best_set([c for c in d.configs if can_view(c) and d.configs[c]["status"] not in ("archived", "test")],
                          pool, can)
    else:
        unknown = [c for c in configs if c not in d.configs]
        if unknown:
            raise BadSelection(f"no config {', '.join(unknown)} on the combined board")
        sel_c = set(configs)

    shown = [c for c in d.configs if visible(c)]   # by config name
    chosen = [c for c in d.configs if c in sel_c and c in shown]
    common = [i for i in pool if shared_by(i, chosen)]
    nobody = sum(1 for i in pool if not i["scores"])
    cats = sorted({i["category"] for i in common})
    groups = catalog.category_groups(cats)

    def need(i):
        """A question needs as many graded reps as the most any selected suite holding it asks for."""
        return max([1, *(i["reps"].get(s) or 1 for s in i["suites"] if s in sel_s)])

    def got(i, c):
        return sum(1 for r in i["graded"].get(c, []) if r <= need(i))

    models = []
    for c in chosen:
        by, mine, own = {}, [i for i in common if can(i, c)], [i for i in pool if can(i, c)]
        for i in mine:
            by.setdefault(i["category"], []).append(i["scores"][c])
        catm = {k: _mean(v) for k, v in by.items()}
        if not mine:
            score = None
        elif weight == "category":
            score = _mean(list(catm.values()))
        else:
            score = _mean([i["scores"][c] for i in mine])
        n = len(mine) or 1
        timed = [i["duration"][c] for i in mine if i["duration"].get(c) is not None]
        duration = _mean(timed) if timed else None   # over tasks; over a task's reps: views.reps_duration_sql
        shown_groups, na_groups = {}, {}
        for g in groups:
            has = [k for k in g["categories"] if k in catm]
            if has:
                shown_groups[g["name"]] = _mean([catm[k] for k in has] if weight == "category" else
                                                [s for k in has for s in by[k]])
            else:
                why = next((i["na"][c] for i in common if i["category"] in g["categories"] and not can(i, c)), None)
                if why:
                    na_groups[g["name"]] = why
        models.append({
            "config": c, "name": name_of(c), "score": score, "categories": catm, "groups": shown_groups, "na_groups": na_groups,
            "task_duration_s": duration, "tokens": _total(i["tokens"].get(c) or 0 for i in mine) / n,
            "duration_per_solved_s": duration / score if score and duration is not None else None,
            "tps": d.configs[c]["tps"], "n": len(mine), "of": len(own), "need_all": _total(need(i) for i in own),
            "done": sum(1 for i in own if got(i, c) >= need(i)), "reps": _total(got(i, c) for i in own)})

    def cover(c, s):
        """(graded, askable); nothing askable in a suite that is listed only for answers that wait for a score."""
        return d.coverage.get(c, {}).get(s, (0, 0))

    def covered(c, s):
        """Every answer this config can give in this suite is graded."""
        done, askable = cover(c, s)
        return done >= askable

    def gaps(c):
        """The suites where answers are missing or wait for a score, ticked or not: how many of its answers are graded
        and what the others wait for. A suite the config cannot take is no gap."""
        wait = waiting.get(c, {})
        return [{"suite": s, "graded": cover(c, s)[0], "askable": cover(c, s)[1], "unscored": wait.get(s)}
                for s in graded_names if not covered(c, s) or s in wait]

    rows = [{"config": c, "name": name_of(c), "label": d.configs[c]["variant"], "status": d.configs[c]["status"],
             "imported": d.configs[c]["imported"], "selected": c in sel_c,
             "out_of_date": sum(k for s, k in d.configs[c]["out_of_date"].items() if s in sel_s),
             "complete": all(covered(c, s) for s in sel_s), "gaps": gaps(c), "unscored": waiting.get(c, {})} for c in shown]
    return {"view": view, "weight": weight, "suites": [{"name": s, "selected": s in sel_s} for s in graded_names],
            "pool": len(pool), "common": len(common), "nobody": nobody, "categories": cats, "groups": groups, "models": models,
            "configs": rows, "archived_configs": sum(1 for c in d.configs.values() if c["status"] == "archived")}


def _best_set(cs, pool, can) -> set:
    """The widest fair comparison: the set of configs with the most scores on shared questions (configs x questions).
    Up to BRUTE_FORCE_LIMIT configs every subset is tried, in the order of the config names: a subset replaces the best
    so far when it scores more, or the same with more configs; beyond that the configs with the least coverage are
    dropped one by one."""
    def signature(i):
        scored = blocked = 0
        for k, c in enumerate(cs):
            if i["scores"].get(c) is not None:
                scored |= 1 << k
            elif can(i, c):
                blocked |= 1 << k
        return scored, blocked

    sigs = Counter(signature(i) for i in pool)

    def value(mask):
        if bin(mask).count("1") < 2:
            return 0
        return sum(bin(scored & mask).count("1") * n for (scored, blocked), n in sigs.items() if not blocked & mask)

    full = (1 << len(cs)) - 1
    best, best_value = full, value(full)
    if len(cs) <= BRUTE_FORCE_LIMIT:
        for m in range(1, 1 << len(cs)):
            v = value(m)
            if v > best_value or (v == best_value and bin(m).count("1") > bin(best).count("1")):
                best, best_value = m, v
    else:
        cover = {c: sum(1 for i in pool if i["scores"].get(c) is not None) for c in cs}
        order = sorted(range(len(cs)), key=lambda k: -cover[cs[k]])   # stable: the most covered first
        cur = order
        while len(cur) > 2:
            cur = cur[:-1]
            m = sum(1 << k for k in cur)
            v = value(m)
            if v > best_value:
                best, best_value = m, v
    return {c for k, c in enumerate(cs) if best >> k & 1}
