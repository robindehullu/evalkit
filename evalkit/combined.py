"""The "All benchmarks combined" board: one comparison of model variants across suites, and the list of suites the
pages offer.

A question (a benchmark item: task x generation settings) counts in the combined score only if every selected config
has a graded answer to it, so no model is helped or hurt by what it has not run yet. The person picks the capabilities
to compare on (support.pick: vision, long context, other languages): the questions of one that is off are dropped, and a config that
cannot take one of the remaining questions is left out, so every config on the board is scored on the same questions.
Score = mean over categories (each category weighs the same) or the plain mean over questions. The columns show groups of categories
(catalog.CATEGORY_GROUPS), averaged the same way; they do not change the score. This depends on which suites and configs the person
selects, so it cannot be a view; it reads the benchmark_* views and config_task_na, and for the answers
that wait for a score (`unscored`) scope_answer and graders.judge_waiting.
The dashboard calls `board` and draws what it returns."""
import json
from collections import Counter

from . import catalog, curve, graders, margin, specs, support, task_length, views


WEIGHTS = ("category", "task")
BRUTE_FORCE_LIMIT = 14   # up to this many configs every subset is tried for the widest fair comparison


class BadSelection(ValueError):
    """A request for a weight, suite or config the board does not have."""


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


def unscored(con, root, scopes, off=()) -> dict:
    """The counting answers of these scopes that wait for a score: {config: {scope: {"judge": n, "rejudge": n,
    "grader": n}}}, only where one waits. judge: never judged; rejudge: judged only by an older judge version or name
    (both graders.judge_waiting); grader: no automatic grader has graded it (fact_answer.grading). off: the capabilities whose questions do not count."""
    marks = ",".join("?" * len(scopes))
    answers = con.execute("SELECT DISTINCT config, scope, sample_id, grading FROM scope_answer"
                          f" WHERE counts AND scope IN ({marks}){views.dropped_sql(off, 'task_version_id')}", list(scopes)).fetchall()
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
    """What the board is computed from: the benchmark items with each config's scores and n/a reasons."""

    def __init__(self, con):
        self.na = {}   # config -> task -> why
        for r in con.execute("SELECT config, task_id, na FROM config_task_na ORDER BY config"):
            self.na.setdefault(r["config"], {})[r["task_id"]] = r["na"]
        self.items = {}
        for r in con.execute("SELECT * FROM benchmark_item ORDER BY suite, task_id"):
            key = f"{r['task_id']}@{r['params_hash']}"
            it = self.items.setdefault(key, {
                "task_id": r["task_id"], "category": r["category"], "suites": [], "reps": {},
                "needs": json.loads(r["needs"]), "scores": {}, "graded": {}, "duration": {}, "timed": {}, "tokens": {}})
            it["suites"].append(r["suite"])
            it["reps"][r["suite"]] = r["reps"]
        for r in con.execute("SELECT * FROM benchmark_score"):
            it = self.items[f"{r['task_id']}@{r['params_hash']}"]
            it["scores"][r["config"]] = r["score"]
            it["graded"][r["config"]] = json.loads(r["reps"])
            it["duration"][r["config"]] = r["task_duration_s"]
            it["timed"][r["config"]] = json.loads(r["timed"])
            it["tokens"][r["config"]] = r["tokens"]
        info = {r["config"]: dict(r) for r in con.execute("SELECT * FROM config_summary")}
        self.configs = {}   # config -> description, in name order
        for r in con.execute("SELECT config, tps FROM benchmark_config ORDER BY config"):
            self.configs[r["config"]] = {**info.get(r["config"], {}), "tps": r["tps"]}

    def coverage(self, config, suite, pick=support.EVERYTHING) -> tuple[int, int]:
        """(graded, askable) answers of a config in a suite, over the questions that count; askable 0: it can take none."""
        graded = askable = 0
        for i in self.items.values():
            if suite in i["reps"] and pick.counts(i["needs"]) and i["task_id"] not in self.na.get(config, {}):
                askable += i["reps"][suite]
                graded += sum(rep <= i["reps"][suite] for rep in i["graded"].get(config, []))
        return graded, askable


def task_lengths(d) -> tuple[dict, list]:
    """({benchmark item: short, medium, long or None}, the configs that decide it). From every task and every config in use,
    so that nothing a person selects moves a task to another group. None: no duration, or a category of catalog.APART."""
    configs = task_length.deciding(d.configs)
    skills = {k: i for k, i in d.items.items() if i["category"] not in catalog.APART}
    return dict.fromkeys(d.items) | dict(zip(skills, task_length.split(list(skills.values()), configs))), configs


