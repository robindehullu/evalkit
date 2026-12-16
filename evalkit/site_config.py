"""This machine's values (site.toml at the repo root): the default server port, the llama-swap URL, the dashboard's
port and disks, the hwmon chip names, the model hash lists. This module is the only reader of the file; every other
module asks it. site.toml is tracked in git, so a run's commit records the values the run used.

The file is the one in the root (paths.root()), else the one in the checkout (a root made for a test has none). A
missing key, an unknown key or a value of the wrong type is a SiteError: a typo must not become a default."""
import os
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from . import paths

FILE = "site.toml"
LLAMA_SWAP_ENV = "EVALKIT_LLAMA_SWAP"   # replaces [llama_swap] url, so a test never reaches the real llama-swap

# table -> key -> type of its value
SCHEMA = {
    "server": {"host": str, "default_port": int},
    "llama_swap": {"url": str},
    "dashboard": {"port": int, "disks": list},
    "hwmon": {"cpu": str, "ssd": str, "ram": str},
    "models": {"hash_lists": list},
}


class SiteError(Exception):
    """site.toml is missing, unreadable or does not match SCHEMA."""


@dataclass(frozen=True)
class Site:
    server_host: str
    server_port: int
    llama_swap_url: str
    dashboard_port: int
    disks: tuple
    hwmon_cpu: str
    hwmon_ssd: str
    hwmon_ram: str
    model_hash_lists: tuple


def path() -> Path:
    """The site.toml in use: the root's, else the checkout's."""
    for d in (paths.root(), paths.CHECKOUT):
        if (d / FILE).is_file():
            return d / FILE
    raise SiteError(f"no {FILE} in {paths.root()} or {paths.CHECKOUT}")


def parse(text: str, where="site.toml") -> Site:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise SiteError(f"{where}: {e}") from None
    problems = [f"unknown table [{t}]" for t in data if t not in SCHEMA]
    for table, keys in SCHEMA.items():
        got = data.get(table)
        if not isinstance(got, dict):
            problems.append(f"missing table [{table}]")
            continue
        problems += [f"[{table}] unknown key {k}" for k in got if k not in keys]
        for key, typ in keys.items():
            if key not in got:
                problems.append(f"[{table}] missing key {key}")
            elif not isinstance(got[key], typ) or isinstance(got[key], bool):
                problems.append(f"[{table}] {key} must be a {typ.__name__}")
            elif typ is list and not all(isinstance(x, str) for x in got[key]):
                problems.append(f"[{table}] {key} must be a list of strings")
    if problems:
        raise SiteError(f"{where}: " + "; ".join(problems))
    return Site(server_host=data["server"]["host"], server_port=data["server"]["default_port"],
                llama_swap_url=data["llama_swap"]["url"], dashboard_port=data["dashboard"]["port"],
                disks=tuple(data["dashboard"]["disks"]), hwmon_cpu=data["hwmon"]["cpu"],
                hwmon_ssd=data["hwmon"]["ssd"], hwmon_ram=data["hwmon"]["ram"],
                model_hash_lists=tuple(data["models"]["hash_lists"]))


@lru_cache(maxsize=None)
def _load(file: Path, mtime_ns: int, size: int) -> Site:
    return parse(file.read_text(), str(file))


def get() -> Site:
    """The site's values, read again when the file changes."""
    f = path()
    st = f.stat()
    return _load(f, st.st_mtime_ns, st.st_size)


def llama_swap_url() -> str:
    return os.environ.get(LLAMA_SWAP_ENV, get().llama_swap_url)
