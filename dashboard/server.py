"""evalkit dashboard: a web view of data/evalkit.sqlite plus live machine state and the run queue.

  .venv/bin/evalkit dashboard [--port N]                   (N: the site config's [dashboard] port, 8002 by default)
  from another device: ssh -L 8002:127.0.0.1:8002 <host>, then open http://127.0.0.1:8002

Only the Python standard library; the database is opened read-only. Listens on 127.0.0.1 only and answers only
requests addressed to a local host name. Every number comes from evalkit's views (evalkit/views.py), its estimate
and its queue; this file only picks the rows and shapes them for the page. The only writes are run-queue changes
(dashboard/queue_api.py, evalkit/runqueue.py), and every POST needs the token in data/dashboard-token (created on first
start, mode 0600; read it on this machine and paste it into the page once).

Errors are HTTP status codes with {"error": message}: 400 a bad request, 401/403 not allowed, 404 not found, 500 a bug
(its traceback goes to the server log)."""
import contextlib
import hmac
import json
import math
import os
import secrets
import sqlite3
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from evalkit import paths

ROOT = paths.root()
DB = paths.db_path()
STATIC = paths.CHECKOUT / "dashboard" / "static"

from . import machine as host  # this machine: GPU, CPU, memory, disks
from . import queue_api  # run management
from .errors import BadRequest, HttpError, NotFound, is_busy
from evalkit import catalog, combined, margin, support  # noqa: E402  (the category groups; the combined board and its main entries, the list of suites)
from evalkit import configs  # noqa: E402  (how a model is named)
from evalkit import curve  # noqa: E402  (score over duration)
from evalkit import estimate as est  # noqa: E402  (time estimates)
from evalkit import explore  # noqa: E402  (studies: summary)
from evalkit import graders  # noqa: E402  (what waits for the judge)
from evalkit import parallel  # noqa: E402  (parallel tests: summary)
from evalkit import results  # noqa: E402  (the Results tab: a config's answers and why they got their grade)
from evalkit import telemetry  # noqa: E402  (the history of the hardware readings)
from evalkit import site_config  # noqa: E402  (this machine's values: the default port)
from evalkit import db as edb  # noqa: E402
from evalkit import views  # noqa: E402


# ---------- the database, read-only: one connection per request ----------
_local = threading.local()


def con():
    """The database, read-only. n/a is as of the last sync."""
    return edb.connect(DB, readonly=True)


@contextlib.contextmanager
def reading():
    """One connection for everything a request reads (the views are created once per connection)."""
    if getattr(_local, "con", None) is not None:
        yield _local.con
        return
    c = con()
    _local.con = c
    try:
        yield c
    finally:
        _local.con = None
        c.close()


def request_con():
    """The connection of the request being served (inside `reading()`)."""
    return _local.con


def rows(sql, args=()):
    with reading() as c:
        return [dict(r) for r in c.execute(sql, args)]


def history(minutes):
    try:
        return telemetry.history(minutes)
    except telemetry.TelemetryError as e:
        raise HttpError(503, str(e)) from None


# ---------- database views ----------
def place(xs):
    return ",".join("?" * len(xs))


def scope_info(scope):
    """The suite or collection `scope` as the database last synced it: (kind, suite version, reps), or None."""
    m = rows("SELECT m.kind, sv.version, sv.reps FROM dim_scope_member m"
             " LEFT JOIN suite_version sv ON sv.id = m.suite_version_id WHERE m.scope = ? ORDER BY m.position", (scope,))
    if not m:
        return None
    return m[0] if m[0]["kind"] == "suite" else {"kind": "collection", "version": "collection", "reps": None}


def capabilities(q):
    """The capabilities in the query (absent: None, the board's defaults)."""
    raw = q.get("capabilities", [None])[0]
    return None if raw is None else [x for x in raw.split(",") if x]


def within(q):
    """The limit in the query, in seconds (absent: None)."""
    try:
        return curve.limit(q.get("within", [None])[0])
    except curve.BadLimit as e:
        raise BadRequest(str(e)) from None


