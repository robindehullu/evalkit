"""evalkit/hw.py: the readings of nvidia-smi, /proc/meminfo and /sys/class/hwmon, and what each caller does without
them. nvidia-smi is a script on PATH that prints canned output; the two kernel files are temporary ones."""
import os
import stat
import sys
from pathlib import Path

import pytest

from evalkit import configs, explore, explore_plan, hw, runner, site_config

CHECKOUT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CHECKOUT))
from dashboard import machine  # noqa: E402

TABLE = """\
+-----------------------------------------------------------------------------------------+
| NVIDIA-SMI 575.57.08              Driver Version: 575.57.08      CUDA Version: 12.9     |
+-----------------------------------------------------------------------------------------+
| Processes:                                                                              |
|  GPU   GI   CI              PID   Type   Process name                        GPU Memory |
|=========================================================================================|
|    0   N/A  N/A            1234      C   /home/u/src/llama-serve/build/bin/llama-server  18000MiB |
|    0   N/A  N/A            2345    C+G   /usr/lib/firefox/firefox                         400MiB |
+-----------------------------------------------------------------------------------------+
"""
ANSWERS = {   # the part of the command line that tells the queries apart -> what nvidia-smi prints
    "--query-gpu=memory.used,power.draw": "18400, 250.5, 61, 97, 1695\n",
    "--query-gpu=memory.used": "18400\n",
    "--query-gpu=memory.total": "24576\n",
    "--query-gpu=name,utilization": "NVIDIA GeForce RTX 3090, 97, 18400, 24576, 250.5, 370.0, 61, 1695, 43\n",
    "--query-gpu=name,driver_version": "NVIDIA GeForce RTX 3090, 575.57.08, 24576 MiB, 370.00 W, 4, 16, 94.02\n",
}


@pytest.fixture(autouse=True)
def no_gpu_readings():
    """Here hw runs the nvidia-smi on PATH: a fake one (`smi`) or none (`no_smi`)."""


@pytest.fixture
def smi(tmp_path, monkeypatch):
    """A fake nvidia-smi first on PATH."""
    d = tmp_path / "bin"
    d.mkdir()
    script = d / "nvidia-smi"
    cases = "".join(f"  *'{k}'*) cat <<'EOT'\n{v}EOT\n;;\n" for k, v in ANSWERS.items())
    script.write_text(f"#!/bin/sh\ncase \"$*\" in\n{cases}  '') cat <<'EOT'\n{TABLE}EOT\n;;\nesac\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")


@pytest.fixture
def failing_smi(tmp_path, monkeypatch):
    """An nvidia-smi that fails as after a driver upgrade without a reboot: it prints why and exits with an error."""
    d = tmp_path / "bin"
    d.mkdir()
    script = d / "nvidia-smi"
    script.write_text("#!/bin/sh\necho 'Failed to initialize NVML: Driver/library version mismatch'\n"
                      "echo 'NVML library version: 620.85'\nexit 18\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")


@pytest.fixture
def no_smi(tmp_path, monkeypatch):
    (tmp_path / "empty").mkdir()
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))


@pytest.fixture
def meminfo(tmp_path, monkeypatch):
    f = tmp_path / "meminfo"
    f.write_text("MemTotal:       65536000 kB\nMemFree:         1024000 kB\nMemAvailable:   40960000 kB\n"
                 "Active(anon):      123 kB\nHugePages_Total:       0\nSwapTotal:       2097152 kB\nSwapFree:        2097152 kB\n")
    monkeypatch.setattr(hw, "MEMINFO", f)
    return f


# ---------- nvidia-smi ----------

def test_the_gpu_readings(smi):
    assert hw.gpu_sample() == [[18400.0, 250.5, 61.0, 97.0, 1695.0]]
    assert hw.gpu_memory_used(5) == [18400]
    assert hw.gpu_memory_total() == 24576
    assert hw.gpu_processes() == (18400, [(1234, "C", "llama-server", 18000), (2345, "C+G", "firefox", 400)])
    assert hw.gpu_status()[0]["name"] == "NVIDIA GeForce RTX 3090" and hw.gpu_status()[0]["fan"] == "43"
    assert hw.gpu_inventory() == [{"name": "NVIDIA GeForce RTX 3090", "driver": "575.57.08", "vram": "24576 MiB",
                                   "power_limit": "370.00 W", "pcie_gen_max": "4", "pcie_width": "16",
                                   "vbios": "94.02"}]
    assert hw.cuda_driver_version() == "12.9"


def test_the_callers_see_the_same_readings(smi, monkeypatch, tmp_path):
    monkeypatch.setattr(runner, "_served", lambda pid, groups: pid == 1234)
    assert runner.gpu_processes() == (18400, [(1234, "C", "llama-server", 18000), (2345, "C+G", "firefox", 400)])
    assert runner.foreign_vram(tmp_path) == (400, [("firefox", 400)])
    assert explore.vram_used_mib() == 18400
    assert explore_plan._gpu(tmp_path) == (24576, 400, 18000)
    g = machine.gpus()[0]
    assert (g["util"], g["mem_used_gib"], g["mem_total_gib"], g["fan"]) == (97.0, 18400 / 1024, 24, 43.0)
    env = configs.environment()
    assert env["gpus"][0]["vram"] == "24576 MiB" and env["cuda_driver"] == "12.9"


