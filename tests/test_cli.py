"""Command-line pieces that can be checked without the real database."""
import sqlite3
import subprocess

from evalkit import cli


def test_ui_command_line_is_accepted_by_datasette(tmp_path):
    db = tmp_path / "evalkit.sqlite"
    sqlite3.connect(db).execute("CREATE TABLE t (x)").connection.close()
    argv = cli.datasette_argv(db, 8001)
    # --get answers one request and exits instead of serving: it checks the arguments datasette would get
    r = subprocess.run([*argv, "--get", "/-/versions.json"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