def suite_board(q):
    """The leaderboard of a suite for the capabilities in the query; questions=all: every question, n/a where a config
    cannot take it (the Results tab)."""
    if q.get("questions", ["all"])[0] != "all":
        raise BadRequest("questions can only be all")
    suite = text(q, "suite")
    if "questions" in q:
        return leaderboard(suite, limit=within(q))
    needs = [json.loads(r["needs"]) for r in rows("SELECT DISTINCT sl.task_id, t.needs FROM scope_slot sl JOIN"
                                                  " dim_task_version t ON t.task_version_id = sl.task_version_id"
                                                  " WHERE sl.scope = ?", (suite,))]
    try:
        return leaderboard(suite, support.pick(capabilities(q), needs), within(q))
    except support.UnknownCapability as e:
        raise BadRequest(str(e)) from None


def leaderboard(suite, pick=support.EVERYTHING, limit=None):
    """The numbers of a suite or collection. pick (support.Pick): the questions that count; the configs that cannot take
    one of them are left out (cannot_take). support.EVERYTHING: every question, each config scored on what it can take. limit: also the score
    reached within this many seconds. over_duration has a curve per variant's headline config and a score within the limit per config; `leads` compares the ones that
    have every answer and are not archived, `leads_archived` archived ones too."""
    off = pick.off
    info = scope_info(suite)
    if not info:
        raise NotFound(f"unknown suite {suite}")
    tids = [r["task_id"] for r in rows("SELECT DISTINCT task_id FROM scope_slot WHERE scope = ?"
                                       f"{views.dropped_sql(off, 'task_version_id')} ORDER BY task_id", (suite,))]
    na = {}   # config -> {task: why it cannot take it}, for every config that could be on a leaderboard
    for r in rows(f"SELECT config, task_id, na FROM config_task_na WHERE task_id IN ({place(tids)})"
                  " ORDER BY config, task_id", tids):
        na.setdefault(r["config"], {})[r["task_id"]] = r["na"]
    desc = {r["config"]: r for r in rows("SELECT * FROM dim_config")}
    ranks = {r["config"]: r for r in rows("SELECT config, label, vision FROM leaderboard_variant WHERE scope = ?", (suite,))}   # test configs have none
    if pick is support.EVERYTHING:
        cannot = rows("SELECT config, label, why FROM scope_cannot_take WHERE scope = ? ORDER BY config", (suite,))
    else:
        left_out = support.left_out(na, set(tids))
        ranks = {c: r for c, r in ranks.items() if c not in left_out}
        cannot = [{"config": c, "label": desc[c]["config_label"], "why": why} for c, why in left_out.items()
                  if desc[c]["config_status"] not in (None, "test", "archived")]
    with reading() as c:
        waiting = combined.unscored(c, ROOT, [suite], off)
        curves = curve.of_scope(c, suite, off)
    out = []
    for r in rows(f"SELECT * FROM ({views.scope_leaderboard_sql(off)}) WHERE scope = ?", (suite,)):
        if r["config"] not in ranks:
            continue
        ci = desc.get(r["config"], {})
        out.append({"config": r["config"], "label": ranks[r["config"]]["label"],
                    "status": ci.get("config_status"), "model": ci.get("model"), "developer": ci.get("developer"),
                    "quant": ci.get("quant"), "engine": ci.get("engine"), "imported": r["imported"], "retired": r["retired"],
                    "imported_answers": r["imported_answers"], "answers": r["answers"], "expected": r["expected"],
                    "out_of_date": r["out_of_date"], "builds": r["builds"], "graded": r["graded"], "score": r["score"],
                    "pass": r["pass"], "tps": r["tps"], "task_duration_s": r["task_duration_s"],
                    "duration_per_solved_s": r["duration_per_solved_s"], "tokens": r["tokens"], "vram": r["vram"],
                    "vram_gib": None if r["vram"] is None else r["vram"] / host.MIB,
                    "energy_j": r["energy_j"], "last": r["last"],
                    "unscored": waiting.get(r["config"], {}).get(suite, {"judge": 0, "rejudge": 0, "grader": 0})})
    out.sort(key=lambda r: (r["score"] is None, -(r["score"] or 0)))

    # one with answers missing or not graded yet has its score over other questions than the rest: it cannot lead
    complete = {r["config"] for r in out if r["answers"] >= r["expected"]
                and not r["unscored"]["judge"] + r["unscored"]["grader"]}
    places = margin.order([{"config": r["config"], "variant": (r["label"], ranks[r["config"]]["vision"]),
                            "status": r["status"], "score": r["score"], "duration": r["task_duration_s"],
                            "whole": r["config"] in complete} for r in out])
    for r in out:
        r["variant_rank"], r["head"] = places[r["config"]]

    heads = {r["config"]: curves.get(r["config"]) for r in out if r["variant_rank"] == 1 and r["score"] is not None}
    in_use = {r["config"] for r in out if r["status"] != "archived"}
    whole = {k: v for k, v in heads.items() if k in complete}
    over_duration = {**curve.board({r["config"]: curves.get(r["config"]) for r in out}, limit), "curves": heads,
                     "leads": curve.leads({k: c for k, c in whole.items() if k in in_use}),
                     "leads_archived": curve.leads(whole)}

    def by_key(by):
        return rows(f"SELECT config, key, score FROM ({views.leaderboard_sql(by, off=off)}) WHERE scope = ?", (suite,))

    cat_rows = by_key("category")
    heat = {}
    for r in cat_rows:
        if r["score"] is not None:
            heat.setdefault(r["config"], {})[r["key"]] = r["score"]
    groups = catalog.category_groups({r["key"] for r in cat_rows if r["key"]})
    group_heat = {}
    for r in (r for r in by_key("group") if r["score"] is not None):
        group_heat.setdefault(r["config"], {})[r["key"]] = r["score"]
    category = {r["id"]: r["category"] for r in rows("SELECT id, category FROM task")}
    na_groups = {}   # config -> {group without a score: why it cannot take it}
    for config, tasks_na in na.items():
        for g in groups:
            why = next((w for t, w in tasks_na.items() if category[t] in g["categories"]), None)
            if why and g["name"] not in group_heat.get(config, {}):
                na_groups.setdefault(config, {})[g["name"]] = why
    by = {}
    for r in (r for r in by_key("task") if r["score"] is not None):
        by.setdefault(r["key"], {})[r["config"]] = r["score"]
    hardest = [{"task_id": r["task_id"], "mean": r["mean"], "by": by.get(r["task_id"], {})}
               for r in rows("SELECT task_id, mean FROM leaderboard_task_mean WHERE scope = ? ORDER BY mean, task_id",
                             (suite,)) if r["task_id"] in tids]
    return {"suite": suite, "capabilities": pick.switches, "asked": pick.asked, "suite_version": info["version"], "reps": info["reps"], "n_tasks": len(tids),
            "rows": out, "categories": sorted({r["key"] for r in cat_rows if r["key"]}), "heat": heat,
            "groups": groups, "group_heat": group_heat, "na_groups": na_groups, "tasks": hardest, "na": na,
            "cannot_take": cannot, "over_duration": over_duration}


