"""Live state of this machine for the dashboard: GPU, CPU, memory, disks, temperatures. Nothing here is a benchmark rule;
it only reads the machine. The history of these readings is evalkit/telemetry.py's.

Sizes leave this module in GiB (the page shows one unit). The machine's own names (hwmon sensors, disks) are in site.toml
and the readings come from evalkit/hw.py; this module shapes them for the page."""
import os
import shutil
import subprocess
import time

from evalkit import hw, site_config

MIB = 1024

_cpu_prev = None   # (idle, total) at the previous call


def cpu_pct():
    """CPU use since the previous call; None at the first."""
    global _cpu_prev
    with open("/proc/stat") as f:
        v = [int(x) for x in f.readline().split()[1:]]
    idle, total = v[3] + v[4], sum(v)
    pct = None
    if _cpu_prev and total != _cpu_prev[1]:
        pct = round(100 * (1 - (idle - _cpu_prev[0]) / (total - _cpu_prev[1])), 1)
    _cpu_prev = idle, total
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


def hardware():
    """What the hardware bar shows: GPU, CPU, temperatures and memory now, and the disks. When nvidia-smi fails there
    are no GPUs and gpu_error says what it printed."""
    mem = meminfo()
    try:
        cards, gpu_error = gpus(), None
    except hw.SmiError as e:
        cards, gpu_error = [], str(e)
    return {"time": time.time(), "gpus": cards, "gpu_error": gpu_error, "cpu": cpu_pct(), "temps": temps(), "load": list(os.getloadavg()),
            "cores": os.cpu_count(),
            "ram": {"used_gib": (mem["MemTotal"] - mem["MemAvailable"]) / MIB, "total_gib": mem["MemTotal"] / MIB},
            "swap": {"used_gib": (mem["SwapTotal"] - mem["SwapFree"]) / MIB, "total_gib": mem["SwapTotal"] / MIB},
            "disks": [{"path": p, "used_gib": (u := shutil.disk_usage(p)).used / 2**30, "total_gib": u.total / 2**30}
                      for p in site_config.get().disks if os.path.exists(p)]}
