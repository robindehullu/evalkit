"""Generate samples: suite x config x reps. Resumable: existing ok samples are skipped."""
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import configs, db, graders, structured, suites, tasks


class Sampler(threading.Thread):
    """Polls the GPU (memory, power, temperature, utilization, clock), system CPU and RAM, and the server's RSS
    while a request runs. Keeps peaks and averages; GPU energy is power integrated over time."""

    def __init__(self, pid=None, every=0.5):
        super().__init__(daemon=True)
        self.pid, self.every, self.stop_ev = pid, every, threading.Event()
        self.vram = self.rss = self.ram = self.temp = self.power_peak = None
        self.energy, self.n, self.sums = 0.0, 0, {"power": 0.0, "util": 0.0, "clock": 0.0}
        self.cpu0 = self._cpu()
        self.t0 = time.time()

    @staticmethod
    def _cpu():
        try:
            v = [int(x) for x in open("/proc/stat").readline().split()[1:]]
            return sum(v), v[3] + v[4]   # total, idle + iowait
        except (OSError, ValueError):
            return None

    def run(self):
        last = time.time()
        while not self.stop_ev.is_set():
            try:
                out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,power.draw,temperature.gpu,"
                                      "utilization.gpu,clocks.sm", "--format=csv,noheader,nounits"],
                                     capture_output=True, text=True, timeout=5).stdout
                rows = [[float(x) for x in line.split(",")] for line in out.strip().splitlines()]
                now = time.time()
                mem, power = sum(r[0] for r in rows), sum(r[1] for r in rows)
                self.vram = max(self.vram or 0, int(mem))
                self.power_peak = max(self.power_peak or 0, power)
                self.temp = max(self.temp or 0, int(max(r[2] for r in rows)))
                self.energy += power * (now - last)
                last = now
                self.n += 1
                self.sums["power"] += power
                self.sums["util"] += sum(r[3] for r in rows) / len(rows)
                self.sums["clock"] += sum(r[4] for r in rows) / len(rows)
            except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
                pass
            try:
                m = {l.split(":")[0]: int(l.split()[1]) for l in open("/proc/meminfo")}
                self.ram = max(self.ram or 0, (m["MemTotal"] - m["MemAvailable"]) // 1024)
            except (OSError, KeyError, ValueError):
                pass
            if self.pid:
                try:
                    for line in open(f"/proc/{self.pid}/status"):
                        if line.startswith("VmRSS"):
                            self.rss = max(self.rss or 0, int(line.split()[1]) // 1024)
                except OSError:
                    pass
            self.stop_ev.wait(self.every)

    def stop(self):
        self.stop_ev.set()
        self.join(5)

    def columns(self) -> dict:
        cpu1, cpu = self._cpu(), None
        if self.cpu0 and cpu1 and cpu1[0] > self.cpu0[0]:
            cpu = round(100 * (1 - (cpu1[1] - self.cpu0[1]) / (cpu1[0] - self.cpu0[0])), 1)
        avg = (lambda k: round(self.sums[k] / self.n, 1)) if self.n else (lambda k: None)
        return dict(vram_peak_mib=self.vram, rss_peak_mib=self.rss, ram_used_peak_mib=self.ram,
                    cpu_util_avg_pct=cpu, gpu_power_avg_w=avg("power"), gpu_power_peak_w=self.power_peak,
                    gpu_energy_j=round(self.energy, 1) if self.n else None, gpu_temp_peak_c=self.temp,
                    gpu_util_avg_pct=avg("util"), gpu_clock_avg_mhz=avg("clock"))


def _post(url, body, timeout):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as f:
        return json.loads(f.read())


MANAGED = ("llama-server", "command")   # endpoint types evalkit starts and stops itself
LLAMA_SWAP = os.environ.get("EVALKIT_LLAMA_SWAP", "http://127.0.0.1:8080")


def free_llama_swap(url=LLAMA_SWAP, timeout=180) -> list[str]:
    """Unload llama-swap's models so a server evalkit starts itself fits on the GPU. llama-swap keeps its last model
    loaded for globalTTL (600 s in ~/llm/config.yaml), so a run right after a llama-swap run ran out of VRAM
    (2026-12-14). The queue runs one job at a time, so nothing of evalkit's is using that model. Returns what it
    unloaded; does nothing when llama-swap is not running or holds no model."""
    def running():
        with urllib.request.urlopen(url + "/running", timeout=5) as f:
            return [r.get("model", "?") for r in json.loads(f.read()).get("running") or []]
    try:
        models = running()
    except (urllib.error.URLError, OSError, ValueError):
        return []
    if not models:
        return []
    print(f"unloading llama-swap model(s) {', '.join(models)} to free the GPU", flush=True)
    req = urllib.request.Request(url + "/api/models/unload", data=b"", method="POST")
    with urllib.request.urlopen(req, timeout=60):
        pass
    t0 = time.time()
    while running():
        if time.time() - t0 > timeout:
            raise RuntimeError(f"llama-swap still holds {', '.join(running())} after {timeout}s")
        time.sleep(2)
    time.sleep(3)   # the model's server process exits and the driver frees its memory
    return models


class Server:
    """Starts llama-server for a config (or points at an existing OpenAI-compatible endpoint)."""

    def __init__(self, spec: dict, logdir: Path):
        self.spec, self.ep, self.proc, self.log, self.load_s = spec, spec["endpoint"], None, None, None
        if self.ep["type"] in MANAGED:
            self.base = f"http://127.0.0.1:{self.ep.get('port', 5910)}"
            self.url = self.base + "/v1/chat/completions"
            self.logdir = logdir
        else:
            self.base = self.ep["url"].rstrip("/").removesuffix("/v1")
            self.url = self.ep["url"].rstrip("/") + "/chat/completions"

    def __enter__(self):
        if self.ep["type"] not in MANAGED:
            return self
        self._check_port_free()
        free_llama_swap()
        self.logdir.mkdir(parents=True, exist_ok=True)
        self.log = self.logdir / f"server-{self.spec['name']}-{time.strftime('%Y%m%d-%H%M%S')}.log"
        t0 = time.time()
        self.proc = subprocess.Popen(self.spec["argv"], stdout=open(self.log, "w"), stderr=subprocess.STDOUT,
                                     start_new_session=True)
        try:
            while True:
                if self.proc.poll() is not None:
                    raise RuntimeError(f"server exited with {self.proc.returncode}; see {self.log}")
                try:
                    with urllib.request.urlopen(self.base + "/health", timeout=5) as f:
                        if json.loads(f.read()).get("status") == "ok":
                            break
                except (urllib.error.URLError, OSError, ValueError):
                    pass
                if time.time() - t0 > self.ep.get("load_timeout", 1200):
                    raise RuntimeError("server did not become healthy in time")
                time.sleep(2)
        except BaseException:
            # interrupted (Ctrl-C, queue pause) or failed while loading: __exit__ does not run for a failed
            # __enter__, so stop the server here instead of leaving it holding the port and the GPU (2026-12-14)
            self.__exit__(None, None, None)
            raise
        self.load_s = round(time.time() - t0, 1)
        print(f"server up in {self.load_s}s (log {self.log})", flush=True)
        return self

    def _check_port_free(self):
        try:
            urllib.request.urlopen(self.base + "/health", timeout=2)
        except (urllib.error.URLError, OSError):
            return
        raise RuntimeError(f"something already listens on {self.base}; stop it or change endpoint.port")

    def __exit__(self, *a):
        if self.proc and self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(60)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)

    def chat(self, body, timeout):
        if self.ep["type"] == "openai" and "model" in self.ep:
            body = {**body, "model": self.ep["model"]}
        return _post(self.url, body, timeout)


def build_request(tv, spec, params, rep=1, root=None) -> dict:
    msgs = []
    if tv["system"]:
        msgs.append({"role": "system", "content": tv["system"]})
    tspec = json.loads(tv["spec"])
    if tspec.get("image"):   # task.yaml `image: file.png` -> OpenAI-style content parts
        data = json.loads(tv["files"])[tspec["image"]].removeprefix("base64:")
        mime = "image/jpeg" if tspec["image"].lower().endswith((".jpg", ".jpeg")) else "image/png"
        msgs.append({"role": "user", "content": [{"type": "text", "text": tv["prompt"]},
                                                 {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}]})
    else:
        msgs.append({"role": "user", "content": tv["prompt"]})
    limits = tspec.get("limits", {})
    body = {"messages": msgs, "max_tokens": min(params["max_tokens"], limits.get("max_tokens", 10**9)),
            # one seed per rep: seed, seed+1, ...
            "seed": None if params.get("seed") is None else params["seed"] + rep - 1,
            **spec.get("sampling", {}), **params.get("sampling", {}),
            **spec.get("request_extra", {})}
    if params.get("reasoning_effort"):
        body["chat_template_kwargs"] = {**body.get("chat_template_kwargs", {}),
                                        "reasoning_effort": params["reasoning_effort"]}
    # answer-line grammar on tasks that end with ANSWER lines, for configs that can enforce it (structured.py)
    body.update(structured.for_task(root or Path(__file__).resolve().parents[1], spec, tv))
    return {k: v for k, v in body.items() if v is not None}


def run(con, root: Path, suite_name: str, config_name: str, reps=None, dry_run=False, notes=None,
        auto_grade=True, collection=None):
    from . import catalog
    current = tasks.sync(con, root)
    catalog.sync_all(con, root, current)
    structured.mark(con, root, quiet=True)   # which answers are stale now that answer formats are enforced
    all_tasks = tasks.discover(root)
    suite = suites.resolve(suite_name, suites.load_all(root), all_tasks)
    cfgs = configs.load_all(root)
    if config_name not in cfgs:
        raise KeyError(f"unknown config {config_name}; known: {', '.join(cfgs)}")
    spec = configs.resolve(con, cfgs[config_name])
    config_version_id = db.upsert_config_version(con, config_name, spec)
    version = con.execute("SELECT version FROM config_version WHERE id=?", (config_version_id,)).fetchone()[0]
    catalog.set_config_info(con, config_version_id, cfgs[config_name].get("info") or {}, spec)
    suite_version_id = catalog.suite_version_id(con, suite, [current[t] for t in suite["task_ids"]])
    con.commit()
    reps = reps or suite["reps"]
    params, ph = suite["params"], suite["params_hash"]

    todo = []
    for tid in suite["task_ids"]:
        tv_id = current[tid]
        for rep in range(1, reps + 1):
            ok = con.execute("SELECT structured FROM sample WHERE task_version_id=? AND config_version_id=? AND params_hash=?"
                             " AND rep=? AND status='ok'", (tv_id, config_version_id, ph, rep)).fetchone()
            if not ok or ok["structured"] == "stale":   # a stale answer is replaced when its run succeeds
                todo.append((rep, tid, tv_id))
    todo.sort()  # all tasks of rep 1 first, so a partial run still covers every task once
    total = len(suite["task_ids"]) * reps
    n_stale = sum(1 for rep, _, tv_id in todo if structured.stale_sample(con, tv_id, config_version_id, ph, rep))
    print(f"suite {suite_name}: {len(suite['task_ids'])} tasks x {reps} reps = {total} samples; "
          f"{total - len(todo)} reused, {len(todo)} to run{f' ({n_stale} stale: rerun with enforced answer format)' if n_stale else ''};"
          f" config {config_name} v{version} (version id {config_version_id})", flush=True)
    if dry_run or not todo:
        return None

    env_id = configs.environment_id(con)
    commit = subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
                            capture_output=True, text=True).stdout.strip() or None
    run_id = con.execute(
        "INSERT INTO run(suite, suite_spec, suite_version_id, collection, config_version_id, environment_id, params_hash,"
        " argv, evalkit_commit, started_at, notes) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (suite_name, db.jdump({**suite, "reps": reps}), suite_version_id, collection, config_version_id, env_id, ph,
         db.jdump(sys.argv), commit, time.time(), notes)).lastrowid
    con.commit()
    status = "failed"
    try:
        with Server(spec, root / "data" / "logs") as srv:
            con.execute("UPDATE run SET load_s=?, server_log=? WHERE id=?", (srv.load_s, str(srv.log or ""), run_id))
            con.commit()
            for i, (rep, tid, tv_id) in enumerate(todo, 1):
                tv = con.execute("SELECT * FROM task_version WHERE id=?", (tv_id,)).fetchone()
                sid = _one(con, srv, run_id, config_version_id, tv, spec, params, ph, rep, root)
                s = con.execute("SELECT status, gen_tps, gen_tokens, wall_s FROM sample WHERE id=?", (sid,)).fetchone()
                msg = f"[{i}/{len(todo)}] {tid} rep{rep}: {s['status']} {s['gen_tokens']} tok {s['gen_tps']} tok/s {s['wall_s']}s"
                if auto_grade and s["status"] == "ok":
                    g = graders.grade_sample(con, sid, include_judge=False)
                    if g:
                        msg += f" score={g}"
                print(msg, flush=True)
        status = "done"
    except KeyboardInterrupt:
        status = "interrupted"
        raise
    finally:
        con.execute("UPDATE run SET finished_at=?, status=? WHERE id=?", (time.time(), status, run_id))
        con.commit()
    return run_id


