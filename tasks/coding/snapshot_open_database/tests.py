import os
import shutil
import sqlite3
import tempfile

from solution import snapshot


def database(mode="WAL"):
    """A folder and the connection of the program that has `source.db` in it open: row 1 is in the database file itself."""
    d = tempfile.mkdtemp(dir=".")
    app = sqlite3.connect(f"{d}/source.db", isolation_level=None)
    app.execute(f"PRAGMA journal_mode={mode}")
    app.execute("CREATE TABLE note (n INTEGER)")
    app.execute("INSERT INTO note VALUES (1)")
    app.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return d, app


def moved(d):
    """The rows of target.db, opened as the only file in another folder."""
    there = tempfile.mkdtemp(dir=".")
    shutil.copyfile(f"{d}/target.db", f"{there}/target.db")
    c = sqlite3.connect(f"{there}/target.db")
    assert c.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    return [n for n, in c.execute("SELECT n FROM note ORDER BY n")]


def test_newest_rows():
    d, app = database()
    app.execute("INSERT INTO note VALUES (2)")
    snapshot(f"{d}/source.db", f"{d}/target.db")
    assert moved(d) == [1, 2]


def test_while_a_reader_is_busy():
    d, app = database()
    reader = sqlite3.connect(f"{d}/source.db", isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT * FROM note").fetchall()
    app.execute("INSERT INTO note VALUES (2)")
    snapshot(f"{d}/source.db", f"{d}/target.db")
    assert moved(d) == [1, 2]


def test_while_a_write_is_not_committed():
    d, app = database()
    app.execute("INSERT INTO note VALUES (2)")
    app.execute("BEGIN IMMEDIATE")
    app.execute("INSERT INTO note VALUES (3)")
    snapshot(f"{d}/source.db", f"{d}/target.db")
    app.execute("COMMIT")
    assert moved(d) == [1, 2]
    assert [n for n, in app.execute("SELECT n FROM note ORDER BY n")] == [1, 2, 3]


def test_replaces_the_target():
    d, app = database()
    old = sqlite3.connect(f"{d}/target.db")
    old.execute("CREATE TABLE old (x)")
    old.commit()
    old.close()
    app.execute("INSERT INTO note VALUES (2)")
    snapshot(f"{d}/source.db", f"{d}/target.db")
    assert moved(d) == [1, 2]
    c = sqlite3.connect(f"{d}/target.db")
    assert c.execute("SELECT name FROM sqlite_master").fetchall() == [("note",)]


def test_the_program_carries_on():
    d, app = database()
    app.execute("INSERT INTO note VALUES (2)")
    snapshot(f"{d}/source.db", f"{d}/target.db")
    app.execute("INSERT INTO note VALUES (3)")
    assert app.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    assert os.path.exists(f"{d}/source.db")
    assert [n for n, in sqlite3.connect(f"{d}/source.db").execute("SELECT n FROM note ORDER BY n")] == [1, 2, 3]
    assert moved(d) == [1, 2]