def _variants(infos, duration) -> list[dict]:
    """The configs by model variant and what tells those of one variant apart: [{id, name, model, settings: [{config,
    effort}]}], a setting per config, lowest effort first (by duration when one is not stated). Here a variant is what is loaded
    (name and images): one that does not think, and one made for a further effort, are efforts of the same variant. infos:
    {config: its description}; duration: {config: seconds or None}."""
    by = {}
    for c, info in infos.items():
        by.setdefault((info["base_variant"], info["vision"]), []).append(c)
    out = []
    for (name, _), cs in by.items():
        stated = all(infos[c]["effort"] for c in cs)

        def place(c):
            e = infos[c]["effort"]
            return specs.EFFORTS.index(e) if stated else e != "off", duration[c] is None, duration[c] or 0, c
        cs = sorted(cs, key=place)
        effort = {c: infos[c]["effort"] or ("default" if len(cs) > 1 else "") for c in cs}
        same = Counter(effort.values())   # two setups at the same effort: only their config names tell them apart
        out.append({"id": min(cs), "name": name, "model": infos[cs[0]]["model"] or name,
                    "settings": [{"config": c, "effort": c if same[effort[c]] > 1 else effort[c]} for c in cs]})
    return out


def efforts(con) -> dict[str, str]:
    """{config: the effort to name it by beside the others of its model variant}, "" when there is nothing to tell
    apart: what _variants calls each of the configs in use, and an archived config's own effort."""
    infos = {r["config"]: dict(r) for r in con.execute(
        "SELECT config, base_variant, vision, model, effort, status FROM config_summary WHERE COALESCE(status, '') <> 'test'")}
    used = {c: i for c, i in infos.items() if i["status"] != "archived"}
    out = {c: i["effort"] or "" for c, i in infos.items()}
    out |= {s["config"]: s["effort"] for v in _variants(used, dict.fromkeys(used)) for s in v["settings"]}
    return out


