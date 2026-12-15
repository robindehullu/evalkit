"""evalkit dashboard: a web view of data/evalkit.sqlite plus live machine state and the run queue.

  .venv/bin/python dashboard/server.py [--port 8002]
  laptop: ssh -L 8002:127.0.0.1:8002 desktop, then open http://127.0.0.1:8002

Only the Python standard library; the database is opened read-only. Listens on 127.0.0.1 only.
The only writes are run-queue changes (dashboard/queue_api.py, evalkit/runqueue.py)."""
import argparse
import glob
import json
import os
import shutil
import sqlite3
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "evalkit.sqlite"
HERE = Path(__file__).resolve().parent


def con():
    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=10)
    c.row_factory = sqlite3.Row
    return c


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
import collections
import threading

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


def history(minutes, points=300):
    """Averages over equal time buckets, at most `points` of them."""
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
        out.append({"t": t0 + (k + .5) * width, **{f: mean([r.get(f) for r in b]) for f in
                                                    ("util", "power", "mem", "temp", "cpu", "ram", "cpu_t", "ssd_t", "ram_t")},
                    "power_max": max((r.get("power") or 0) for r in b)})
    return {"minutes": minutes, "bucket_s": width, "points": out}


# ---------- database views ----------
def suite_set(suite):
    s = rows("SELECT sv.* FROM suite s JOIN suite_version sv ON sv.id = s.current_version_id WHERE s.name=?", (suite,))
    if not s:
        return None, []
    tids = [r["task_id"] for r in rows("SELECT tv.task_id FROM suite_version_task st JOIN task_version tv"
                                        " ON tv.id = st.task_version_id WHERE st.suite_version_id=?", (s[0]["id"],))]
    return s[0], tids


def collections():
    """suites/*.yaml with `collection: [...]`: bundles of suites that each keep their own settings."""
    import yaml
    out = {}
    for f in (ROOT / "suites").glob("*.yaml"):
        d = yaml.safe_load(f.read_text()) or {}
        if d.get("collection"):
            out[f.stem] = {"members": d["collection"], "description": d.get("description")}
    return out


def leaf_suites(name, cols=None, _seen=()):
    cols = cols if cols is not None else collections()
    if name not in cols:
        return [name]
    if name in _seen:
        return []
    return [x for m in cols[name]["members"] for x in leaf_suites(m, cols, _seen + (name,))]


def suite_answers(suite, extra_cols=""):
    cols = collections()
    if suite in cols:   # a collection: its member suites' answers together, each with its own settings
        svs, tids, ans = [], [], []
        for m in dict.fromkeys(leaf_suites(suite, cols)):
            sv, t, a = suite_answers(m, extra_cols)
            if sv:
                svs.append(sv)
                tids += [(x, sv["reps"]) for x in t]
                ans += a
        if not svs:
            return None, [], []
        return {"version": "collection", "reps": None, "expected": sum(r for _, r in tids)}, [x for x, _ in tids], ans
    sv, tids = suite_set(suite)
    if not sv:
        return sv, tids, []
    q = (f"SELECT f.config_id, f.config_version_id, f.config, f.task_id, f.category, f.rep, f.score, f.passed, f.gen_tps, f.gen_tokens,"
         f" f.vram_peak_mib, f.gpu_energy_j, f.wall_s, f.started_at, f.finish_reason, f.imported {extra_cols}"
         f" FROM fact_answer f JOIN task_version tv ON tv.id = f.task_version_id"
         # is_newest: a config holding imported answers and new ones for the same question counts the newest only
         f" WHERE f.status='ok' AND f.is_newest=1 AND f.params_hash=? AND f.rep<=? AND tv.is_current=1"
         f" AND f.task_id IN ({','.join('?' * len(tids))})")
    return sv, tids, rows(q, [sv["params_hash"], sv["reps"], *tids])


