"""Live state of this machine for the dashboard: GPU, CPU, memory, disks, temperatures, the processes that matter, and
the history of a few readings. Nothing here is a benchmark rule; it only reads the machine.

Sizes leave this module in GiB (the page shows one unit). The history file keeps its original MiB columns (`mem`,
`ram`) so an old file stays readable; `History.points` converts them.
The machine's own names (hwmon sensors, disks) are in site.toml and the readings come from evalkit/hw.py; this module
shapes them for the page."""
import codecs
import collections
import json
import os
import re
import shutil
import subprocess
import threading
import time
import traceback
from pathlib import Path

from evalkit import hw, runner, site_config

from .errors import NotFound

MIB = 1024
EXPECTED_ERRORS = (OSError, subprocess.SubprocessError, ValueError)   # a reading that fails is left empty

_cpu_prev = {}


def cpu_pct(key):
    """CPU use since the previous call with the same key (the history and the page each keep their own)."""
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
    """CPU package, hottest NVMe sensor and hottest RAM stick, in °C (evalkit/hw.py)."""
    return hw.temperatures()


def gpus():
    keys = ["name", "util", "mem_used", "mem_total", "power", "power_limit", "temp", "clock", "fan"]
    try:
        q = hw.gpu_status(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return []
    out = []
    for d in q:
        for k in keys[1:]:
            try:
                d[k] = float(d[k])
            except ValueError:
                d[k] = None
        d["mem_used_gib"] = d.pop("mem_used") / MIB if d["mem_used"] is not None else None
        d["mem_total_gib"] = d.pop("mem_total") / MIB if d["mem_total"] is not None else None
        out.append(d)
    return out


def meminfo():
    return hw.meminfo_mib()


def _pgrep(*args):
    return subprocess.run(["pgrep", *args], capture_output=True, text=True).stdout.splitlines()


def evalkit_processes(datadir):
    """The evalkit runs, studies, parallel tests and model servers (evalkit's and llama-swap's) that are going, as pgrep prints
    them. For people to read: whether a run is running is the GPU lease's to say (fact_run.live), not this list's."""
    lines = _pgrep("-af", "evalkit (run|explore|parallel)")
    for by, pids in (("-g", runner.server_groups(datadir)), ("-P", _pgrep("-x", "llama-swap"))):   # by group, by parent
        if pids:
            lines += _pgrep("-a", by, ",".join(map(str, pids)))
    return [l[:200] for l in dict.fromkeys(lines) if "pgrep" not in l]


LOG_NAME = re.compile(r"queue-item-[0-9]+\.log")   # the logs the page may read: the output of one queue item each


def latest_log(root):
    """The queue item log written to last, as {file, age_s}, or None when there is none. log_text reads it."""
    logs = [(f.stat().st_mtime, f.name) for f in (Path(root) / "data" / "logs").glob("queue-item-*.log")
            if LOG_NAME.fullmatch(f.name)]
    if not logs:
        return None
    changed, name = max(logs)
    return {"file": name, "age_s": time.time() - changed}


def log_text(root, name, start=0):
    """A queue item's log from byte `start` to its end: {file, start, end, text}. The page asks for the whole log once
    and then only for what was added, from the `end` it has. A log shorter than `start` is another log than the page
    has, so it is served from the beginning (`start` in the reply says so)."""
    if not LOG_NAME.fullmatch(name):
        raise NotFound(f"no log {name!r}")
    try:
        with open(Path(root) / "data" / "logs" / name, "rb") as f:
            if start > f.seek(0, os.SEEK_END):
                start = 0
            f.seek(start)
            data = f.read()
    except FileNotFoundError:
        raise NotFound(f"no log {name}") from None
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    text = decoder.decode(data)   # keeps back the bytes of a character whose last byte is not written yet
    return {"file": name, "start": start, "end": start + len(data) - len(decoder.getstate()[0]), "text": text}


def readings(reader):
    """GPU, CPU, temperatures and memory now. `reader` names who asks: cpu_pct measures since that reader's last call."""
    mem = meminfo()
    return {"time": time.time(), "gpus": gpus(), "cpu": cpu_pct(reader), "temps": temps(), "load": list(os.getloadavg()),
            "cores": os.cpu_count(),
            "ram": {"used_gib": (mem["MemTotal"] - mem["MemAvailable"]) / MIB, "total_gib": mem["MemTotal"] / MIB},
            "swap": {"used_gib": (mem["SwapTotal"] - mem["SwapFree"]) / MIB, "total_gib": mem["SwapTotal"] / MIB}}


def hardware():
    """What the hardware bar shows: the readings and the disks."""
    return {**readings("page"),
            "disks": [{"path": p, "used_gib": (u := shutil.disk_usage(p)).used / 2**30, "total_gib": u.total / 2**30}
                      for p in site_config.get().disks if os.path.exists(p)]}


def activity(root):
    """What evalkit has going on this machine, for the Live tab: its processes and the newest queue item log."""
    return {"procs": evalkit_processes(Path(root) / "data"), "log": latest_log(root)}


# ---------- history: sampled in the background, kept 7 days in a jsonl file ----------
KEEP_S, EVERY_S = 7 * 86400, 5
FIELDS = ("util", "power", "temp", "cpu", "cpu_t", "ssd_t", "ram_t")


def _avg(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


class History:
    def __init__(self, path):
        self.path, self.rows, self.lock = Path(path), collections.deque(), threading.Lock()

    def load(self):
        """Read the file, drop the expired lines (also from the file)."""
        if not self.path.exists():
            return
        cut = time.time() - KEEP_S
        with open(self.path) as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r["t"] >= cut:
                    self.rows.append(r)
        self.compact()

    def compact(self):
        """Rewrite the file without the expired lines: from a copy, to a temporary file, so the sampler never waits
        for the disk and a crash cannot leave half a file."""
        with self.lock:
            keep = list(self.rows)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(r) + "\n" for r in keep))
        os.replace(tmp, self.path)

    def sample(self):
        m = readings("history")
        g = (m["gpus"] or [{}])[0]
        r = {"t": round(m["time"], 1), "util": g.get("util"), "power": g.get("power"),
             "mem": g["mem_used_gib"] * MIB if g.get("mem_used_gib") is not None else None, "temp": g.get("temp"),
             "cpu": m["cpu"], "ram": m["ram"]["used_gib"] * MIB,
             "cpu_t": m["temps"]["cpu"], "ssd_t": m["temps"]["ssd"], "ram_t": m["temps"]["ram"]}
        with self.lock:
            self.rows.append(r)
            while self.rows and self.rows[0]["t"] < time.time() - KEEP_S:
                self.rows.popleft()
        with open(self.path, "a") as f:
            f.write(json.dumps(r) + "\n")

    def run(self):
        """The sampler thread's loop. A reading that fails for a machine reason is skipped; anything else is a bug:
        its traceback goes to the log."""
        n = 0
        while True:
            try:
                self.sample()
                n += 1
                if n % (86400 // EVERY_S) == 0:
                    self.compact()
            except EXPECTED_ERRORS:
                pass
            except Exception:
                traceback.print_exc()
            time.sleep(EVERY_S)

    def points(self, minutes, n=300):
        """Readings averaged over equal time buckets, at most n of them (sizes in GiB)."""
        t1 = time.time()
        t0 = t1 - minutes * 60
        with self.lock:
            xs = [r for r in self.rows if r["t"] >= t0]
        if not xs:
            return {"minutes": minutes, "points": []}
        width = max(EVERY_S, minutes * 60 / n)
        buckets = {}
        for r in xs:
            buckets.setdefault(int((r["t"] - t0) // width), []).append(r)
        out = []
        for k in sorted(buckets):
            b = buckets[k]
            p = {"t": t0 + (k + .5) * width, **{f: _avg([r.get(f) for r in b]) for f in FIELDS},
                 "power_max": max((r.get("power") or 0) for r in b)}
            for field, column in (("mem_gib", "mem"), ("ram_gib", "ram")):
                v = _avg([r.get(column) for r in b])
                p[field] = None if v is None else v / MIB
            out.append(p)
        return {"minutes": minutes, "bucket_s": width, "points": out}
