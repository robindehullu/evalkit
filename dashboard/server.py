"""evalkit dashboard: a web view of data/evalkit.sqlite plus live machine state and the run queue.

  .venv/bin/python dashboard/server.py [--port 8002]
  laptop: ssh -L 8002:127.0.0.1:8002 desktop, then open http://127.0.0.1:8002

Only the Python standard library; the database is opened read-only. Listens on 127.0.0.1 only and answers only
requests addressed to a local host name. Every number comes from evalkit's views (evalkit/views.py), its estimate
and its queue; this file only picks the rows and shapes them for the page. The only writes are run-queue changes
(dashboard/queue_api.py, evalkit/runqueue.py), and every POST needs the token in data/dashboard-token (created on first
start, mode 0600; read it on this machine and paste it into the page once).

Errors are HTTP status codes with {"error": message}: 400 a bad request, 401/403 not allowed, 404 not found, 500 a bug
(its traceback goes to the server log)."""
import argparse
import contextlib
import hmac
import json
import os
import secrets
import sqlite3
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))   # the evalkit package of this checkout
from evalkit import paths  # noqa: E402

ROOT = paths.root()
DB = paths.db_path()
METRICS = ROOT / "data" / "dashboard-metrics.jsonl"
STATIC = HERE / "static"

import machine as host  # noqa: E402  (this machine: GPU, CPU, memory, disks)
import queue_api  # noqa: E402  (run management)
from errors import BadRequest, HttpError, NotFound, is_busy  # noqa: E402
from evalkit import estimate as est  # noqa: E402  (time estimates)
from evalkit import views  # noqa: E402

HISTORY = None   # host.History, set when the server starts: the machine readings of the last 7 days


# ---------- the database, read-only: one connection per request ----------
_local = threading.local()


def con():
    """The database, read-only, with config_support as the config yamls say now (views.with_yaml_support)."""
    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=10)
    c.row_factory = sqlite3.Row
    return views.with_yaml_support(c, ROOT)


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


def machine(light=False):
    return host.snapshot(ROOT, light)


def history(minutes):
    return HISTORY.points(minutes) if HISTORY else {"minutes": minutes, "points": []}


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


def leaderboard(suite):
    info = scope_info(suite)
    if not info:
        raise NotFound(f"unknown suite {suite}")
    tids = [r["task_id"] for r in rows("SELECT DISTINCT task_id FROM scope_slot WHERE scope = ? ORDER BY task_id",
                                       (suite,))]
    na = {}   # config -> {task: why it cannot take it}, for every config that could be on a leaderboard
    for r in rows(f"SELECT config, task_id, na FROM config_task_na WHERE task_id IN ({place(tids)})"
                  " ORDER BY config, task_id", tids):
        na.setdefault(r["config"], {})[r["task_id"]] = r["na"]
    missing = {}
    for r in rows("SELECT config, kind, why FROM config_na_kind"):
        missing.setdefault(r["config"], {})[r["kind"]] = r["why"]
    desc = {r["config"]: r for r in rows("SELECT * FROM dim_config")}
    out = []
    for r in rows("SELECT * FROM leaderboard WHERE scope = ?", (suite,)):
        ci = desc.get(r["config"], {})
        out.append({"config": r["config"], "label": ci.get("config_label") or r["config"],
                    "status": ci.get("config_status"), "model": ci.get("model"), "developer": ci.get("developer"),
                    "quant": ci.get("quant"), "engine": ci.get("engine"), "imported": r["imported"],
                    "imported_answers": r["imported_answers"], "answers": r["answers"], "expected": r["expected"],
                    "out_of_date": r["out_of_date"], "missing": missing.get(r["config"], {}), "graded": r["graded"], "score": r["score"],
                    "pass": r["pass"], "tps": r["tps"], "wall": r["wall"], "tokens": r["tokens"], "vram": r["vram"],
                    "vram_gib": None if r["vram"] is None else r["vram"] / host.MIB,
                    "energy_j": r["energy_j"], "last": r["last"]})
    out.sort(key=lambda r: (r["score"] is None, -(r["score"] or 0)))
    cat_rows = rows("SELECT config, key, score FROM leaderboard_category WHERE scope = ?", (suite,))
    heat = {}
    for r in cat_rows:
        if r["score"] is not None:
            heat.setdefault(r["config"], {})[r["key"]] = r["score"]
    by = {}
    for r in rows("SELECT config, key, score FROM leaderboard_task WHERE scope = ? AND score IS NOT NULL", (suite,)):
        by.setdefault(r["key"], {})[r["config"]] = r["score"]
    hardest = [{"task_id": r["task_id"], "mean": r["mean"], "by": by.get(r["task_id"], {})}
               for r in rows("SELECT task_id, mean FROM leaderboard_task_mean WHERE scope = ? ORDER BY mean, task_id",
                             (suite,))]
    return {"suite": suite, "suite_version": info["version"], "reps": info["reps"], "n_tasks": len(tids),
            "rows": out, "categories": sorted({r["key"] for r in cat_rows if r["key"]}), "heat": heat,
            "tasks": hardest, "na": na,
            "task_categories": {r["id"]: r["category"] for r in rows("SELECT id, category FROM task")}}


