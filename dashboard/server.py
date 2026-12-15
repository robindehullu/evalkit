"""evalkit dashboard: a web view of data/evalkit.sqlite plus live machine state and the run queue.

  .venv/bin/python dashboard/server.py [--port 8002]
  laptop: ssh -L 8002:127.0.0.1:8002 desktop, then open http://127.0.0.1:8002

Only the Python standard library; the database is opened read-only. Listens on 127.0.0.1 only.
The only writes are run-queue changes (dashboard/queue_api.py, evalkit/runqueue.py)."""
import argparse
import collections
import glob
import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "evalkit.sqlite"
HERE = Path(__file__).resolve().parent


def con():
    """The database, read-only, with config_support as the config yamls say now (views.with_yaml_support)."""
    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=10)
    c.row_factory = sqlite3.Row
    return views.with_yaml_support(c, ROOT)


def rows(sql, args=()):
    with con() as c:
        return [dict(r) for r in c.execute(sql, args)]


# ---------- live machine state ----------
_cpu_prev = {}


def cpu_pct(key=False):
    """CPU use since the previous call with the same key (the sampler and the page each keep their own)."""
    with open("/proc/stat") as f:
        v = [int(x) for x in f.readline().split()[1:]]
    idle, total = v[3] + v[4], sum(v)
    pct, prev = None, _cpu_prev.get(key)
    if prev:
        dt = total - prev[1]
        pct = round(100 * (1 - (idle - prev[0]) / dt), 1) if dt else None
    _cpu_prev[key] = (idle, total)
    return pct


def temps():
    """CPU package, hottest NVMe sensor and hottest RAM stick (DDR5 SPD hub, jc42), in °C, from /sys/class/hwmon."""
    out = {"cpu": None, "ssd": None, "ram": None}
    for h in Path("/sys/class/hwmon").glob("hwmon*"):
        try:
            name = (h / "name").read_text().strip()
            vals = {}
            for t in h.glob("temp*_input"):
                lab = t.with_name(t.name.replace("_input", "_label"))
                vals[lab.read_text().strip() if lab.exists() else t.name] = int(t.read_text()) / 1000
        except OSError:
            continue
        if name == "coretemp":
            out["cpu"] = vals.get("Package id 0", max(vals.values(), default=None))
        elif name == "nvme" and vals:
            out["ssd"] = max(out["ssd"] or 0, *vals.values())
        elif name == "jc42" and vals:
            out["ram"] = max(out["ram"] or 0, *vals.values())
    return out


def machine(light=False):
    out = {"time": time.time()}
    try:
        q = subprocess.run(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,power.draw,"
                            "power.limit,temperature.gpu,clocks.sm,fan.speed", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=5).stdout.strip().splitlines()
        keys = ["name", "util", "mem_used", "mem_total", "power", "power_limit", "temp", "clock", "fan"]
        out["gpus"] = []
        for line in q:
            d = dict(zip(keys, [x.strip() for x in line.split(",")]))
            for k in keys[1:]:
                try:
                    d[k] = float(d[k])
                except ValueError:
                    d[k] = None
            out["gpus"].append(d)
    except (OSError, subprocess.TimeoutExpired):
        out["gpus"] = []
    mem = {}
    for line in open("/proc/meminfo"):
        k, v = line.split(":")
        mem[k] = int(v.split()[0]) // 1024
    out["ram"] = {"used": mem["MemTotal"] - mem["MemAvailable"], "total": mem["MemTotal"]}
    out["cpu"] = cpu_pct(light)
    out["temps"] = temps()
    out["load"] = list(os.getloadavg())
    out["cores"] = os.cpu_count()
    out["swap"] = {"used": mem["SwapTotal"] - mem["SwapFree"], "total": mem["SwapTotal"]}
    if light:
        return out
    out["load"] = os.getloadavg()
    out["disks"] = []
    for p in ("/", "/mnt/nvme"):
        if os.path.exists(p):
            u = shutil.disk_usage(p)
            out["disks"].append({"path": p, "used": u.used / 2**30, "total": u.total / 2**30})
    ps = subprocess.run(["pgrep", "-af", "evalkit run|llama-server|flung_server"], capture_output=True, text=True).stdout
    out["procs"] = [l[:200] for l in ps.splitlines() if "pgrep" not in l]
    logs = sorted(glob.glob(str(ROOT / "data" / "logs" / "queue-item-*.log")), key=os.path.getmtime)  # the run queue's
    if logs:
        lines = Path(logs[-1]).read_text(errors="replace").splitlines()
        out["log"] = {"file": os.path.basename(logs[-1]), "age_s": time.time() - os.path.getmtime(logs[-1]),
                      "steps": [l for l in lines if l.startswith("===")][-20:], "tail": lines[-12:]}
    return out