def board(con, root, suites=None, configs=None, capabilities=None, weight="category", archived=False, within=None,
          leads_of=(), tasks=None) -> dict:
    """The combined board. root: the repo (the judge's version is a hash of its rules); suites: the suites to include
    (default: every suite with a graded answer or one that waits for a score, except those with only tasks of
    catalog.APART); configs: the
    configs to compare (default: the widest fair comparison, see `_best_set`); capabilities: the ones to compare
    on (support.pick; default: its defaults); weight: score by category or by question (WEIGHTS); archived: list archived configs too; within: also the score reached
    within this many seconds (curve.board); leads_of: configs to say who leads where among, besides the main entries;
    tasks: show only the short, medium or long ones (task_length.NAMES), each of the same weight whatever `weight` says. Raises
    BadSelection for a name or option the board does not have, support.UnknownCapability for such a capability."""
    if weight not in WEIGHTS:
        raise BadSelection(f"weight must be one of {', '.join(WEIGHTS)}")
    if tasks is not None and tasks not in task_length.NAMES:
        raise BadSelection(f"tasks must be one of {', '.join(task_length.NAMES)}")
    d = Data(con)
    leaf = listed_suites(con, leaves_only=True)
    waiting = unscored(con, root, [s["name"] for s in leaf])
    wait_in = {s for by in waiting.values() for s in by}
    graded = [s for s in leaf
              if s["name"] in wait_in or any(s["name"] in i["suites"] and i["scores"] for i in d.items.values())]
    graded_names = [s["name"] for s in graded]
    if suites is None:
        sel_s = {s for s in graded_names if not {i["category"] for i in d.items.values() if s in i["suites"]} <= catalog.APART}
    else:
        unknown = [s for s in suites if s not in graded_names]
        if unknown:
            raise BadSelection(f"no graded suite {', '.join(unknown)}")
        sel_s = set(suites)
    asked = [i for i in d.items.values() if any(s in sel_s for s in i["suites"])]
    pick = support.pick(capabilities, [i["needs"] for i in asked])
    pool = [i for i in asked if pick.counts(i["needs"])]
    left_out = support.left_out(d.na, {i["task_id"] for i in pool})
    if pick.off:
        waiting = unscored(con, root, [s["name"] for s in leaf], pick.off)
    old = {}   # config -> suite -> answers made with an older task, config or answer format
    for r in con.execute(f"SELECT config, scope, out_of_date FROM ({views.leaderboard_sql(off=pick.off)}) WHERE"
                         " out_of_date > 0 AND scope IN (SELECT suite FROM benchmark_item)"):
        old.setdefault(r["config"], {})[r["scope"]] = r["out_of_date"]

    def offered(c):
        st = d.configs[c]["status"]
        return st != "test" and (archived or st != "archived")

    def visible(c):
        return offered(c) and c not in left_out

    def shared_by(i, cs) -> bool:
        """Whether every one of these configs has a score on it."""
        return bool(cs) and all(i["scores"].get(c) is not None for c in cs)

    if configs is None:
        sel_c = _best_set([c for c in d.configs if visible(c) and d.configs[c]["status"] != "archived"], pool)
    else:
        unknown = [c for c in configs if c not in d.configs]
        if unknown:
            raise BadSelection(f"no config {', '.join(unknown)} on the combined board")
        sel_c = set(configs)

    shown = [c for c in d.configs if visible(c)]   # by config name
    chosen = [c for c in d.configs if c in sel_c and c in shown]
    told = {s["config"]: (s["effort"], len(v["settings"]) > 1)
            for v in _variants({c: d.configs[c] for c in shown}, dict.fromkeys(shown)) for s in v["settings"]}

    def name_of(c):
        """The name of a config: its model variant's, with what tells it apart (_variants) when the variant has others."""
        effort, several = told[c]
        return f"{d.configs[c]['base_variant']} · {effort}" if several else d.configs[c]["variant"]

    common = shared = [i for i in pool if shared_by(i, chosen)]
    group_of, deciding = task_lengths(d)
    ids = {id(i) for i in shared}
    of_length = {g: [i for k, i in d.items.items() if group_of[k] == g and id(i) in ids] for g in task_length.NAMES}
    if tasks:
        common = of_length[tasks]
        weight = "task"   # a category can have one task in a group: by category it would weigh as much as seven of another
    nobody = sum(1 for i in pool if not i["scores"])
    cats = sorted({i["category"] for i in common})
    groups = catalog.category_groups(cats)

    def need(i):
        """A question needs as many graded reps as the most any selected suite holding it asks for."""
        return max([1, *(i["reps"].get(s) or 1 for s in i["suites"] if s in sel_s)])

    def got(i, c):
        return sum(1 for r in i["graded"].get(c, []) if r <= need(i))

    n_in = Counter(i["category"] for i in common)

    def share(i):
        """What a question weighs in the score."""
        return 1 / (len(n_in) * n_in[i["category"]]) if weight == "category" else 1 / len(common)

    curves = {c: curve.curve((x, s * share(i) / len(i["timed"][c])) for i in common for x, s in i["timed"][c]) for c in chosen}

    def durations_on(ts):
        """Each config's task duration on these tasks: the mean over tasks; over a task's reps: views.reps_duration_sql."""
        return {c: _mean(t) if (t := [i["duration"][c] for i in ts if i["duration"].get(c) is not None]) else None for c in chosen}

    def whole_on(ts):
        """The configs with every answer to these tasks."""
        return {c for c in chosen if all(got(i, c) >= need(i) for i in ts)}

    durations = durations_on(common)
    variants = _variants({c: d.configs[c] for c in chosen}, durations)
    by_variant = margin.board([(i["category"], share(i), i["timed"]) for i in common],
                              {v["id"]: [s["config"] for s in v["settings"]] for v in variants}, curves, durations,
                              whole_on(common), within)
    picks = by_variant.pop("picks")
    unknown = [c for c in leads_of if c not in curves]
    if unknown:
        raise BadSelection(f"{', '.join(unknown)} is not compared, so it leads nowhere")
    by_variant |= {"variants": [{**v, "main": picks[v["id"]]} for v in variants if picks], "leads_of": list(leads_of),
                   "leads_selected": curve.leads({c: curves[c] for c in leads_of})}

    def length(name):
        """A group of tasks for the table: what it holds, each variant's main entry on it (picks), and the rows with their
        mark (margin.fastest): of `leads_of`, else of the main entries. Every task weighs the same."""
        ts = of_length[name]
        secs = durations_on(ts)
        score = {c: _mean([i["scores"][c] for i in ts]) for c in chosen} if ts else {}
        entries = {v["id"]: margin.pick([s["config"] for s in v["settings"]], score, secs) for v in variants} if ts else {}
        return {"name": name, **task_length.describe(ts, deciding), "picks": entries, **margin.fastest(
            [(i["category"], 1 / len(ts), i["timed"]) for i in ts], list(leads_of or entries.values()), secs, whole_on(ts))}

    models = []
    for c in chosen:
        by = {}
        for i in common:
            by.setdefault(i["category"], []).append(i["scores"][c])
        catm = {k: _mean(v) for k, v in by.items()}
        if not common:
            score = None
        elif weight == "category":
            score = _mean(list(catm.values()))
        else:
            score = _mean([i["scores"][c] for i in common])
        duration = durations[c]
        shown_groups = {}
        for g in groups:
            has = [k for k in g["categories"] if k in catm]
            if has:
                shown_groups[g["name"]] = _mean([catm[k] for k in has] if weight == "category" else
                                                [s for k in has for s in by[k]])
        models.append({
            "config": c, "name": name_of(c), "score": score, "categories": catm, "groups": shown_groups,
            "task_duration_s": duration, "tokens": _total(i["tokens"].get(c) or 0 for i in common) / (len(common) or 1),
            "duration_per_solved_s": duration / score if score and duration is not None else None,
            "tps": d.configs[c]["tps"], "n": len(common), "of": len(pool), "need_all": _total(need(i) for i in pool),
            "done": sum(1 for i in pool if got(i, c) >= need(i)), "reps": _total(got(i, c) for i in pool)})

    coverage = {c: {s: d.coverage(c, s, pick) for s in graded_names} for c in shown}

    def covered(c, s):
        """Every answer this config can give in this suite is graded."""
        done, askable = coverage[c][s]
        return done >= askable

    def gaps(c):
        """The suites where answers are missing or wait for a score, ticked or not: how many of its answers are graded
        and what the others wait for. A suite the config cannot take is no gap."""
        wait = waiting.get(c, {})
        return [{"suite": s, "graded": coverage[c][s][0], "askable": coverage[c][s][1], "unscored": wait.get(s)}
                for s in graded_names if not covered(c, s) or s in wait]

    rows = [{"config": c, "name": name_of(c), "label": d.configs[c]["variant"], "variant": d.configs[c]["base_variant"],
             "vision": d.configs[c]["vision"], "status": d.configs[c]["status"],
             "imported": d.configs[c]["imported"], "selected": c in sel_c,
             "out_of_date": sum(k for s, k in old.get(c, {}).items() if s in sel_s),
             "complete": all(covered(c, s) for s in sel_s), "gaps": gaps(c), "unscored": waiting.get(c, {})} for c in shown]
    counted = {s for i in d.items.values() if pick.counts(i["needs"]) for s in i["suites"]}
    return {"capabilities": pick.switches, "asked": pick.asked, "weight": weight,
            # counts: some of its questions count with these capabilities
            "suites": [{"name": s, "selected": s in sel_s, "counts": s in counted} for s in graded_names],
            "left_out": [{"config": c, "label": d.configs[c]["variant"], "why": left_out[c]}
                         for c in d.configs if offered(c) and c in left_out],
            "pool": len(pool), "common": len(shared), "nobody": nobody,
            # tasks: the group shown (None: all shared tasks); lengths: each group's shared tasks and what the table says of them
            "tasks": tasks, "lengths": [length(g) for g in task_length.NAMES],
            "categories": cats, "groups": groups, "models": models,
            "over_duration": curve.board(curves, within), "by_variant": by_variant,
            "configs": rows, "archived_configs": sum(1 for c in d.configs.values() if c["status"] == "archived")}


def _best_set(cs, pool) -> set:
    """The widest fair comparison: the set of configs with the most scores on shared questions (configs x questions).
    Up to BRUTE_FORCE_LIMIT configs every subset is tried, in the order of the config names: a subset replaces the best
    so far when it scores more, or the same with more configs; beyond that the configs with the least coverage are
    dropped one by one."""
    def signature(i):
        return sum(1 << k for k, c in enumerate(cs) if i["scores"].get(c) is not None)

    sigs = Counter(signature(i) for i in pool)

    def value(mask):
        if bin(mask).count("1") < 2:
            return 0
        return bin(mask).count("1") * sum(n for scored, n in sigs.items() if scored & mask == mask)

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
