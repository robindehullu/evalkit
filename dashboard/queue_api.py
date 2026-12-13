"""Run management for the dashboard: the run queue (evalkit/runqueue.py). Every run goes through it.

GET  /api/queue                      queue, worker state, suites and configs to choose from
GET  /api/queue/preview?suite=&config=   how many answers a run would add (evalkit run --dry-run) and a time estimate
POST /api/queue/{add,remove,move,cancel,retry,clear,pause,resume,start}   JSON body
     pause / resume with {"id": N} hold or continue one item; without an id they hold or release the whole queue

POSTs must carry the header X-Evalkit: 1. A browser only sends custom headers to another site after a
CORS preflight, which this server never answers, so another web page cannot queue or cancel runs."""
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from evalkit import runqueue as rq  # noqa: E402

DB = ROOT / "data" / "evalkit.sqlite"


def _avg_wall():
    """Mean seconds per answer for each config, for time estimates."""
    try:
        c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=10)
        return dict(c.execute("SELECT config, avg(wall_s) FROM fact_answer WHERE status='ok' GROUP BY config").fetchall())
    except sqlite3.Error:
        return {}


def preview(suite, config):
    if suite not in rq.names("suites") or config not in rq.names("configs"):
        return {"error": "unknown suite or config"}
    out = subprocess.run([str(rq.EVALKIT), "run", "-s", suite, "-c", config, "--dry-run"], cwd=ROOT,
                         capture_output=True, text=True, timeout=120).stdout
    to_run = sum(int(m) for m in re.findall(r"(\d+) to run", out))
    reused = sum(int(m) for m in re.findall(r"(\d+) reused", out))
    w = _avg_wall().get(config)
    return {"to_run": to_run, "reused": reused, "eta_s": to_run * w if w else None,
            "text": [l for l in out.splitlines() if "to run" in l]}


def queue():
    q = rq.read()
    walls = _avg_wall()
    for x in q["items"]:
        if x["state"] == "running" and x.get("log"):
            try:
                x["tail"] = (ROOT / x["log"]).read_text(errors="replace").splitlines()[-6:]
            except OSError:
                x["tail"] = []
        e = x.get("estimate") or {}
        if x["state"] in ("waiting", "paused") and e.get("to_run") is not None and walls.get(x["config"]):
            e["eta_s"] = e["to_run"] * walls[x["config"]]
    return {**q, "worker_alive": rq.worker_alive(q),
            "suites": rq.names("suites"), "configs": rq.names("configs"), "now": time.time()}


def _estimate(suite, config):
    """Answers still to run and already there, saved with an item when it is added or resumed."""
    try:
        est = preview(suite, config)
        return {k: est.get(k) for k in ("to_run", "reused")}
    except Exception:
        return None


def post(path, body):
    a = path.rsplit("/", 1)[-1]
    if a == "add":
        return rq.add(body["suite"], body["config"], body.get("reps") or None, body.get("notes"),
                      bool(body.get("front")), _estimate(body["suite"], body["config"]))
    if a == "remove":
        return rq.remove(body["id"])
    if a == "move":
        return rq.move(body["id"], body["step"])
    if a == "cancel":
        return rq.cancel(body["id"])
    if a == "retry":
        return rq.retry(body["id"])
    if a == "clear":
        return rq.clear_finished()
    if a in ("pause", "resume") and body.get("id") is None:
        return rq.set_paused(a == "pause")
    if a == "pause":
        return rq.pause(body["id"])
    if a == "resume":
        x = rq._find(rq.read(), body["id"])
        return rq.resume(body["id"], _estimate(x["suite"], x["config"]))
    if a == "start":
        return {"worker": rq.start_worker()}
    raise ValueError(f"unknown action {a}")