def split_think(content, reasoning):
    """Servers that do not know a model's template leave '<think>...</think>' in the content. Move it to
    reasoning so graders see only the answer (the raw response is stored unchanged)."""
    if not reasoning and content and "</think>" in content:
        head, _, tail = content.rpartition("</think>")
        return tail.strip(), head.replace("<think>", "", 1).strip()
    return content, reasoning


def _one(con, srv, run_id, config_version_id, tv, spec, params, ph, rep, root=None) -> int:
    if json.loads(tv["spec"]).get("harness"):
        return _one_harness(con, srv, run_id, config_version_id, tv, spec, params, ph, rep, root)
    body = build_request(tv, spec, params, rep, root)
    sampler = Sampler(srv.proc.pid if srv.proc else None)
    sampler.start()
    t0 = time.time()
    row = dict(run_id=run_id, task_version_id=tv["id"], config_version_id=config_version_id, params_hash=ph, params=db.jdump(params),
               rep=rep, request=db.jdump(body), started_at=t0, structured="enforced" if "grammar" in body else None)
    try:
        r = srv.chat(body, timeout=json.loads(tv["spec"]).get("limits", {}).get("timeout_s", 3600))
        msg = r["choices"][0]["message"]
        tm, us = r.get("timings", {}), r.get("usage", {})
        content, reasoning = split_think(msg.get("content"), msg.get("reasoning_content"))
        row.update(status="ok", response=db.jdump(r), content=content,
                   reasoning=reasoning, finish_reason=r["choices"][0].get("finish_reason"),
                   prompt_tokens=tm.get("prompt_n", us.get("prompt_tokens")),
                   gen_tokens=tm.get("predicted_n", us.get("completion_tokens")),
                   prompt_tps=tm.get("prompt_per_second"), gen_tps=tm.get("predicted_per_second"),
                   draft_n=tm.get("draft_n"), draft_accepted=tm.get("draft_n_accepted"))
    except Exception as e:  # stored, retried on the next run
        row.update(status="error", error=f"{type(e).__name__}: {e}")
    finally:
        sampler.stop()
    row.update(wall_s=round(time.time() - t0, 2), **sampler.columns())
    return structured.insert_replacing(con, row)


