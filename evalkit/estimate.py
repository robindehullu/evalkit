"""How long a run will take, question by question, from the answers already in the database. Read-only.

For each answer a run still has to make (question x rep) with config C, the first rule that applies:
  own     C answered this question before (any version or rep, same params preferred): mean duration of those answers.
  tokens  Other configs answered it: answer length = their mean length (per config, then averaged) x C's verbosity,
          capped at the suite's max_tokens, else at C's context; time = prompt tokens / C's prompt speed +
          answer tokens / C's generation speed, at most the time limit (stream.TIME_LIMIT_S). Verbosity = how long C's answers are next to the other configs' on the questions both
          answered (geometric mean of the ratios); 1 when they share none.
  others  C has no answers with speeds yet: the other configs' median duration for the question.
  config  Nobody answered the question: C's mean duration over all its answers.
These are plain means, not the leaderboards' task duration (views.reps_duration_sql): an estimate is a sum, and
damping the slow reps would make it too short.
Plus C's mean model load time once per run (a collection loads its model once; the queue skips it when the item
before uses the same server).

A duration is close to prompt/prompt_speed + tokens/gen_speed (checked 2026-12-14: residual median under 0.5 s
per answer, a few seconds for harness tasks), so the token rule mostly depends on how well answer length carries
over between models. `python -m evalkit.estimate --backtest` replays finished runs with only the answers that
existed before each run started and prints estimate vs actual."""
from __future__ import annotations

import math
import time
from collections import defaultdict
from statistics import mean, median

from . import db, paths, runqueue, stream, views


ROOT = paths.root()
DB = paths.db_path()
TTL = 20   # seconds the task list and the answer history are cached (the dashboard asks every 5 s)

# every valid answer with a time (the views own which answers are valid)
HIST = """SELECT a.run_id, a.task_id, a.params_hash, a.config, s.started_at, s.duration_s,
  s.prompt_tokens, s.gen_tokens, s.prompt_tps, s.gen_tps
  FROM answer_state a JOIN sample s ON s.id = a.sample_id
  WHERE a.valid AND s.duration_s > 0"""


def connect():
    """The database, read-only (db.connect: refuses one behind this code's schema). n/a is as of the last sync."""
    return db.connect(DB, readonly=True)


def fallback(left: int, durations) -> float | None:
    """Seconds left when plan() cannot run: answers left times the mean duration of this run's own answers."""
    xs = [w for w in durations if w is not None]
    if not left or not xs:
        return None
    return left * (sum(xs) / len(xs))


class Times:
    """What the answers in the database say about durations, per config and per question."""

    def __init__(self, hist, loads=None):
        self.ct, self.t, self.c = defaultdict(list), defaultdict(list), defaultdict(list)
        for h in hist:
            self.ct[h["config"], h["task_id"]].append(h)
            self.t[h["task_id"]].append(h)
            self.c[h["config"]].append(h)
        self.loads = loads or {}
        self._verb, self._speed = {}, {}

    def speed(self, c):
        """(generation tok/s, prompt tok/s, mean duration in s) of config c, token-weighted."""
        if c not in self._speed:
            rs = self.c.get(c, [])
            g = [(r["gen_tokens"], r["gen_tokens"] / r["gen_tps"]) for r in rs if r["gen_tokens"] and r["gen_tps"]]
            p = [(r["prompt_tokens"], r["prompt_tokens"] / r["prompt_tps"]) for r in rs
                 if r["prompt_tokens"] and r["prompt_tps"]]
            self._speed[c] = (sum(a for a, _ in g) / sum(b for _, b in g) if g else None,
                              sum(a for a, _ in p) / sum(b for _, b in p) if p else None,
                              mean(r["duration_s"] for r in rs) if rs else None)
        return self._speed[c]

    def _others(self, task, c):
        """Per other config: mean answer and prompt tokens and mean duration on this question."""
        by = defaultdict(list)
        for r in self.t.get(task, []):
            if r["config"] != c:
                by[r["config"]].append(r)
        return [(mean(r["gen_tokens"] or 0 for r in rs), mean(r["prompt_tokens"] or 0 for r in rs),
                 mean(r["duration_s"] for r in rs)) for rs in by.values()]

    def verbosity(self, c):
        if c not in self._verb:
            logs = []
            for (cc, task), rs in self.ct.items():
                if cc != c:
                    continue
                o = [x[0] for x in self._others(task, c)]
                own = mean(r["gen_tokens"] or 0 for r in rs)
                if o and own > 0 and mean(o) > 0:
                    logs.append(math.log(own / mean(o)))
            self._verb[c] = math.exp(mean(logs)) if logs else 1.0
        return self._verb[c]

    def answer(self, c, task, ph=None, max_tokens=None):
        """(seconds, rule) for one answer of config c to question task."""
        own = self.ct.get((c, task))
        if own:
            same = [r for r in own if r["params_hash"] == ph] or own
            return mean(r["duration_s"] for r in same), "own"
        o = self._others(task, c)
        gen, pp, duration = self.speed(c)
        if o and gen:
            tok = mean(x[0] for x in o) * self.verbosity(c)
            if max_tokens:
                tok = min(tok, max_tokens)
            return min(tok / gen + (mean(x[1] for x in o) / pp if pp else 0), stream.TIME_LIMIT_S), "tokens"
        if o:
            return median(x[2] for x in o), "others"
        if duration:
            return duration, "config"
        return None, "none"