def missing_kinds() -> dict:
    """config -> {kind of question it cannot take: why}."""
    out = {}
    for r in rows("SELECT config, kind, why FROM config_na_kind"):
        out.setdefault(r["config"], {})[r["kind"]] = r["why"]
    return out


def suites_list():
    with reading() as c:
        return combined.listed_suites(c)


def runs(limit=200):
    """The newest runs. `state` is the run's status, except that a run whose row says running is `running` while the GPU
    lease is held for it (fact_run.live) and `stalled` when it is not: it crashed, or its lease has expired."""
    r = rows("SELECT * FROM fact_run ORDER BY started_at DESC LIMIT ?", (limit,))
    for x in r:
        x["state"] = run_state(x)
    return r


def run_state(x):
    """A run's or parallel run's state (see runs()), from its `status` and `live`."""
    return ("running" if x["live"] else "stalled") if x["status"] == "running" else x["status"]


def live():
    act = [r for r in runs(30) if r["state"] == "running"]
    for r in act:
        rid = r["run_id"]
        # a resumed run reuses the answers earlier runs left: they are shown as if it were one continuous run
        allx = rows("SELECT * FROM run_answer WHERE for_run = ? ORDER BY COALESCE(started_at, 0) DESC", (rid,))
        # what is still to run, in the runner's order (all tasks of rep 1 first); an answer that failed in this run
        # is not retried in it
        todo = rows("SELECT * FROM run_todo WHERE run_id = ? ORDER BY rep, task_id", (rid,))
        r["progress"] = rows("SELECT total, done, reused, out_of_date, score, task_duration_s, last, rep_started_at"
                             " FROM run_progress WHERE run_id = ?", (rid,))[0]
        # every task of the suite with all its reps: the one being worked on, the answered ones (newest first), the ones
        # still to run, in the runner's order, and the ones this config cannot take (one row each, status na)
        tasks = {}
        for a in allx:
            tasks.setdefault(a["task_id"], []).append(a)
        # a run never asks again what it answered itself, even when a later config edit leaves that still to run
        own = {(a["rep"], a["task_id"]) for a in allx if a["run_id"] == rid and a["status"] == "ok"}
        nxt = next(((t["rep"], t["task_id"]) for t in todo
                    if not t["failed"] and (t["rep"], t["task_id"]) not in own), None)
        started = r["progress"].pop("rep_started_at")
        for t in todo:   # reps still to run get an empty row, so every task shows all its reps
            now = (t["rep"], t["task_id"]) == nxt
            # a rep asked again (answered) shows its old answer while it waits, and only that it runs once it does
            if not t["failed"] and (now or not t["answered"]):
                mine = tasks.setdefault(t["task_id"], [])
                if now:
                    mine[:] = [a for a in mine if a["rep"] != t["rep"]]
                mine.append(
                    {"task_id": t["task_id"], "rep": t["rep"], "run_id": rid, "status": "running" if now else "pending",
                     "started_at": started if now else None})
        for n in rows("SELECT DISTINCT n.task_id, n.na FROM run r JOIN suite_version_slot sl ON sl.suite_version_id ="
                      " r.suite_version_id JOIN config_task_na n ON n.task_id = sl.task_id AND n.config = ?"
                      " WHERE r.id = ? ORDER BY n.task_id", (r["config"], rid)):
            tasks.setdefault(n["task_id"], [{**n, "run_id": rid, "status": "na"}])
        order = sorted(tasks, key=lambda t: not nxt or t != nxt[1])   # sorted() keeps the order of the others
        r["reps"] = [{k: a.get(k) for k in ("run_id", "task_id", "rep", "status", "na", "gen_tokens", "gen_tps",
                                            "duration_s", "score", "passed", "started_at", "finished_at",
                                            "gpu_power_avg_w", "out_of_date")}
                     for t in order for a in sorted(tasks[t], key=lambda a: a.get("rep") or 0)]
        r["task_means"] = task_means(rid)
        r["eta"] = run_eta(r)
    return {"active": act, "studies": live_studies(), "parallels": live_parallels()}