# ---------- machine history: sampled in the background, kept 7 days in data/dashboard-metrics.jsonl ----------
METRICS = ROOT / "data" / "dashboard-metrics.jsonl"
KEEP_S, EVERY_S = 7 * 86400, 5
HIST = collections.deque()
_hist_lock = threading.Lock()


def _load_history():
    if not METRICS.exists():
        return
    cut = time.time() - KEEP_S
    with open(METRICS) as f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r["t"] >= cut:
                HIST.append(r)
    with open(METRICS, "w") as f:   # rewrite without the expired lines
        f.writelines(json.dumps(r) + "\n" for r in HIST)


def _sampler():
    n = 0
    while True:
        try:
            m = machine(light=True)
            g = (m.get("gpus") or [{}])[0]
            r = {"t": round(m["time"], 1), "util": g.get("util"), "power": g.get("power"), "mem": g.get("mem_used"),
                 "temp": g.get("temp"), "cpu": m.get("cpu"), "ram": m["ram"]["used"],
                 "cpu_t": m["temps"]["cpu"], "ssd_t": m["temps"]["ssd"], "ram_t": m["temps"]["ram"]}
            with _hist_lock:
                HIST.append(r)
                while HIST and HIST[0]["t"] < time.time() - KEEP_S:
                    HIST.popleft()
            with open(METRICS, "a") as f:
                f.write(json.dumps(r) + "\n")
            n += 1
            if n % 17280 == 0:   # once a day: drop expired lines from the file
                with _hist_lock, open(METRICS, "w") as f:
                    f.writelines(json.dumps(x) + "\n" for x in HIST)
        except Exception:
            pass
        time.sleep(EVERY_S)


def _avg(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def history(minutes, points=300):
    """Machine readings averaged over equal time buckets, at most `points` of them."""
    t1 = time.time()
    t0 = t1 - minutes * 60
    with _hist_lock:
        xs = [r for r in HIST if r["t"] >= t0]
    if not xs:
        return {"minutes": minutes, "points": []}
    width = max(EVERY_S, minutes * 60 / points)
    buckets = {}
    for r in xs:
        buckets.setdefault(int((r["t"] - t0) // width), []).append(r)
    out = []
    for k in sorted(buckets):
        b = buckets[k]
        out.append({"t": t0 + (k + .5) * width, **{f: _avg([r.get(f) for r in b]) for f in
                                                    ("util", "power", "mem", "temp", "cpu", "ram", "cpu_t", "ssd_t", "ram_t")},
                    "power_max": max((r.get("power") or 0) for r in b)})
    return {"minutes": minutes, "bucket_s": width, "points": out}


# ---------- database views ----------
# Every number comes from evalkit's views (evalkit/views.py: which answers count, scores, pass, n/a, what is still to
# run); this file only shapes them for the page.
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
        return {"error": f"unknown suite {suite}"}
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
                    "missing": missing.get(r["config"], {}), "graded": r["graded"], "score": r["score"],
                    "pass": r["pass"], "tps": r["tps"], "wall": r["wall"], "tokens": r["tokens"], "vram": r["vram"],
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
    alive = subprocess.run(["pgrep", "-f", "evalkit run"], capture_output=True).returncode == 0
    newest = max((x["run_id"] for x in r if x["status"] == "running"), default=None)
    for x in r:
        if x["status"] == "running":   # one GPU, one run at a time: only the newest unfinished run can be live
            fresh = time.time() - (x["last_sample"] or x["started_at"]) < 4 * 3600
            x["state"] = "running" if alive and fresh and x["run_id"] == newest else "stalled"
        else:
            x["state"] = x["status"]
    return r


LIVE_COLS = ("f.sample_id, f.run_id, f.task_id, f.rep, f.state AS status, f.gen_tokens, f.gen_tps, f.wall_s, f.score,"
             " f.passed, f.started_at, f.gpu_power_avg_w, f.outdated_format AS stale")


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
                         "reused": sum(1 for a in kept if a["run_id"] != r["run_id"] and not a["stale"]),
                         "stale": sum(1 for t in todo if t["outdated_format"]),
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
                                              "score", "passed", "started_at", "gpu_power_avg_w", "stale")} for a in recent]
        r["eta"] = run_eta(r)
    return {"active": act, "explorations": explorations(), "machine": machine()}


