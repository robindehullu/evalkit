"""Reading the queue changes nothing: `evalkit queue list`, the dashboard's read() and the lease lookups open the
database read-only, so they never checkpoint a write-ahead log another process left behind."""
import hashlib
import subprocess
import sys
from pathlib import Path

from evalkit import cli

REPO = Path(__file__).resolve().parent.parent

CRASHED_WRITER = """
import os, sqlite3, sys
con = sqlite3.connect(sys.argv[1], isolation_level=None)
con.execute("UPDATE queue_control SET changed_at = 1")
os._exit(0)   # dies without closing: its write stays in the -wal file, not yet in the database file
"""


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_reading_the_queue_changes_no_byte_of_the_database(queue_root, monkeypatch, capsys):
    rq = queue_root
    rq.add("s1", "a")
    path = rq.db_file()
    subprocess.run([sys.executable, "-c", CRASHED_WRITER, str(path)], check=True)
    wal = path.with_name(path.name + "-wal")
    before = digest(path), digest(wal)
    monkeypatch.setenv("EVALKIT_ROOT", str(rq.ROOT))
    assert rq.read()["items"] and rq.holder("gpu") is None and not rq.is_paused()
    cli.main(["queue", "list"])
    assert "s1" in capsys.readouterr().out
    assert (digest(path), digest(wal)) == before

