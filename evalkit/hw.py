"""This machine's hardware: the only caller of nvidia-smi and the only reader of /proc/meminfo and /sys/class/hwmon.

Each function keeps the failure behaviour its callers rely on, so a caller still decides what a missing nvidia-smi or
an unreadable file means for it: nvidia-smi missing raises OSError (FileNotFoundError), one that hangs raises
subprocess.TimeoutExpired, output that cannot be read raises ValueError or IndexError. The functions that return None
say so."""
import re
import subprocess
from pathlib import Path

from . import site_config

HWMON = Path("/sys/class/hwmon")
MEMINFO = Path("/proc/meminfo")


# ---------- the GPU (nvidia-smi) ----------

def _smi(*args, timeout) -> str:
    return subprocess.run(["nvidia-smi", *args], capture_output=True, text=True, timeout=timeout).stdout


def _query(fields: str, timeout, units=True) -> str:
    return _smi(f"--query-gpu={fields}", "--format=csv,noheader" + (",nounits" if units else ""), timeout=timeout)


def gpu_sample(timeout=5) -> list[list[float]]:
    """Per GPU: memory used (MiB), power draw (W), temperature (°C), utilization (%), SM clock (MHz)."""
    out = _query("memory.used,power.draw,temperature.gpu,utilization.gpu,clocks.sm", timeout)
    return [[float(x) for x in line.split(",")] for line in out.strip().splitlines()]


def gpu_memory_used(timeout) -> list[int]:
    """Per GPU: memory used, MiB."""
    return [int(float(x)) for x in _query("memory.used", timeout).split()]


def gpu_memory_total(timeout=30) -> int:
    """The first GPU's memory, MiB."""
    return int(_query("memory.total", timeout).split()[0])


def gpu_compute_apps(timeout=30) -> list[tuple[str, int]]:
    """(process name, MiB) of every compute process on the GPUs."""
    out = _smi("--query-compute-apps=process_name,used_memory", "--format=csv,noheader,nounits", timeout=timeout)
    apps = []
    for line in out.splitlines():
        if "," not in line:
            continue
        name, mib = line.rsplit(",", 1)
        apps.append((name, int(mib)))
    return apps


def gpu_processes(timeout=15) -> tuple[int, list[tuple[int, str, str, int]]]:
    """(the first GPU's memory used in MiB, [(pid, type, process name, MiB)] from nvidia-smi's process table, graphics
    processes included). The process name is the executable's file name."""
    total = gpu_memory_used(timeout)[0]
    table = _smi(timeout=timeout)
    procs = [(int(pid), typ, name.rsplit("/", 1)[-1], int(mib)) for pid, typ, name, mib in
             re.findall(r"\|\s+\d+\s+\S+\s+\S+\s+(\d+)\s+(C\+G|C|G)\s+(.+?)\s+(\d+)MiB\s*\|", table)]
    return total, procs


def gpu_status(timeout=5) -> list[dict]:
    """Per GPU the readings the dashboard shows, as text: name, util, mem_used, mem_total, power, power_limit, temp,
    clock, fan."""
    keys = ["name", "util", "mem_used", "mem_total", "power", "power_limit", "temp", "clock", "fan"]
    out = _query("name,utilization.gpu,memory.used,memory.total,power.draw,power.limit,temperature.gpu,clocks.sm,"
                 "fan.speed", timeout).strip().splitlines()
    return [dict(zip(keys, [x.strip() for x in line.split(",")])) for line in out]


def gpu_inventory(timeout=20) -> list[dict] | None:
    """Per GPU what identifies the card, with units as nvidia-smi prints them (name, driver, vram, power_limit,
    pcie_gen_max, pcie_width, vbios); None when nvidia-smi is not installed or prints nothing."""
    try:
        out = _query("name,driver_version,memory.total,power.limit,pcie.link.gen.max,pcie.link.width.current,"
                     "vbios_version", timeout, units=False).strip()
    except OSError:
        return None
    if not out:
        return None
    return [dict(zip(["name", "driver", "vram", "power_limit", "pcie_gen_max", "pcie_width", "vbios"],
                     [x.strip() for x in line.split(",")])) for line in out.splitlines()]


def cuda_driver_version(timeout=20) -> str | None:
    """The CUDA version in nvidia-smi's banner; None when it is not installed or the banner has none."""
    try:
        banner = _smi(timeout=timeout).strip()
    except OSError:
        return None
    m = re.search(r"CUDA Version:\s*([\d.]+)", banner)
    return m.group(1) if m else None


# ---------- memory (/proc/meminfo) ----------

def meminfo_kib() -> dict[str, int]:
    """Every /proc/meminfo field in kB, as the kernel reports it."""
    with open(MEMINFO) as f:
        return {line.split(":")[0]: int(line.split()[1]) for line in f}


def meminfo_mib() -> dict[str, int]:
    return {k: v // 1024 for k, v in meminfo_kib().items()}


def ram_used_mib() -> int:
    """RAM in use, MiB: MemTotal - MemAvailable."""
    m = meminfo_kib()
    return (m["MemTotal"] - m["MemAvailable"]) // 1024


# ---------- temperatures (/sys/class/hwmon) ----------

def temperatures() -> dict:
    """{cpu, ssd, ram}: the CPU package, the hottest NVMe sensor and the hottest RAM stick, °C (None when there is no
    such sensor). The chips are the ones site.toml names ([hwmon])."""
    site = site_config.get()
    out = {"cpu": None, "ssd": None, "ram": None}
    for h in HWMON.glob("hwmon*"):
        try:
            name = (h / "name").read_text().strip()
            vals = {}
            for t in h.glob("temp*_input"):
                lab = t.with_name(t.name.replace("_input", "_label"))
                vals[lab.read_text().strip() if lab.exists() else t.name] = int(t.read_text()) / 1000
        except OSError:
            continue
        if name == site.hwmon_cpu:
            out["cpu"] = vals.get("Package id 0", max(vals.values(), default=None))
        elif name == site.hwmon_ssd and vals:
            out["ssd"] = max(out["ssd"] or 0, *vals.values())
        elif name == site.hwmon_ram and vals:
            out["ram"] = max(out["ram"] or 0, *vals.values())
    return out
