"""Which evalkit code produced a result: the git commit, and whether that code had uncommitted changes.

Only the code that can change an answer or a measurement counts (CODE_PATHS), site.toml included: it holds the
default port, host and model lists (site.local.toml, which git ignores, does not count). Tasks, suites and configs are not in it: they have versions of their
own in the database.
"""
import hashlib
import subprocess
from pathlib import Path

from .paths import CHECKOUT   # the code that runs, wherever EVALKIT_ROOT puts the data

CODE_PATHS = ("evalkit", "harnesses", "servers", "pyproject.toml", "uv.lock", "site.toml")


def _git(root: Path, *args) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True)


def code_state(root: Path = CHECKOUT) -> dict:
    """{commit, dirty, diff_sha} of the evalkit checkout at `root` (default: the one this module runs from).

    commit: short HEAD, or None outside git. dirty: 1 when CODE_PATHS differ from HEAD (tracked changes or untracked
    files), 0 when they don't, None outside git. diff_sha: sha256 of those changes (the diff and the untracked files'
    names and contents), so two runs made with the same uncommitted code can be told apart from others; None when clean.
    """
    head = _git(root, "rev-parse", "--short", "HEAD")
    if head.returncode != 0:
        return {"commit": None, "dirty": None, "diff_sha": None}
    diff = _git(root, "diff", "--binary", "HEAD", "--", *CODE_PATHS).stdout
    untracked = _git(root, "ls-files", "-z", "--others", "--exclude-standard", "--", *CODE_PATHS).stdout
    if not diff and not untracked:
        return {"commit": head.stdout.decode().strip(), "dirty": 0, "diff_sha": None}
    h = hashlib.sha256(diff)
    for name in sorted(n for n in untracked.split(b"\0") if n):
        h.update(b"\0untracked\0" + name + b"\0")
        p = root / name.decode()
        if p.is_file():
            h.update(p.read_bytes())
    return {"commit": head.stdout.decode().strip(), "dirty": 1, "diff_sha": h.hexdigest()}