def support():
    """What each config can take (evalkit/support.py): questions it cannot are n/a, not a score."""
    with con() as c:
        return Support(c, ROOT)


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def leaderboard(suite):
    sv, tids, ans = suite_answers(suite)
    if not sv:
        return {"error": f"unknown suite {suite}"}
    info = {r["config_version_id"]: r for r in rows("SELECT * FROM dim_config_version")}
    sup = support()
    ans = [a for a in ans if not sup.why_not(a["config"], a["task_id"])]   # n/a: never part of a score
    cols = collections()
    asked = [(t, s["reps"]) for m in dict.fromkeys(leaf_suites(suite, cols)) for s, ts in [suite_set(m)] if s for t in ts]
    na = {}   # config -> {task: why it cannot take it}, for every config that could be on a leaderboard
    for c in sup.configs:
        d = {t: w for t in dict.fromkeys(tids) if (w := sup.why_not(c, t))}
        if d:
            na[c] = d
    by = {}
    for a in ans:
        by.setdefault(a["config"], []).append(a)
    out = []
    for name, xs in by.items():
        # describe the config by a version of its own (not imported) when it has one
        ci = next((info[x["config_version_id"]] for x in xs if not x["imported"] and x["config_version_id"] in info),
                  info.get(xs[0]["config_version_id"], {}))
        graded = [x for x in xs if x["score"] is not None]
        out.append({"config": name, "label": ci.get("config_label") or name, "status": ci.get("config_status"), "model": ci.get("model"), "developer": ci.get("developer"), "quant": ci.get("quant"),
                    "engine": ci.get("engine"), "imported": int(all(x["imported"] for x in xs)),
                    "imported_answers": sum(1 for x in xs if x["imported"]), "answers": len(xs),
                    "expected": sum(r for t, r in asked if t not in na.get(name, {})), "missing": sup.missing(name),
                    "graded": len(graded), "score": mean([x["score"] for x in graded]),
                    "pass": mean([float(x["passed"]) for x in graded if x["passed"] is not None]),
                    "tps": mean([x["gen_tps"] for x in xs]), "wall": mean([x["wall_s"] for x in xs]), "tokens": mean([x["gen_tokens"] for x in xs]),
                    "vram": max([x["vram_peak_mib"] or 0 for x in xs]) or None,
                    "energy_j": mean([x["gpu_energy_j"] for x in xs]),
                    "last": max(x["started_at"] for x in xs)})
    out.sort(key=lambda r: (r["score"] is None, -(r["score"] or 0)))
    cats = sorted({a["category"] for a in ans if a["category"]})
    heat = {}
    for a in ans:
        if a["score"] is not None:
            heat.setdefault(a["config"], {}).setdefault(a["category"], []).append(a["score"])
    heat = {c: {k: mean(v) for k, v in d.items()} for c, d in heat.items()}
    tasks_ = {}
    for a in ans:
        if a["score"] is not None:
            tasks_.setdefault(a["task_id"], {}).setdefault(a["config"], []).append(a["score"])
    hardest = sorted(({"task_id": t, "mean": mean([mean(v) for v in d.values()]),
                       "by": {c: mean(v) for c, v in d.items()}} for t, d in tasks_.items()), key=lambda r: r["mean"])
    return {"suite": suite, "suite_version": sv["version"], "reps": sv["reps"], "n_tasks": len(tids),
            "rows": out, "categories": cats, "heat": heat, "tasks": hardest, "na": na,
            "task_categories": {r["id"]: r["category"] for r in rows("SELECT id, category FROM task")}}


def suites_list(leaves_only=False):
    cols = collections()
    out = []
    for r in rows("SELECT s.name, s.description, sv.n_tasks, sv.reps FROM suite s"
                  " LEFT JOIN suite_version sv ON sv.id = s.current_version_id ORDER BY s.name"):
        if not (ROOT / "suites" / f"{r['name']}.yaml").exists():
            continue   # suite file removed or renamed
        if r["name"] in cols:
            if leaves_only:
                continue
            leaves = list(dict.fromkeys(leaf_suites(r["name"], cols)))
            r.update(collection=leaves, n_tasks=sum((x["n_tasks"] or 0) for x in rows(
                "SELECT sv.n_tasks FROM suite s JOIN suite_version sv ON sv.id = s.current_version_id"
                f" WHERE s.name IN ({','.join('?' * len(leaves))})", leaves)))
        elif r["n_tasks"] is None:
            continue
        out.append(r)
    return out


def runs(limit=200):
    r = rows("SELECT fr.*, (SELECT AVG(pg.score) FROM sample s JOIN v_primary_grade pg ON pg.sample_id = s.id"
             " WHERE s.run_id = fr.run_id) AS score, (SELECT MAX(started_at) FROM sample WHERE run_id = fr.run_id)"
             " AS last_sample, (SELECT COUNT(*) FROM config_version v WHERE v.config_id = fr.config_id) AS config_versions"
             " FROM fact_run fr ORDER BY fr.started_at DESC LIMIT ?", (limit,))
    alive = subprocess.run(["pgrep", "-f", "evalkit run"], capture_output=True).returncode == 0
    newest = max((x["run_id"] for x in r if x["status"] == "running"), default=None)
    for x in r:
        if x["status"] == "running":   # one GPU, one run at a time: only the newest unfinished run can be live
            fresh = time.time() - (x["last_sample"] or x["started_at"]) < 4 * 3600
            x["state"] = "running" if alive and fresh and x["run_id"] == newest else "stalled"
        else:
            x["state"] = x["status"]
    return r