def task_means(run_id):
    """task -> how the model variants do on it, for the tasks of a run, asked as the run asks them (the task_mean view).
    A task none of them has answered is not in it."""
    return {r.pop("task_id"): r for r in rows(
        "SELECT task_id, variants, answers, score, task_duration_s, tokens FROM task_mean WHERE (task_version_id,"
        " params_hash) IN (SELECT sl.task_version_id, sl.params_hash FROM run r JOIN suite_version_slot sl"
        " ON sl.suite_version_id = r.suite_version_id WHERE r.id = ?)", (run_id,))}


def live_parallels():
    """The parallel tests being run now, each as parallel_run() gives it. They are not in fact_run, so live() lists
    them apart."""
    return [parallel_run(r["id"]) for r in rows("SELECT id FROM parallel_test_run WHERE live = 1 ORDER BY id DESC")]


def parallels():
    """Every parallel run (the parallel_test_run view), newest first: what the Parallel tab lets one pick."""
    out = rows("SELECT id, test, status, live, started_at, finished_at, queue_item_id FROM parallel_test_run"
               " ORDER BY id DESC LIMIT 200")
    for x in out:
        x["state"] = run_state(x)
    return out


def parallel_run(run_id):
    """What parallel.summary says about one parallel run, and its state (see runs())."""
    with reading() as c:
        try:
            s = parallel.summary(c, run_id)
        except KeyError as e:
            if not c.execute("SELECT 1 FROM parallel_run WHERE id = ?", (run_id,)).fetchone():
                raise NotFound(f"no parallel run {run_id}") from e
            raise
    return finite({**s, "state": run_state(s["run"])})