_cache = {}


def _cached(key, make):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < TTL:
        return hit[1]
    v = make()
    _cache[key] = (time.time(), v)
    return v


def times(con, before=None):
    def make():
        hist = con.execute(HIST + (" AND s.started_at < ?" if before else ""), (before,) if before else ()).fetchall()
        loads = dict(con.execute("SELECT c.name, AVG(r.load_s) FROM run r JOIN config_version cv ON cv.id = r.config_version_id JOIN config c ON c.id = cv.config_id"
                                 " WHERE r.load_s > 0" + (" AND r.started_at < ?" if before else "") +
                                 " GROUP BY c.name", (before,) if before else ()).fetchall())
        return Times(hist, loads)
    return make() if before else _cached(("times",), make)


def plan(name, config, *, con=None, busy_since=None, load=True):
    """Answers a run of suite or collection `name` with `config` still has to make, and how long they take. What is
    still to run comes from the to_run view, for the suites as the database last synced them (sync.due says whether
the repo changed since).

    busy_since: the run is going and its current answer started then (seconds since the epoch); that answer's
    elapsed time is taken off. load: add the model load time (False when the model is already loaded)."""
    con = con or connect()
    slots = defaultdict(list)
    for r in con.execute(
            "SELECT m.suite, sl.task_version_id, sl.task_id, sl.params_hash, sl.rep,"
            " COALESCE(json_extract(sv.params, '$.max_tokens'), (SELECT context FROM config WHERE name = ?)) AS max_tokens, (tr.rep IS NOT NULL) AS todo"
            " FROM dim_scope_member m JOIN suite_version sv ON sv.id = m.suite_version_id"
            " JOIN suite_version_slot sl ON sl.suite_version_id = m.suite_version_id"
            " LEFT JOIN (SELECT * FROM to_run WHERE config = ?) tr ON tr.suite_version_id = sl.suite_version_id"
            "  AND tr.task_version_id = sl.task_version_id AND tr.rep = sl.rep"
            " WHERE m.scope = ? AND NOT EXISTS (SELECT 1 FROM config_task_na n WHERE n.config = ?"
            "  AND n.task_id = sl.task_id)"
            " ORDER BY m.position, sl.rep, sl.task_id", (config, config, name, config)):   # the runner's order: rep 1 first
        slots[r["suite"]].append(r)
    members = [r["suite"] for r in con.execute("SELECT suite FROM dim_scope_member WHERE scope = ? ORDER BY position",
                                               (name,))]
    T = times(con)
    seen, parts, basis = set(), [], defaultdict(int)
    for suite in members:
        todo, reused = [], 0
        for r in slots[suite]:
            k = (r["task_version_id"], r["params_hash"], r["rep"])
            if not r["todo"] or k in seen:   # done, or made earlier in this collection
                reused += 1
                continue
            seen.add(k)
            s, rule = T.answer(config, r["task_id"], r["params_hash"], r["max_tokens"])
            basis[rule] += 1
            todo.append(s)
        parts.append({"suite": suite, "to_run": len(todo), "reused": reused,
                      "eta_s": sum(s for s in todo if s) if any(todo) else (0 if not todo else None), "_todo": todo})
    if busy_since:   # the answer in progress: count only what is left of it
        for p in parts:
            if p["_todo"]:
                first = p["_todo"][0] or 0
                p["eta_s"] = (p["eta_s"] or 0) - first + max(0.0, first - (time.time() - busy_since))
                break
    for p in parts:
        del p["_todo"]
    to_run = sum(p["to_run"] for p in parts)
    eta = sum(p["eta_s"] or 0 for p in parts)
    load_s = T.loads.get(config) if load and to_run else None
    # a retired config or suite (its file was deleted) has nothing to run: to_run and the scopes leave it out
    retired = bool(con.execute("SELECT 1 FROM config WHERE name = ? AND retired UNION ALL SELECT 1 FROM suite"
                               " WHERE name = ? AND retired", (config, name)).fetchone())
    return {"to_run": to_run, "reused": sum(p["reused"] for p in parts), "eta_s": eta + (load_s or 0) if to_run else 0,
            "load_s": load_s, "basis": dict(basis), "parts": parts, "retired": retired}