def suites_list(leaves_only=False):
    members = {}
    for r in rows("SELECT scope, suite FROM dim_scope_member WHERE kind = 'collection' ORDER BY scope, position"):
        members.setdefault(r["scope"], []).append(r["suite"])
    n_tasks = {r["scope"]: r["n"] for r in rows("SELECT scope, COUNT(DISTINCT task_id) AS n FROM scope_slot"
                                                " GROUP BY scope")}
    out = []
    for r in rows("SELECT s.name, s.description, s.kind, sv.reps FROM suite s"
                  " LEFT JOIN suite_version sv ON sv.id = s.current_version_id ORDER BY s.name"):
        if not (ROOT / "suites" / f"{r['name']}.yaml").exists():
            continue   # suite file removed or renamed
        kind = r.pop("kind")
        if kind == "collection":
            if leaves_only:
                continue
            r["collection"] = members.get(r["name"], [])
        elif r["name"] not in n_tasks:
            continue
        r["n_tasks"] = n_tasks.get(r["name"], 0)
        out.append(r)
    return out


def runs(limit=200):
    r = rows("SELECT * FROM fact_run ORDER BY started_at DESC LIMIT ?", (limit,))
    alive = host.run_alive()
    newest = max((x["run_id"] for x in r if x["status"] == "running"), default=None)
    for x in r:
        if x["status"] == "running":   # one GPU, one run at a time: only the newest unfinished run can be live
            fresh = time.time() - (x["last_sample"] or x["started_at"]) < 4 * 3600
            x["state"] = "running" if alive and fresh and x["run_id"] == newest else "stalled"
        else:
            x["state"] = x["status"]
    return r


LIVE_COLS = ("f.sample_id, f.run_id, f.task_id, f.rep, f.state AS status, f.gen_tokens, f.gen_tps, f.wall_s, f.score,"
             " f.passed, f.started_at, f.gpu_power_avg_w, (f.outdated_config OR f.outdated_format) AS out_of_date")