def live():
    act = [r for r in runs(30) if r["state"] == "running"]
    for r in act:
        sv, tids, ans = suite_answers(r["suite"], ", f.sample_id, f.run_id, f.status, f.gpu_power_avg_w, f.structured")
        # a resumed run reuses the answers earlier runs left: show them as if it were one continuous run
        kept = [a for a in ans if a["config_version_id"] == r["config_version_id"]]   # answers of this exact setup
        own = rows("SELECT sample_id, run_id, task_id, rep, status, gen_tokens, gen_tps, wall_s, score, passed,"
                   " started_at, gpu_power_avg_w, structured FROM fact_answer WHERE run_id=?", (r["run_id"],))
        seen = {a["sample_id"] for a in kept}
        allx = kept + [a for a in own if a["sample_id"] not in seen]   # this run's errors too, as before
        allx.sort(key=lambda a: a["started_at"] or 0, reverse=True)
        graded = [a["score"] for a in kept if a["score"] is not None]
        # a stale answer (answer format now enforced, evalkit/structured.py) still counts in scores until replaced,
        # but it is not done: this run regenerates it (runner.run puts it in todo), the old row becomes 'superseded'
        for a in allx:
            a["stale"] = a.get("structured") == "stale"
        n_stale = sum(1 for a in kept if a["stale"])
        spec = rows("SELECT suite_spec, params_hash FROM run WHERE id=?", (r["run_id"],))[0]
        suite = json.loads(spec["suite_spec"])
        skipped = suite.get("skipped") or {}   # questions the config cannot take: the runner did not ask them
        r["progress"] = {"done": len(kept) - n_stale, "total": (sv.get("expected") or sum(t not in skipped for t in tids) * sv["reps"]) if sv else 0,
                         "reused": sum(1 for a in kept if a["run_id"] != r["run_id"] and not a["stale"]),
                         "stale": n_stale,
                         "score": mean(graded), "last": allx[0]["started_at"] if allx else None}
        # the newest tasks with all their reps, so the dashboard can compare them side by side
        tasks = {}
        for a in allx:
            tasks.setdefault(a["task_id"], []).append(a)
        # reps still to run get an empty row, so every task shows all its reps. Same "done" rule and order as
        # runner.run: all tasks of rep 1 first, a stale answer is redone, an error is not retried in this run
        have = rows("SELECT tv.task_id, s.rep, s.status, s.structured, s.run_id FROM sample s"
                    " JOIN task_version tv ON tv.id = s.task_version_id"
                    " WHERE tv.is_current=1 AND s.config_version_id=? AND s.params_hash=?",
                    (r["config_version_id"], spec["params_hash"]))
        ok = {(a["task_id"], a["rep"]) for a in have if a["status"] == "ok"}
        fresh = {(a["task_id"], a["rep"]) for a in have if a["status"] == "ok" and a["structured"] != "stale"}
        failed = {(a["task_id"], a["rep"]) for a in have if a["run_id"] == r["run_id"] and a["status"] != "ok"}
        every = [(rep, t) for rep in range(1, suite["reps"] + 1) for t in suite["task_ids"] if t not in skipped]
        nxt = min((k for k in every if (k[1], k[0]) not in fresh | failed), default=None)
        for rep, t in every:
            if (t, rep) not in ok | failed:
                tasks.setdefault(t, []).append({"task_id": t, "rep": rep, "run_id": r["run_id"],
                                                "status": "running" if (rep, t) == nxt else "pending"})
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
    day = rows("SELECT day, COUNT(*) AS answers, SUM(status='ok') AS ok, SUM(gen_tokens) AS gen_tokens,"
               " SUM(prompt_tokens) AS prompt_tokens, SUM(wall_s)/3600.0 AS gpu_hours, SUM(gpu_energy_j)/3.6e6 AS kwh,"
               " SUM(imported) AS imported FROM fact_answer GROUP BY day ORDER BY day")
    tot = rows("SELECT COUNT(*) AS answers, SUM(gen_tokens) AS gen_tokens, SUM(prompt_tokens) AS prompt_tokens,"
               " SUM(wall_s)/3600.0 AS gpu_hours, SUM(gpu_energy_j)/3.6e6 AS kwh, COUNT(DISTINCT config) AS configs,"
               " COUNT(DISTINCT task_id) AS tasks, SUM(imported) AS imported FROM fact_answer")[0]
    tot["runs"] = rows("SELECT COUNT(*) n FROM run")[0]["n"]
    tot["grades"] = rows("SELECT COUNT(*) n FROM grade")[0]["n"]
    graders = rows("SELECT grader, COUNT(*) AS n FROM grade GROUP BY grader ORDER BY n DESC")
    per_config = rows("SELECT config, COUNT(*) AS answers, SUM(gen_tokens) AS gen_tokens, SUM(wall_s)/3600.0 AS hours,"
                      " AVG(gen_tps) AS tps FROM fact_answer WHERE status='ok' GROUP BY config ORDER BY hours DESC")
    waiting = rows("SELECT COUNT(*) n FROM sample s JOIN task_version tv ON tv.id = s.task_version_id"
                   " WHERE s.status='ok' AND tv.spec LIKE '%\"judge\"%' AND COALESCE(json_extract(s.params, '$.grade'), 1) != 0"
                   " AND NOT EXISTS (SELECT 1 FROM grade g"
                   " WHERE g.sample_id = s.id AND g.grader='judge')")[0]["n"]
    return {"days": day, "total": tot, "graders": graders, "per_config": per_config, "judge_waiting": waiting}