def explorations():
    """Exploration studies (evalkit/explore.py) being run now. They are not in fact_run, so live() lists them apart.
    Running = marked running in the database and an `evalkit explore` process exists (not a --report)."""
    out = subprocess.run(["pgrep", "-af", "evalkit explore "], capture_output=True, text=True).stdout.splitlines()
    alive = any("--report" not in l and "pgrep" not in l for l in out)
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
    try:
        with est.connect() as con:
            p = est.plan(r["collection"] or r["suite"], r["config"], con=con, load=False,
                         busy_since=est.busy_since(con, r["config"]))
    except Exception as e:   # an estimate is a nicety: never break the live view for it
        return {"error": str(e)}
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
    return {"items": list(items.values()), "coverage": cov, "suites": suites_list(leaves_only=True),
            "configs": {r["config"]: {**info.get(r["config"], {}), "tps": r["tps"],
                                      "missing": missing.get(r["config"], {})}
                        for r in rows("SELECT config, tps FROM benchmark_config")}}


def labels():
    """config name -> how it is shown (its model variant, configs.display_name) and its status, for every page."""
    return {r["name"]: {"label": r["label"] or r["name"], "status": r["status"]}
            for r in rows("SELECT name, label, status FROM config")}


ROUTES = {"/api/history": lambda q: history(float(q.get("minutes", ["10"])[0])), "/api/overall": lambda q: overall(),"/api/live": lambda q: live(), "/api/usage": lambda q: usage(), "/api/runs": lambda q: runs(),
          "/api/suites": lambda q: suites_list(),
          "/api/labels": lambda q: labels(),
          "/api/queue": lambda q: queue_api.queue(),
          "/api/queue/preview": lambda q: queue_api.preview(q.get("suite", [""])[0], q.get("config", [""])[0]),
          "/api/leaderboard": lambda q: leaderboard(q.get("suite", ["core-skills"])[0])}


import queue_api  # noqa: E402  (run management)
from evalkit import estimate as est  # noqa: E402  (time estimates; queue_api puts evalkit on sys.path)
from evalkit import views  # noqa: E402


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        u = urlparse(self.path)
        if not u.path.startswith("/api/queue/") or self.headers.get("X-Evalkit") != "1":
            self.send_error(403)
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            res = {"ok": True, "result": queue_api.post(u.path, json.loads(self.rfile.read(n) or b"{}"))}
        except Exception as e:
            res = {"error": f"{type(e).__name__}: {e}"}
        body = json.dumps(res, default=str).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        try:
            if u.path in ROUTES:
                body, ctype = json.dumps(ROUTES[u.path](parse_qs(u.query)), default=str).encode(), "application/json"
            elif u.path in ("/", "/index.html"):
                body, ctype = (HERE / "index.html").read_bytes(), "text/html; charset=utf-8"
            elif u.path in ("/queue.js", "/icons.js"):
                body, ctype = (HERE / u.path[1:]).read_bytes(), "text/javascript; charset=utf-8"
            elif u.path in ("/favicon.svg", "/favicon.ico"):  # browsers ask for /favicon.ico on their own
                body, ctype = (HERE / "favicon.svg").read_bytes(), "image/svg+xml"
            else:
                self.send_error(404)
                return
        except Exception as e:  # show errors in the page instead of a dead connection
            body, ctype = json.dumps({"error": f"{type(e).__name__}: {e}"}).encode(), "application/json"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8002)
    a = p.parse_args()
    _load_history()
    threading.Thread(target=_sampler, daemon=True).start()
    print(f"evalkit dashboard on http://127.0.0.1:{a.port} (database {DB}, read-only)", flush=True)
    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()
