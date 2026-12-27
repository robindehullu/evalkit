"""evalkit backup: the archive holds the database and the judging, and no failure passes for a backup."""
import sqlite3
import subprocess
from datetime import datetime, timedelta

import pytest

from conftest import new_db
from evalkit import backup, cli

T0 = datetime(2026, 12, 27, 4, 0, 0)


def name(t):
    return f"evalkit-{t.strftime(backup.STAMP)}.tar.zst"


@pytest.fixture
def out(tmp_path, monkeypatch):
    """A root with a database and a judge batch, whose backup folder counts as another disk."""
    root = tmp_path / "root"
    new_db(root / "data" / "evalkit.sqlite").close()
    (root / "data" / "judge" / "b1").mkdir(parents=True)
    (root / "data" / "judge" / "b1" / "grades.jsonl").write_text("{}\n")
    (root / "site.toml").write_text((backup.paths.CHECKOUT / "site.toml").read_text())
    (root / "site.local.toml").write_text(f'[backup]\ndir = "{tmp_path}/out"\n')
    monkeypatch.setenv("EVALKIT_ROOT", str(root))
    monkeypatch.setattr(backup, "same_disk", lambda a, b: False)
    (tmp_path / "out").mkdir()
    return tmp_path / "out"


def test_a_backup_holds_what_an_open_writer_committed(out, tmp_path):
    con = sqlite3.connect(backup.paths.db_path())
    con.execute("INSERT INTO meta (key, value) VALUES ('t', 'committed')")
    con.commit()
    con.execute("UPDATE meta SET value = 'not committed' WHERE key = 't'")   # a run in the middle of a write
    archive, gone = backup.run(T0)
    con.close()
    assert ([f.name for f in out.iterdir()], gone) == ([name(T0)], [])
    subprocess.run(["tar", "--zstd", "-xf", archive, "-C", tmp_path], check=True)
    got = sqlite3.connect(tmp_path / "evalkit.sqlite")
    assert got.execute("SELECT value FROM meta WHERE key = 't'").fetchone() == ("committed",)
    assert got.execute("PRAGMA journal_mode").fetchone() == ("wal",)   # as the database evalkit made
    got.close()
    assert (tmp_path / "judge" / "b1" / "grades.jsonl").read_text() == "{}\n"


def test_a_missing_folder_is_refused_and_not_made(out):
    out.rmdir()
    with pytest.raises(SystemExit, match="evalkit backup: .*is its disk mounted"):
        cli.main(["backup"])
    assert not out.exists()


def test_no_folder_set_is_refused(out):
    (backup.paths.root() / "site.local.toml").unlink()
    with pytest.raises(backup.BackupError, match="no backup folder"):
        backup.run()


def test_the_databases_own_disk_is_refused(out, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setenv("EVALKIT_ROOT", str(out.parent / "root"))
    with pytest.raises(backup.BackupError, match="same disk"):
        backup.run()


@pytest.mark.parametrize("broken", ["_verify", "snapshot"])
def test_a_failed_backup_leaves_no_archive_and_deletes_none(out, monkeypatch, broken):
    old = [name(T0 - timedelta(days=1, hours=h)) for h in range(3)]
    for n in old:
        (out / n).touch()

    def fail(*a):
        raise backup.BackupError("broken")
    monkeypatch.setattr(backup, broken, fail)
    with pytest.raises(backup.BackupError, match="broken"):
        backup.run(T0)
    assert sorted(f.name for f in out.iterdir()) == sorted(old)


def test_an_archive_that_differs_from_the_snapshot_is_found(out, tmp_path):
    archive, _ = backup.run(T0)
    (tmp_path / "other").write_text("x")
    with pytest.raises(backup.BackupError, match="does not hold"):
        backup._verify(archive, tmp_path / "other")
    archive.write_bytes(archive.read_bytes()[:-100])
    with pytest.raises(backup.BackupError, match="does not hold"):
        backup._verify(archive, tmp_path / "root" / "data" / "evalkit.sqlite")


def test_older_archives_are_thinned_and_other_files_stay(out):
    (out / "notes.txt").touch()
    (out / name(T0 - timedelta(hours=1))).touch()
    archive, gone = backup.run(T0)
    assert gone == [name(T0 - timedelta(hours=1))]
    assert sorted(f.name for f in out.iterdir()) == [archive.name, "notes.txt"]


def test_keep_the_newest_per_day_week_and_month():
    days = [T0 - timedelta(days=d) for d in range(800)]
    got = backup.keep([name(t) for t in days] + [name(t - timedelta(hours=1)) for t in days])
    daily = {name(t) for t in days[:14]}
    weekly = {name(T0 - timedelta(days=7 * w)) for w in range(8)}   # T0 is a Sunday, the last day of its week
    ends = [T0] + [t for t in days if (t + timedelta(days=1)).day == 1][:11]
    assert got == daily | weekly | {name(t) for t in ends}


def test_archives_from_before_a_gap_are_kept():
    """A machine that was off for a year does not lose its last backups to the first new one."""
    old = [name(T0 - timedelta(days=400 + d)) for d in range(5)]
    assert backup.keep([name(T0), *old]) == {name(T0), *old}