def _one_harness(con, srv, run_id, config_version_id, tv, spec, params, ph, rep, root) -> int:
    from . import harness
    sampler = Sampler(srv.proc.pid if srv.proc else None)
    sampler.start()
    t0 = time.time()
    row = dict(run_id=run_id, task_version_id=tv["id"], config_version_id=config_version_id, params_hash=ph, params=db.jdump(params),
               rep=rep, request=db.jdump({"harness": json.loads(tv["spec"])["harness"]}), started_at=t0)
    try:
        req, rec = harness.run(root, srv, spec, json.loads(tv["spec"]), params, rep)
        row.update(harness_row(rec), request=db.jdump(req),
                   structured="enforced" if (req.get("request_extra") or {}).get("grammar") else None)
    except Exception as e:
        row.update(status="error", error=f"{type(e).__name__}: {e}")
    finally:
        sampler.stop()
    row.update(wall_s=round(time.time() - t0, 2), **sampler.columns())
    return structured.insert_replacing(con, row)


def harness_row(rec: dict) -> dict:
    """Sample columns from a harness record (also used to import the original November records)."""
    stop = str(rec.get("stop") or "")
    failed = stop.startswith(("error:", "http ")) and not rec.get("results")
    content = rec.get("content")
    if content is None and rec.get("files"):
        content = "\n\n".join(f"### {k}\n{v}" for k, v in sorted(rec["files"].items()))
    gen_s = rec.get("gen_s") or 0
    return dict(status="error" if failed else "ok", error=stop if failed else None, content=content,
                finish_reason=stop or None, prompt_tokens=rec.get("prompt_tokens"), gen_tokens=rec.get("tokens"),
                gen_tps=round(rec["tokens"] / gen_s, 1) if gen_s and rec.get("tokens") else None,
                prompt_tps=round(rec["prompt_tokens"] / rec["prompt_s"], 1) if rec.get("prompt_s") else None,
                extra=db.jdump({"harness_record": {k: v for k, v in rec.items() if k != "content"}}))