def live():
    act = [r for r in runs(30) if r["state"] == "running"]
    for r in act:
        sv = r["suite_version_id"]
        # a resumed run reuses the answers earlier runs left: show them as if it were one continuous run. kept: the
        # answers of this exact setup that count in its suite version (an out-of-date answer format still counts
        # until this run replaces it); own: this run's answers, its errors too
        slot = ("FROM fact_answer f JOIN suite_version_slot sl ON sl.suite_version_id = ? AND sl.task_version_id ="
                " f.task_version_id AND sl.params_hash = f.params_hash AND sl.rep = f.rep")
        kept = rows(f"SELECT {LIVE_COLS} {slot} WHERE f.config_version_id = ? AND f.counts",
                    (sv, r["config_version_id"]))
        own = rows(f"SELECT {LIVE_COLS} FROM fact_answer f WHERE f.run_id = ?", (r["run_id"],))
        seen = {a["sample_id"] for a in kept}
        allx = kept + [a for a in own if a["sample_id"] not in seen]
        allx.sort(key=lambda a: a["started_at"] or 0, reverse=True)
        # what is still to run, in the runner's order (all tasks of rep 1 first); an answer that failed in this run
        # is not retried in it
        todo = rows("SELECT t.task_id, t.rep, t.outdated_format, EXISTS (SELECT 1 FROM answer_state a"
                    " WHERE a.run_id = ? AND a.task_version_id = t.task_version_id AND a.rep = t.rep"
                    " AND a.status = 'error') AS failed, EXISTS (SELECT 1 FROM answer_state a"
                    " WHERE a.config_version_id = ? AND a.task_version_id = t.task_version_id"
                    " AND a.params_hash = t.params_hash AND a.rep = t.rep AND a.valid) AS answered"
                    " FROM to_run t WHERE t.suite_version_id = ? AND t.config = ? ORDER BY t.rep, t.task_id",
                    (r["run_id"], r["config_version_id"], sv, r["config"]))
        prog = rows("SELECT (SELECT COUNT(*) FROM suite_version_slot sl WHERE sl.suite_version_id = ? AND NOT EXISTS"
                    " (SELECT 1 FROM config_task_na n WHERE n.config = ? AND n.task_id = sl.task_id)) AS total,"
                    " (SELECT AVG(f.score) " + slot + " WHERE f.config_version_id = ? AND f.counts) AS score",
                    (sv, r["config"], sv, r["config_version_id"]))[0]
        done = prog["total"] - len(todo)
        r["progress"] = {"done": done, "total": prog["total"],
                         "reused": sum(1 for a in kept if a["run_id"] != r["run_id"] and not a["out_of_date"]),
                         "out_of_date": sum(1 for t in todo if t["outdated_format"]),
                         "score": prog["score"], "last": allx[0]["started_at"] if allx else None}
        # the newest tasks with all their reps, so the dashboard can compare them side by side
        tasks = {}
        for a in allx:
            tasks.setdefault(a["task_id"], []).append(a)
        nxt = next(((t["rep"], t["task_id"]) for t in todo if not t["failed"]), None)
        for t in todo:   # reps still to run get an empty row, so every task shows all its reps
            if not t["failed"] and not t["answered"]:
                tasks.setdefault(t["task_id"], []).append(
                    {"task_id": t["task_id"], "rep": t["rep"], "run_id": r["run_id"],
                     "status": "running" if (t["rep"], t["task_id"]) == nxt else "pending"})
        order = list(tasks)
        if nxt:   # the task being worked on goes on top, also when none of its reps has an answer yet
            order.sort(key=lambda t: t != nxt[1])
        recent = []
        for t in order:
            if len(recent) >= 15:
                break
            if any(a["status"] != "pending" for a in tasks[t]):   # not the tasks that have not started
                recent += sorted(tasks[t], key=lambda a: a["rep"])
        r["recent"] = [{k: a.get(k) for k in ("run_id", "task_id", "rep", "status", "gen_tokens", "gen_tps", "wall_s",
                                              "score", "passed", "started_at", "gpu_power_avg_w", "out_of_date")} for a in recent]
        r["eta"] = run_eta(r)
    return {"active": act, "explorations": explorations(), "machine": machine()}


def explorations():
    """Exploration studies (evalkit/explore.py) being run now. They are not in fact_run, so live() lists them apart.
    Running = marked running in the database and an `evalkit explore` process exists (not a --report)."""
    alive = host.explore_alive()
    res = []
    for r in rows("SELECT id, study, rounds, notes, started_at FROM explore_run WHERE status='running'"
                  " ORDER BY id DESC LIMIT 3"):
        c = rows("SELECT COUNT(*) AS n, SUM(out_after_round IS NOT NULL) AS out FROM explore_candidate"
                 " WHERE explore_run_id=?", (r["id"],))[0]
        done = rows("SELECT COUNT(*) AS n FROM (SELECT DISTINCT m.candidate_id, m.round FROM explore_measure m"
                    " JOIN explore_candidate c ON c.id = m.candidate_id WHERE c.explore_run_id=? AND m.probe='end')",
                    (r["id"],))[0]["n"]
        last = rows("SELECT c.grp, c.name, m.round, m.probe, m.started_at, m.gen_tps FROM explore_measure m"
                    " JOIN explore_candidate c ON c.id = m.candidate_id WHERE c.explore_run_id=?"
                    " ORDER BY m.started_at DESC LIMIT 1", (r["id"],))
        last = last[0] if last else None
        fresh = time.time() - ((last or {}).get("started_at") or r["started_at"]) < 4 * 3600
        if not (alive and fresh):
            continue
        r.update(candidates=c["n"], dropped=c["out"] or 0, starts_done=done,
                 starts_total=c["n"] * (r["rounds"] or 1), last=last)
        res.append(r)
    return res