def live_studies():
    """The studies (evalkit/explore.py) being run now. They are not in fact_run, so live() lists them apart.
    Running = study_run.live: marked running, and the GPU lease is held for the study run."""
    res = []
    for r in rows("SELECT id, study, rounds, notes, started_at FROM study_run WHERE live = 1 ORDER BY id DESC LIMIT 3"):
        with reading() as c:
            p = explore.progress(c, r["id"])
        last = rows("SELECT c.grp, c.name, m.round, m.probe, m.started_at, m.gen_tps FROM explore_measure m"
                    " JOIN explore_candidate c ON c.id = m.candidate_id WHERE c.explore_run_id=?"
                    " ORDER BY m.started_at DESC LIMIT 1", (r["id"],))
        r.update(candidates=p["candidates"], dropped=p["dropped"], starts_done=p["starts_done"],
                 starts_total=p["starts_total"], last=last[0] if last else None)
        res.append(r)
    return res


def studies():
    """Every study run (the study_run view), newest first, with the model variant it covers (explore.summary's
    `variant`, as stored): what the Studies tab lets one pick."""
    return rows("SELECT id, study, json_extract(spec, '$.variant') AS variant, status, rounds, started_at, finished_at,"
                " live FROM study_run ORDER BY id DESC LIMIT 200")


def study(run_id):
    """What explore.summary says about one study run, as the Studies tab shows it."""
    c = request_con()
    if not c.execute("SELECT 1 FROM study_run WHERE id = ?", (run_id,)).fetchone():
        raise NotFound(f"no study run {run_id}")
    return finite(explore.summary(c, run_id))