def test_without_nvidia_smi_each_caller_does_what_it_did(no_smi, tmp_path):
    with pytest.raises(FileNotFoundError):
        hw.gpu_sample()
    assert hw.gpu_inventory() is None and hw.cuda_driver_version() is None
    assert runner.gpu_processes() == (None, [])
    assert runner.foreign_vram(tmp_path) == (None, [])
    assert explore.vram_used_mib() is None
    assert machine.gpus() == []
    assert "gpus" not in configs.environment() and "cuda_driver" not in configs.environment()
    with pytest.raises(FileNotFoundError):   # the planner needs the card: it stops instead of guessing
        explore_plan._gpu(tmp_path)


def test_what_a_failing_nvidia_smi_prints_is_never_a_reading(failing_smi, tmp_path):
    assert hw.gpu_inventory() is None and hw.cuda_driver_version() is None
    assert "gpus" not in configs.environment() and "cuda_driver" not in configs.environment()
    assert runner.gpu_processes() == (None, [])
    assert explore.vram_used_mib() is None
    m = machine.hardware()   # the rest of the machine is still read, and the page is told why the GPU is not
    assert m["gpus"] == [] and "Driver/library version mismatch" in m["gpu_error"] and m["ram"]["total_gib"] > 0


def test_a_sampler_without_nvidia_smi_still_reads_memory(no_smi, meminfo):
    s = runner.Sampler()
    s.every = 0.01
    s.start()
    s.stop()
    assert s.vram is None and s.ram == (65536000 - 40960000) // 1024


# ---------- /proc/meminfo ----------

def test_meminfo(meminfo):
    assert hw.meminfo_kib()["MemTotal"] == 65536000 and hw.meminfo_kib()["HugePages_Total"] == 0
    assert hw.meminfo_mib()["MemAvailable"] == 40000
    assert hw.ram_used_mib() == 24000


def test_the_callers_read_the_same_memory(meminfo):
    assert explore.system_ram_used_mib() == 24000
    assert machine.meminfo()["MemTotal"] == 64000
    assert configs.environment()["mem_gib"] == round(65536000 / 2**20, 1)


def test_without_meminfo_the_callers_leave_it_out(tmp_path, monkeypatch):
    monkeypatch.setattr(hw, "MEMINFO", tmp_path / "missing")
    assert explore.system_ram_used_mib() is None
    assert "mem_gib" not in configs.environment()


# ---------- /sys/class/hwmon ----------

def chip(root: Path, n: int, name: str, sensors: dict):
    d = root / f"hwmon{n}"
    d.mkdir(parents=True)
    (d / "name").write_text(name + "\n")
    for i, (label, millidegrees) in enumerate(sensors.items(), 1):
        (d / f"temp{i}_input").write_text(f"{millidegrees}\n")
        if label:
            (d / f"temp{i}_label").write_text(label + "\n")


def test_temperatures_follow_the_chip_names_in_site_toml(tmp_path, monkeypatch):
    hwmon = tmp_path / "hwmon"
    chip(hwmon, 0, "coretemp", {"Package id 0": 61000, "Core 0": 55000})
    chip(hwmon, 1, "nvme", {"Composite": 40000})
    chip(hwmon, 2, "nvme", {"Composite": 47500, "Sensor 1": 52000})
    chip(hwmon, 3, "jc42", {None: 38000})
    chip(hwmon, 4, "jc42", {None: 41000})
    chip(hwmon, 5, "acpitz", {None: 99000})
    monkeypatch.setattr(hw, "HWMON", hwmon)
    monkeypatch.setenv("EVALKIT_ROOT", str(tmp_path / "root"))
    assert hw.temperatures() == {"cpu": 61.0, "ssd": 52.0, "ram": 41.0}
    assert machine.temps() == {"cpu": 61.0, "ssd": 52.0, "ram": 41.0}
    (tmp_path / "root").mkdir()
    text = (CHECKOUT / "site.toml").read_text().replace('ram = "jc42"', 'ram = "acpitz"')
    (tmp_path / "root" / "site.toml").write_text(text)
    assert hw.temperatures()["ram"] == 99.0
    assert site_config.get().hwmon_ram == "acpitz"


def test_without_sensors_the_temperatures_are_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(hw, "HWMON", tmp_path / "none")
    assert hw.temperatures() == {"cpu": None, "ssd": None, "ram": None}


# ---------- one module ----------

HW_ONLY = ("nvidia-smi", "/proc/meminfo", "/sys/class/hwmon")


def test_only_hw_py_names_nvidia_smi_meminfo_or_hwmon():
    import ast
    code = [*CHECKOUT.glob("evalkit/**/*.py"), *CHECKOUT.glob("dashboard/*.py"), *CHECKOUT.glob("tools/*.py")]
    for p in code:
        if p.name == "hw.py":
            continue
        tree = ast.parse(p.read_text())
        prose = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in prose:
                assert not any(s in n.value for s in HW_ONLY), f"{p.relative_to(CHECKOUT)}:{n.lineno} {n.value!r}"