def run_eta(r):
    """Time left for a running run, per question (evalkit/estimate.py): this suite, and the whole collection."""
    with reading() as c:
        try:
            p = est.plan(r["collection"] or r["suite"], r["config"], con=c, load=False,
                         busy_since=est.busy_since(c, r["config"]))
        except sqlite3.OperationalError as e:
            if not is_busy(e):
                raise
            return None   # the database is busy: the run card shows without a time left
    part = next((x for x in p["parts"] if x["suite"] == r["suite"]), None)
    return {"suite_s": part and part["eta_s"], "suite_left": part and part["to_run"], "total_s": p["eta_s"],
            "total_left": p["to_run"], "basis": p["basis"]}


def usage():
    """answers: replies the servers gave (status ok, imported ones too); errors: requests that failed. wall_hours: the
    sum of answer wall times (imported answers have none), not GPU-busy time."""
    day = rows("SELECT day, SUM(status = 'ok') AS answers, SUM(status = 'error') AS errors, SUM(gen_tokens) AS gen_tokens,"
               " SUM(prompt_tokens) AS prompt_tokens, SUM(wall_s)/3600.0 AS wall_hours, SUM(gpu_energy_j)/3.6e6 AS kwh,"
               " SUM(imported AND status = 'ok') AS imported FROM fact_answer GROUP BY day ORDER BY day")
    tot = rows("SELECT SUM(status = 'ok') AS answers, SUM(status = 'error') AS errors, SUM(gen_tokens) AS gen_tokens,"
               " SUM(prompt_tokens) AS prompt_tokens, SUM(wall_s)/3600.0 AS wall_hours, SUM(gpu_energy_j)/3.6e6 AS kwh,"
               " COUNT(DISTINCT config) AS configs, COUNT(DISTINCT task_id) AS tasks,"
               " SUM(imported AND status = 'ok') AS imported FROM fact_answer")[0]
    tot["runs"] = rows("SELECT COUNT(*) n FROM run")[0]["n"]
    tot["grades"] = rows("SELECT COUNT(*) n FROM grade")[0]["n"]
    graders = rows("SELECT grader, COUNT(*) AS n FROM grade GROUP BY grader ORDER BY n DESC")
    per_config = rows("SELECT config, COUNT(*) AS answers, SUM(gen_tokens) AS gen_tokens, SUM(wall_s)/3600.0 AS hours,"
                      " AVG(gen_tps) AS tps FROM fact_answer WHERE status='ok' GROUP BY config ORDER BY hours DESC")
    waiting = rows("SELECT COUNT(*) n FROM fact_answer WHERE valid AND grading = 'awaiting_judge'")[0]["n"]
    return {"days": day, "total": tot, "graders": graders, "per_config": per_config, "judge_waiting": waiting}