def gradable(spec):
    """False for tasks with only grader type none: they never get a score, so they are not benchmark items."""
    g = (json.loads(spec) if spec else {}).get("grader")
    return any(isinstance(x, dict) and x.get("type") not in (None, "none") for x in (g if isinstance(g, list) else [g]))


def overall():
    """Every gradable benchmark item (task x generation settings, from every suite) with each config's mean score and
    which reps it has graded. Items no config has answered yet are listed too (no scores), so counts on the page run
    against whole suites. The page picks suites and configs and compares them on the items they all have."""
    tinfo = {r["task_id"]: (r["category"], gradable(r["spec"])) for r in rows(
        "SELECT tv.task_id, t.category, tv.spec FROM task_version tv JOIN task t ON t.id = tv.task_id WHERE tv.is_current=1")}
    items, cov = {}, {}
    sup = support()
    leaves = suites_list(leaves_only=True)
    for su in leaves:
        sv, tids, ans = suite_answers(su["name"])
        if not sv or json.loads(sv["params"] or "{}").get("grade", True) is False:
            continue   # an ungraded suite (speed probes) asks no benchmark items
        tids = {t for t in tids if tinfo.get(t, (None, True))[1]}
        for t in tids:
            key = f"{t}@{sv['params_hash']}"
            it = items.setdefault(key, {"key": key, "task_id": t, "category": tinfo.get(t, (None,))[0],
                                        "suites": set(), "reps": {}, "by": {}, "kinds": sup.kinds(t),
                                        "na": {c: w for c in sup.configs if (w := sup.why_not(c, t))}})
            it["suites"].add(su["name"])
            it["reps"][su["name"]] = sv["reps"]
        done = {}
        for a in ans:
            if a["score"] is None or a["task_id"] not in tids or sup.why_not(a["config"], a["task_id"]):
                continue
            # one answer per config and rep: suites that share an item (quality-easy inside quality-all) list it once
            items[f"{a['task_id']}@{sv['params_hash']}"]["by"].setdefault(a["config"], {})[a["rep"]] = a
            done.setdefault(a["config"], set()).add((a["task_id"], a["rep"]))
        for c in {*done, *sup.configs}:   # share of the answers (questions x reps) it can give that are graded
            total = sum(1 for t in tids if not sup.why_not(c, t)) * sv["reps"]
            if tids and not total:
                cov.setdefault(c, {})[su["name"]] = "na"   # it can take none of this suite's questions
            elif c in done:
                cov.setdefault(c, {})[su["name"]] = len(done[c]) / total
    cfg_tps, out = {}, []
    for it in items.values():
        by = it.pop("by")
        for c, reps in by.items():
            cfg_tps.setdefault(c, []).extend(a["gen_tps"] for a in reps.values())
        out.append({**it, "suites": sorted(it["suites"]),
                    "scores": {c: mean([a["score"] for a in r.values()]) for c, r in by.items()},
                    "graded": {c: sorted(r) for c, r in by.items()},
                    "wall": {c: mean([a["wall_s"] for a in r.values()]) for c, r in by.items()},
                    "tokens": {c: mean([a["gen_tokens"] for a in r.values()]) for c, r in by.items()}})
    # a config can have several versions (imported answers, older setups): imported only when every version is
    info = {r["config"]: r for r in rows("SELECT config, MAX(model) AS model, MAX(developer) AS developer,"
                                         " MAX(quant) AS quant, MIN(COALESCE(imported, 0)) AS imported,"
                                         " MAX(COALESCE(imported, 0)) AS has_imported, MAX(config_status) AS status, MAX(config_label) AS label"
                                         " FROM dim_config_version GROUP BY config")}
    return {"items": out, "coverage": cov, "suites": leaves,
            "configs": {c: {**info.get(c, {}), "tps": mean(v), "missing": sup.missing(c)} for c, v in cfg_tps.items()}}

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
from evalkit.support import Support  # noqa: E402
from evalkit import estimate as est  # noqa: E402  (time estimates; queue_api puts evalkit on sys.path)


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
