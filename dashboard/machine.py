"""Live state of this machine for the dashboard: GPU, CPU, memory, disks, temperatures, and the history of a
few readings. Nothing here is a benchmark rule; it only reads the machine.

Sizes leave this module in GiB (the page shows one unit). The history file keeps its original MiB columns (`mem`,
`ram`) so an old file stays readable; `History.points` converts them.
The machine's own names (hwmon sensors, disks) are in site.toml and the readings come from evalkit/hw.py; this module
shapes them for the page."""
import collections
import json
import os
import shutil
import subprocess
import threading
import time
import traceback
from pathlib import Path

from evalkit import hw, site_config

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
        """Readings averaged over equal time buckets that cover the whole range, at most n of them (sizes in GiB). A
        bucket without readings (the machine or the dashboard was off) is a point with empty values. A bucket is at
        least two readings wide, so that one between two readings is never empty."""
        t1 = time.time()
        t0 = t1 - minutes * 60
        with self.lock:
            xs = [r for r in self.rows if r["t"] >= t0]
        if not xs:
            return {"minutes": minutes, "points": []}
        count = max(1, min(n, int(minutes * 60 // (2 * EVERY_S))))
        width = minutes * 60 / count
        buckets = [[] for _ in range(count)]
        for r in xs:
            buckets[min(count - 1, int((r["t"] - t0) // width))].append(r)
        out = []
        for k, b in enumerate(buckets):
            p = {"t": t0 + (k + .5) * width, **{f: _avg([r.get(f) for r in b]) for f in FIELDS},
                 "power_max": max((r.get("power") or 0 for r in b), default=None)}
            for field, column in (("mem_gib", "mem"), ("ram_gib", "ram")):
                v = _avg([r.get(column) for r in b])
                p[field] = None if v is None else v / MIB
            out.append(p)
        return {"minutes": minutes, "bucket_s": width, "points": out}
