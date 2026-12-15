"""Live state of this machine for the dashboard: GPU, CPU, memory, disks, temperatures, the processes that matter, and
the history of a few readings. Nothing here is a benchmark rule; it only reads the machine.

Sizes leave this module in GiB (the page shows one unit). The history file keeps its original MiB columns (`mem`,
`ram`) so an old file stays readable; `History.points` converts them.
Machine-specific names (hwmon sensors, disk paths) are collected here until site.toml and evalkit/hw.py own them."""
import collections
import glob
import json
import os
import shutil
import subprocess
import threading
import time
import traceback
from pathlib import Path

MIB = 1024
HWMON_CPU, HWMON_SSD, HWMON_RAM = "coretemp", "nvme", "jc42"   # sensor chip names; jc42 = the DDR5 SPD hub
DISKS = ("/", "/mnt/nvme")
EXPECTED_ERRORS = (OSError, subprocess.SubprocessError, ValueError)   # a reading that fails is left empty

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
    """CPU package, hottest NVMe sensor and hottest RAM stick, in °C, from /sys/class/hwmon."""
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
        if name == HWMON_CPU:
            out["cpu"] = vals.get("Package id 0", max(vals.values(), default=None))
        elif name == HWMON_SSD and vals:
            out["ssd"] = max(out["ssd"] or 0, *vals.values())
        elif name == HWMON_RAM and vals:
            out["ram"] = max(out["ram"] or 0, *vals.values())
    return out


def gpus():
    keys = ["name", "util", "mem_used", "mem_total", "power", "power_limit", "temp", "clock", "fan"]
    try:
        q = subprocess.run(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,power.draw,"
                            "power.limit,temperature.gpu,clocks.sm,fan.speed", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=5).stdout.strip().splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return []
    out = []
    for line in q:
        d = dict(zip(keys, [x.strip() for x in line.split(",")]))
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
    mem = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":")
            mem[k] = int(v.split()[0]) // MIB   # MiB
    return mem


def evalkit_processes():
    """The evalkit runs, explorations and model servers that are going, as pgrep prints them."""
    ps = subprocess.run(["pgrep", "-af", "evalkit run|llama-server|flung_server"], capture_output=True, text=True).stdout
    return [l[:200] for l in ps.splitlines() if "pgrep" not in l]


def run_alive():
    """An `evalkit run` process exists."""
    return subprocess.run(["pgrep", "-f", "evalkit run"], capture_output=True).returncode == 0


def explore_alive():
    """An `evalkit explore` process exists that is not a --report."""
    out = subprocess.run(["pgrep", "-af", "evalkit explore "], capture_output=True, text=True).stdout.splitlines()
    return any("--report" not in l and "pgrep" not in l for l in out)


def snapshot(root, light=False):
    """The machine now. light: only what the history records (the sampler's every-5-seconds call)."""
    mem = meminfo()
    out = {"time": time.time(), "gpus": gpus(), "cpu": cpu_pct(light), "temps": temps(), "load": list(os.getloadavg()),
           "cores": os.cpu_count(),
           "ram": {"used_gib": (mem["MemTotal"] - mem["MemAvailable"]) / MIB, "total_gib": mem["MemTotal"] / MIB},
           "swap": {"used_gib": (mem["SwapTotal"] - mem["SwapFree"]) / MIB, "total_gib": mem["SwapTotal"] / MIB}}
    if light:
        return out
    out["disks"] = [{"path": p, "used_gib": (u := shutil.disk_usage(p)).used / 2**30, "total_gib": u.total / 2**30}
                    for p in DISKS if os.path.exists(p)]
    out["procs"] = evalkit_processes()
    logs = sorted(glob.glob(str(Path(root) / "data" / "logs" / "queue-item-*.log")), key=os.path.getmtime)
    if logs:
        lines = Path(logs[-1]).read_text(errors="replace").splitlines()
        out["log"] = {"file": os.path.basename(logs[-1]), "age_s": time.time() - os.path.getmtime(logs[-1]),
                      "steps": [l for l in lines if l.startswith("===")][-20:], "tail": lines[-12:]}
    return out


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

    def sample(self, root):
        m = snapshot(root, light=True)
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

    def run(self, root):
        """The sampler thread's loop. A reading that fails for a machine reason is skipped; anything else is a bug:
        its traceback goes to the log."""
        n = 0
        while True:
            try:
                self.sample(root)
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
