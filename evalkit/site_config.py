"""This machine's values: the default server port, the dashboard's port and disks, the hwmon chip names, where the hardware
history is, the model hash lists, the CUDA folder, the backup folder, the folder with the user's own configs, studies and
parallel tests (files_root). site.toml at the repo root holds defaults for all of them; site.local.toml beside it, which git
ignores, replaces the keys it names. This module is the only reader of both; every other module asks it.

The files are the ones in the root (paths.root()), else the ones in the checkout (a root made for a test has none). A
key missing from site.toml, and in either file an unknown key or a value of the wrong type, is a SiteError: a typo must
not become a default."""
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from . import paths

FILE = "site.toml"
LOCAL = "site.local.toml"
# table -> key -> type of its value
SCHEMA = {
    "server": {"host": str, "default_port": int},
    "dashboard": {"port": int, "disks": list},
    "hwmon": {"cpu": str, "ssd": str, "ram": str},
    "telemetry": {"url": str},
    "models": {"hash_lists": list},
    "cuda": {"home": str},
    "backup": {"dir": str},
    "files": {"dir": str},
}


class SiteError(Exception):
    """site.toml is missing, or it or site.local.toml is unreadable or does not match SCHEMA."""


@dataclass(frozen=True)
class Site:
    server_host: str
    server_port: int
    dashboard_port: int
    disks: tuple
    hwmon_cpu: str
    hwmon_ssd: str
    hwmon_ram: str
    telemetry_url: str
    model_hash_lists: tuple
    cuda_home: str
    backup_dir: str
    files_dir: str


def path() -> Path:
    """The site.toml in use: the root's, else the checkout's."""
    for d in (paths.root(), paths.CHECKOUT):
        if (d / FILE).is_file():
            return d / FILE
    raise SiteError(f"no {FILE} in {paths.root()} or {paths.CHECKOUT}")


def _read(text: str, where: str, partial: bool) -> dict:
    """The tables of one file, checked against SCHEMA; partial: it may leave out tables and keys."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise SiteError(f"{where}: {e}") from None
    problems = [f"unknown table [{t}]" for t in data if t not in SCHEMA]
    for table, keys in SCHEMA.items():
        got = data.get(table)
        if got is None and partial:
            continue
        if not isinstance(got, dict):
            problems.append(f"missing table [{table}]")
            continue
        problems += [f"[{table}] unknown key {k}" for k in got if k not in keys]
        for key, typ in keys.items():
            if key not in got:
                if not partial:
                    problems.append(f"[{table}] missing key {key}")
            elif not isinstance(got[key], typ) or isinstance(got[key], bool):
                problems.append(f"[{table}] {key} must be a {typ.__name__}")
            elif typ is list and not all(isinstance(x, str) for x in got[key]):
                problems.append(f"[{table}] {key} must be a list of strings")
    if problems:
        raise SiteError(f"{where}: " + "; ".join(problems))
    return data


def parse(text: str, where=FILE, local: str | None = None, local_where=LOCAL) -> Site:
    """The site's values from the text of site.toml and, when there is one, of site.local.toml."""
    data = _read(text, where, partial=False)
    if local is not None:
        for table, keys in _read(local, local_where, partial=True).items():
            data[table].update(keys)
    return Site(server_host=data["server"]["host"], server_port=data["server"]["default_port"],
                dashboard_port=data["dashboard"]["port"],
                disks=tuple(data["dashboard"]["disks"]), hwmon_cpu=data["hwmon"]["cpu"],
                hwmon_ssd=data["hwmon"]["ssd"], hwmon_ram=data["hwmon"]["ram"],
                telemetry_url=data["telemetry"]["url"],
                model_hash_lists=tuple(data["models"]["hash_lists"]), cuda_home=data["cuda"]["home"],
                backup_dir=data["backup"]["dir"], files_dir=data["files"]["dir"])


@lru_cache(maxsize=None)
def _load(file: Path, stamp: tuple, local: Path, local_stamp: tuple | None) -> Site:
    return parse(file.read_text(), str(file), local.read_text() if local_stamp else None, str(local))


def _stamp(f: Path) -> tuple:
    st = f.stat()
    return st.st_mtime_ns, st.st_size


def _site(f: Path) -> Site:
    """The values of a site.toml and the site.local.toml beside it, read again when either changes."""
    local = f.with_name(LOCAL)
    return _load(f, _stamp(f), local, _stamp(local) if local.is_file() else None)


def get() -> Site:
    """The site's values."""
    return _site(path())


def files_root(root: Path) -> Path:
    """The folder that holds configs/, the studies (explore/*.yaml) and parallel/ for a root: `dir` under [files], else
    the root itself. Everything else, explore/options and explore/text too, is always read from the root.

    Only the root's own site.toml counts, not the checkout's: a root made for a test has its own files. A folder without
    configs/ is a SiteError, because a sync that finds no configs retires them all."""
    root = Path(root)
    name = _site(root / FILE).files_dir if (root / FILE).is_file() else ""
    if not name:
        return root
    d = root / Path(name).expanduser()
    if not (d / "configs").is_dir():
        raise SiteError(f"[files] dir: {d} has no configs folder")
    return d