def busy_since(con, config):
    """When the answer in progress of config's live run started (the run the GPU lease is held for): the end of its
    last answer, else its start. None when no run of config is live."""
    r = con.execute("SELECT r.id, r.started_at, r.load_s FROM lease l JOIN run r ON r.id = l.run_id"
                    " JOIN config_version cv ON cv.id = r.config_version_id JOIN config c ON c.id = cv.config_id"
                    f" WHERE l.resource = 'gpu' AND {runqueue.live_sql('l')} AND r.status = 'running' AND c.name = ?",
                    (config,)).fetchone()
    if not r:
        return None
    end = con.execute("SELECT MAX(started_at + COALESCE(duration_s, 0)) FROM sample WHERE run_id = ?", (r["id"],)).fetchone()[0]
    return end or r["started_at"] + (r["load_s"] or 0)


def backtest(con=None):
    """Replay finished runs: estimate each from the answers made before it started; print estimate vs actual."""
    con = con or connect()
    runs = con.execute("SELECT r.id, r.suite, c.name AS config, r.started_at, COUNT(s.id) AS n, SUM(s.duration_s) AS actual"
                       " FROM run r JOIN config_version cv ON cv.id = r.config_version_id JOIN config c ON c.id = cv.config_id JOIN sample s ON s.run_id = r.id"
                       " JOIN answer_state a ON a.sample_id = s.id"
                       " WHERE r.status IN ('done', 'interrupted') AND NOT a.imported AND a.valid"
                       " GROUP BY r.id HAVING n >= 3 ORDER BY r.started_at").fetchall()
    print(f"{'run':>4} {'suite':24} {'config':44} {'n':>3} {'actual':>8} {'new':>8} {'old':>8}  rules")
    errs_new, errs_old = [], []
    for r in runs:
        T = times(con, before=r["started_at"])
        rows = con.execute("SELECT a.task_id, a.params_hash, s.duration_s FROM answer_state a JOIN sample s"
                           " ON s.id = a.sample_id WHERE a.run_id = ? AND a.valid", (r["id"],)).fetchall()
        est, rules = 0.0, defaultdict(int)
        for x in rows:
            s, rule = T.answer(r["config"], x["task_id"], x["params_hash"])
            rules[rule] += 1
            est += s or 0
        old = T.speed(r["config"])[2]   # the queue's previous estimate: the config's mean duration
        old = old * len(rows) if old else None
        act = r["actual"]
        if rules.get("none", 0) < len(rows):
            errs_new.append(abs(math.log(max(est, 1) / act)))
        if old:
            errs_old.append(abs(math.log(old / act)))
        f = lambda v: "–" if v is None else f"{v / 60:.1f}m"
        print(f"{r['id']:>4} {r['suite'][:24]:24} {r['config'][:44]:44} {len(rows):>3} {f(act):>8} {f(est):>8} {f(old):>8}"
              f"  {' '.join(f'{k}:{v}' for k, v in sorted(rules.items()))}")
    g = lambda e: f"x{math.exp(median(e)):.2f} median, x{math.exp(mean(e)):.2f} mean" if e else "–"
    print(f"\nfactor off (1.00 = exact): per-question {g(errs_new)} over {len(errs_new)} runs;"
          f" mean duration {g(errs_old)} over {len(errs_old)} runs")