def finite(x):
    """x with every infinite or NaN number null: JSON has no such numbers, and a browser refuses the body."""
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if isinstance(x, dict):
        return {k: finite(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [finite(v) for v in x]
    return x


def run_eta(r):
    """Time left for a running run, per question (evalkit/estimate.py): this suite, and the whole collection.
    When the estimate cannot be made, estimate.fallback uses this run's recent answers."""
    with reading() as c:
        try:
            p = est.plan(r["collection"] or r["suite"], r["config"], con=c, load=False,
                         busy_since=est.busy_since(c, r["config"]))
        except sqlite3.OperationalError as e:
            if not is_busy(e):
                raise
            p = None   # the database is busy: fall back to this run's own answers
    if p is None:
        own = [a["duration_s"] for a in r.get("reps") or [] if a.get("run_id") == r["run_id"] and a.get("status") == "ok"
               and a.get("duration_s") is not None]
        left = max(0, (r.get("progress") or {}).get("total", 0) - (r.get("progress") or {}).get("done", 0))
        eta = est.fallback(left, own)
        return {"suite_s": eta, "suite_left": left, "total_s": eta, "total_left": left, "basis": {"recent": len(own)}}
    part = next((x for x in p["parts"] if x["suite"] == r["suite"]), None)
    return {"suite_s": part and part["eta_s"], "suite_left": part and part["to_run"], "total_s": p["eta_s"],
            "total_left": p["to_run"], "basis": p["basis"]}


def usage():
    """The Usage page: per day, in total, per grader, per model and per model variant (the usage_*
    views). A model's `name` is the one its variants are shown with (configs.model_display)."""
    total = rows("SELECT * FROM usage_total")[0]
    with reading() as c:
        waiting = len(graders.judge_waiting(c, ROOT))   # its one rule: graders, not a view (see usage_total)
    names = configs.load_models(ROOT)
    models = [{**m, "name": m["model"] and configs.model_display(m["model"], names)}
              for m in rows("SELECT * FROM usage_model ORDER BY model")]
    return {"days": rows("SELECT * FROM usage_day ORDER BY day"), "judge_waiting": waiting,
            "total": total, "graders": rows("SELECT * FROM usage_grader ORDER BY n DESC, grader"),
            "models": models, "variants": rows("SELECT * FROM usage_variant ORDER BY variant, vision DESC")}


def combined_board(q):
    """The combined board for the suites and configs in the query (absent: every graded suite, the widest fair
    comparison); a name or option the board does not have is a 400."""
    def names(key):
        raw = q.get(key, [None])[0]
        return None if raw is None else [x for x in raw.split(",") if x]
    archived = q.get("archived", ["0"])[0]
    if archived not in ("0", "1"):
        raise BadRequest("archived must be 0 or 1")
    try:
        with reading() as c:
            return combined.board(c, ROOT, suites=names("suites"), configs=names("configs"),
                                  capabilities=capabilities(q), weight=q.get("weight", ["category"])[0],
                                  archived=archived == "1", within=within(q), leads_of=names("leads_of") or (),
                                  tasks=q.get("tasks", [None])[0])
    except (combined.BadSelection, support.UnknownCapability) as e:
        raise BadRequest(str(e)) from None


def result(read, *args):
    """What evalkit/results.py's `read` gives; a name it does not know is a 404."""
    try:
        return read(request_con(), ROOT, *args)
    except results.Unknown as e:
        raise NotFound(str(e)) from None


def results_task(q):
    return result(results.task, text(q, "suite"), text(q, "task"), q.get("config", [None])[0])


def labels():
    """config name -> how it is shown (configs.display_name) and the kinds of question it cannot take, with why, and
    the effort to name it by (combined.efforts), its status and its model, for every page."""
    missing = missing_kinds()
    with reading() as c:
        efforts = combined.efforts(c)
    return {r["config"]: {"label": r["variant"], "missing": missing.get(r["config"], {}),
                          "effort": efforts.get(r["config"], ""), "status": r["status"], "model": r["model"]}
            for r in rows("SELECT config, config_label AS variant, config_status AS status, model FROM dim_config")}


# ---------- requests ----------
def number(q, name, lo, hi):
    """Query parameter `name` as a number in (lo, hi]."""
    raw = q.get(name, [None])[0]
    if raw is None:
        raise BadRequest(f"{name} is needed")
    try:
        x = float(raw)
    except ValueError:
        raise BadRequest(f"{name} must be a number") from None
    if not lo < x <= hi:
        raise BadRequest(f"{name} must be above {lo:g} and at most {hi:g}")
    return x


def integer(q, name):
    """Query parameter `name` as a whole number."""
    raw = q.get(name, [None])[0]
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise BadRequest(f"{name} must be a whole number") from None


def text(q, name):
    v = q.get(name, [""])[0]
    if not v:
        raise BadRequest(f"{name} is needed")
    return v


ROUTES = {"/api/hardware": lambda q: host.hardware(),
          "/api/history": lambda q: history(number(q, "minutes", 0, 7 * 24 * 60)),
          "/api/combined": combined_board, "/api/live": lambda q: live(),
          "/api/usage": lambda q: usage(),
          "/api/runs": lambda q: runs(), "/api/studies": lambda q: studies(),
          "/api/study": lambda q: study(integer(q, "run")),
          "/api/parallels": lambda q: parallels(), "/api/parallel": lambda q: parallel_run(integer(q, "run")),
          "/api/results": lambda q: result(results.tree, q.get("config", [None])[0]),
          "/api/results/task": results_task,
          "/api/results/answer": lambda q: result(results.answer, integer(q, "id")),
          "/api/suites": lambda q: suites_list(), "/api/labels": lambda q: labels(),
          "/api/queue": lambda q: queue_api.queue(request_con(), queue_api.fingerprint(ROOT, DB), ROOT),
          "/api/queue/preview": lambda q: queue_api.preview(request_con(), q.get("suite", [""])[0],
                                                             q.get("config", [""])[0], ROOT),
          "/api/leaderboard": suite_board}
STATIC_TYPES = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                ".svg": "image/svg+xml", ".html": "text/html; charset=utf-8"}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
TOKEN_HEADER = "X-Evalkit-Token"
MAX_BODY = 1 << 20
# The page shows text that models wrote and takes the sudo password of a power-off. It escapes that text; should one place
# forget to, the browser still runs only the scripts this server serves as files, sends data nowhere else, and shows the
# page in no other site's frame. Styles may be inline: the page sets widths and colours that way.
POLICY = ("default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none';"
          " base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def token_file():
    return ROOT / "data" / "dashboard-token"


def load_token():
    """The token POSTs need: created on first start, readable only by this user (a file left open is closed)."""
    f = token_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        os.chmod(f, 0o600)
        if f.read_text().strip():
            return f.read_text().strip()
        fd = os.open(f, os.O_WRONLY | os.O_TRUNC, 0o600)   # an empty file would let an empty header in: make a token
    token = secrets.token_urlsafe(32)
    with os.fdopen(fd, "w") as out:
        out.write(token + "\n")
    return token


def static_file(rel):
    try:
        f = (STATIC / rel).resolve()
    except ValueError:   # a NUL byte in the name
        raise NotFound(f"no file {rel!r}") from None
    if STATIC.resolve() not in f.parents or not f.is_file() or f.suffix not in STATIC_TYPES:
        raise NotFound(f"no file {rel}")
    return f.read_bytes(), STATIC_TYPES[f.suffix]


class H(BaseHTTPRequestHandler):
    token = ""   # set by make_server

    def do_GET(self):
        self.serve(self.get)

    def do_POST(self):
        self.serve(self.post)

    def serve(self, handler):
        try:
            host_name = urlsplit("//" + (self.headers.get("Host") or "")).hostname
            if host_name not in LOCAL_HOSTS:
                raise HttpError(403, "this dashboard answers only on a local host name (use the SSH tunnel)")
            status, body, ctype = handler(urlsplit(self.path))
        except BadRequest as e:
            status, body, ctype = 400, json.dumps({"error": str(e)}).encode(), "application/json"
        except NotFound as e:
            status, body, ctype = 404, json.dumps({"error": str(e)}).encode(), "application/json"
        except HttpError as e:
            status, body, ctype = e.status, json.dumps({"error": e.message}).encode(), "application/json"
        except Exception as e:   # a bug: say so to the caller (500) and in the log; never as data with a 200
            traceback.print_exc()
            status, body, ctype = 500, json.dumps({"error": f"{type(e).__name__}: {e}"}).encode(), "application/json"
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", POLICY)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def get(self, u):
        path = unquote(u.path)
        if path in ROUTES:
            with reading():
                return 200, json.dumps(ROUTES[path](parse_qs(u.query, keep_blank_values=True)), default=str).encode(), "application/json"
        if path in ("/", "/index.html"):
            return 200, (paths.CHECKOUT / "dashboard" / "index.html").read_bytes(), STATIC_TYPES[".html"]
        if path in ("/favicon.svg", "/favicon.ico"):   # browsers ask for /favicon.ico on their own
            return (200, *static_file("favicon.svg"))
        if path.startswith("/static/"):
            return (200, *static_file(path[len("/static/"):]))
        raise NotFound(f"no such path {path}")

    def post(self, u):
        path = unquote(u.path)
        if not path.startswith("/api/queue/"):
            raise NotFound(f"no such path {path}")
        if self.headers.get("X-Evalkit") != "1":
            raise HttpError(403, "missing X-Evalkit header")
        origin = self.headers.get("Origin")
        if origin is not None and urlsplit(origin).netloc != self.headers.get("Host"):
            raise HttpError(403, "a POST from another site")
        if not hmac.compare_digest((self.headers.get(TOKEN_HEADER) or "").encode(), self.token.encode()):
            raise HttpError(401, f"the dashboard token is missing or wrong (it is in {token_file()})")
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise BadRequest("bad Content-Length") from None
        if n < 0:
            raise BadRequest("bad Content-Length")
        if n > MAX_BODY:
            raise HttpError(413, "the body is too large")
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            raise BadRequest("the body is not JSON") from None
        with reading() as c:
            result = queue_api.post(c, path, body, ROOT)
        return 200, json.dumps({"ok": True, "result": result}, default=str).encode(), "application/json"

    def log_message(self, *a):
        pass


def make_server(port):
    """The HTTP server on 127.0.0.1:port (0 = any free port), with the token loaded or created."""
    return ThreadingHTTPServer(("127.0.0.1", port), type("Handler", (H,), {"token": load_token()}))


def serve(port=None):
    """Listen on 127.0.0.1. `evalkit dashboard` calls this."""
    port = site_config.get().dashboard_port if port is None else port
    httpd = make_server(port)
    print(f"evalkit dashboard on http://127.0.0.1:{port} (database {DB}, read-only); POSTs need the token in "
          f"{token_file()}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    serve()