def overall():
    """Every gradable benchmark item (task x generation settings, from every suite) with each config's mean score and
    which reps it has graded. Items no config has answered yet are listed too (no scores), so counts on the page run
    against whole suites. The page picks suites and configs and compares them on the items they all have."""
    na = {}
    for r in rows("SELECT config, task_id, na FROM config_task_na ORDER BY config"):
        na.setdefault(r["task_id"], {})[r["config"]] = r["na"]
    items = {}
    for r in rows("SELECT * FROM benchmark_item ORDER BY suite, task_id"):
        key = f"{r['task_id']}@{r['params_hash']}"
        it = items.setdefault(key, {"key": key, "task_id": r["task_id"], "category": r["category"], "suites": [],
                                    "reps": {}, "kinds": [k for k in ("vision", "long_context") if r[f"needs_{k}"
                                                          if k == "vision" else k]],
                                    "na": na.get(r["task_id"], {}), "scores": {}, "graded": {}, "wall": {},
                                    "tokens": {}})
        it["suites"].append(r["suite"])
        it["reps"][r["suite"]] = r["reps"]
    for r in rows("SELECT * FROM benchmark_score"):
        it = items[f"{r['task_id']}@{r['params_hash']}"]
        it["scores"][r["config"]] = r["score"]
        it["graded"][r["config"]] = json.loads(r["reps"])
        it["wall"][r["config"]] = r["wall"]
        it["tokens"][r["config"]] = r["tokens"]
    cov = {}   # share of the answers (questions x reps) a config can give in a suite that are graded
    for r in rows("SELECT * FROM benchmark_coverage"):
        if not r["askable"]:
            cov.setdefault(r["config"], {})[r["suite"]] = "na"   # it can take none of this suite's questions
        elif r["graded"]:
            cov.setdefault(r["config"], {})[r["suite"]] = r["graded"] / r["askable"]
    missing = {}
    for r in rows("SELECT config, kind, why FROM config_na_kind"):
        missing.setdefault(r["config"], {})[r["kind"]] = r["why"]
    # a config can have several versions (imported answers, older setups): imported only when every version is
    info = {r["config"]: r for r in rows("SELECT config, MAX(model) AS model, MAX(developer) AS developer,"
                                         " MAX(quant) AS quant, MIN(COALESCE(imported, 0)) AS imported,"
                                         " MAX(COALESCE(imported, 0)) AS has_imported, MAX(config_status) AS status,"
                                         " MAX(config_label) AS label FROM dim_config_version GROUP BY config")}
    old = {}   # config -> suite -> answers made with an older task, config or answer format (the leaderboard view)
    for r in rows("SELECT config, scope, out_of_date FROM leaderboard WHERE out_of_date > 0 AND scope IN"
                  " (SELECT suite FROM benchmark_item)"):
        old.setdefault(r["config"], {})[r["scope"]] = r["out_of_date"]
    return {"items": list(items.values()), "coverage": cov, "suites": suites_list(leaves_only=True),
            "configs": {r["config"]: {**info.get(r["config"], {}), "tps": r["tps"],
                                      "missing": missing.get(r["config"], {}), "out_of_date": old.get(r["config"], {})}
                        for r in rows("SELECT config, tps FROM benchmark_config")}}


def labels():
    """config name -> how it is shown (its model variant, configs.display_name) and its status, for every page."""
    return {r["name"]: {"label": r["label"] or r["name"], "status": r["status"]}
            for r in rows("SELECT name, label, status FROM config")}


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


def text(q, name):
    v = q.get(name, [""])[0]
    if not v:
        raise BadRequest(f"{name} is needed")
    return v


ROUTES = {"/api/history": lambda q: history(number(q, "minutes", 0, 7 * 24 * 60)),
          "/api/overall": lambda q: overall(), "/api/live": lambda q: live(), "/api/usage": lambda q: usage(),
          "/api/runs": lambda q: runs(), "/api/suites": lambda q: suites_list(), "/api/labels": lambda q: labels(),
          "/api/queue": lambda q: queue_api.queue(request_con(), queue_api.fingerprint(ROOT, DB), ROOT),
          "/api/queue/preview": lambda q: queue_api.preview(request_con(), q.get("suite", [""])[0],
                                                             q.get("config", [""])[0], ROOT),
          "/api/leaderboard": lambda q: leaderboard(text(q, "suite"))}
STATIC_TYPES = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                ".svg": "image/svg+xml", ".html": "text/html; charset=utf-8"}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
TOKEN_HEADER = "X-Evalkit-Token"
MAX_BODY = 1 << 20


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
        self.end_headers()
        self.wfile.write(body)

    def get(self, u):
        path = unquote(u.path)
        if path in ROUTES:
            with reading():
                return 200, json.dumps(ROUTES[path](parse_qs(u.query)), default=str).encode(), "application/json"
        if path in ("/", "/index.html"):
            return 200, (HERE / "index.html").read_bytes(), STATIC_TYPES[".html"]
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


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8002)
    a = p.parse_args()
    HISTORY = host.History(METRICS)
    HISTORY.load()
    threading.Thread(target=HISTORY.run, args=(ROOT,), daemon=True).start()
    httpd = make_server(a.port)
    print(f"evalkit dashboard on http://127.0.0.1:{a.port} (database {DB}, read-only); POSTs need the token in "
          f"{token_file()}", flush=True)
    httpd.serve_forever()
