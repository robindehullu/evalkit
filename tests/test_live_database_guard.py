"""A test that reaches for the live database fails instead of opening (and migrating) it."""
import sqlite3
from pathlib import Path

import pytest

from evalkit import migrations


@pytest.mark.parametrize("target", ["data/evalkit.sqlite", "/home/someone/bench/evalkit/data/evalkit.sqlite",
                                    "file:data/evalkit.sqlite?mode=ro"])
def test_opening_a_data_evalkit_sqlite_outside_the_temp_dir_is_refused(target):
    with pytest.raises(AssertionError, match="live database"):
        sqlite3.connect(target, uri=target.startswith("file:"))


def test_the_connect_helper_is_guarded_too():
    with pytest.raises(AssertionError, match="live database"):
        migrations.migrated(Path("data") / "evalkit.sqlite")


def test_a_temporary_database_of_the_same_name_is_fine(tmp_path):
    (tmp_path / "data").mkdir()
    con = migrations.migrated(tmp_path / "data" / "evalkit.sqlite")
    assert con.execute("SELECT COUNT(*) FROM task_version").fetchone()[0] == 0


def test_other_database_names_are_not_affected(tmp_path):
    sqlite3.connect(tmp_path / "other.sqlite").close()
    sqlite3.connect(":memory:").close()
