"""`evalkit backup`: a copy of what git does not hold (the database and data/judge) on another disk, in one archive
`evalkit-<date>-<time>.tar.zst` in the folder site.local.toml names ([backup] dir). It is safe while a run writes:
SQLite's own backup makes the snapshot. An archive gets its name only after it was read back and matched, and only
then are older archives thinned out (`keep`).

It opens the database without checking its schema, so a database that waits for a migration is backed up too."""
import hashlib
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from datetime import datetime
from pathlib import Path

from . import paths, site_config

NAME = re.compile(r"evalkit-(\d{4}-\d\d-\d\d-\d{6})\.tar\.zst")
STAMP = "%Y-%m-%d-%H%M%S"
DB = "evalkit.sqlite"
JUDGE = "judge"
# How many days, weeks and months with a backup keep their newest one.
DAYS, WEEKS, MONTHS = 14, 8, 12


class BackupError(Exception):
    """No backup was made."""


def folder() -> Path:
    """The folder the archives go to. It is never made here: one that is missing usually means its disk is not
    mounted, and making it would put the backups on the system disk."""
    name = site_config.get().backup_dir
    if not name:
        raise BackupError("no backup folder: set `dir` under [backup] in site.local.toml")
    d = Path(name).expanduser()
    if not d.is_dir():
        raise BackupError(f"{d} does not exist: is its disk mounted? Make the folder yourself the first time")
    return d


def same_disk(a: Path, b: Path) -> bool:
    """Whether two paths are on one file system."""
    return a.stat().st_dev == b.stat().st_dev


def keep(names) -> set:
    """The archives to keep: the newest of each of the last DAYS days, WEEKS weeks and MONTHS months that have one."""
    dated = sorted(((datetime.strptime(NAME.fullmatch(n)[1], STAMP), n) for n in names), reverse=True)
    out = set()
    for period, count in ((lambda t: t.date(), DAYS), (lambda t: t.isocalendar()[:2], WEEKS),
                          (lambda t: (t.year, t.month), MONTHS)):
        newest = {}
        for t, n in dated:
            newest.setdefault(period(t), n)
        out.update(list(newest.values())[:count])
    return out


def _sha(stream) -> str:
    return hashlib.file_digest(stream, "sha256").hexdigest()


def snapshot(src: Path, dst: Path):
    """Copy the database at src to dst while others may write to it, and check the copy."""
    with closing(sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=60)) as a, closing(sqlite3.connect(dst)) as b:
        a.backup(b)
        found = b.execute("PRAGMA integrity_check").fetchone()[0]
    if found != "ok":
        raise BackupError(f"the snapshot of {src} is damaged: {found}")


def _verify(archive: Path, snap: Path):
    """The database in the archive is the snapshot, byte for byte."""
    with open(snap, "rb") as f:
        want = _sha(f)
    with subprocess.Popen(["tar", "--zstd", "-xOf", str(archive), DB], stdout=subprocess.PIPE) as p:
        got = _sha(p.stdout)
    if p.returncode or got != want:
        raise BackupError(f"{archive} does not hold the snapshot it was made from")


def run(now: datetime | None = None) -> tuple[Path, list]:
    """Make a backup; returns the archive and the names of the older ones it deleted."""
    src, out = paths.db_path(), folder()
    if not src.is_file():
        raise BackupError(f"no database at {src}")
    if same_disk(src, out):
        raise BackupError(f"{out} is on the same disk as the database")
    archive = out / f"evalkit-{(now or datetime.now()).strftime(STAMP)}.tar.zst"
    part = archive.with_name(archive.name + ".part")
    with tempfile.TemporaryDirectory(prefix="evalkit-backup-") as tmp:
        stage = Path(tmp)
        snapshot(src, stage / DB)
        members = [DB]
        if (src.parent / JUDGE).is_dir():
            shutil.copytree(src.parent / JUDGE, stage / JUDGE)
            members.append(JUDGE)
        try:
            r = subprocess.run(["tar", "--zstd", "-cf", str(part), "-C", tmp, *members], capture_output=True, text=True)
            if r.returncode:
                raise BackupError(f"tar failed: {r.stderr.strip()}")
            with open(part, "rb") as f:
                os.fsync(f.fileno())
            _verify(part, stage / DB)
            part.rename(archive)
        finally:
            part.unlink(missing_ok=True)
    names = {f.name for f in out.iterdir() if NAME.fullmatch(f.name)}
    gone = sorted(names - keep(names) - {archive.name})
    for n in gone:
        (out / n).unlink()
    return archive, gone
