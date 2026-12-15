"""Shared test setup: the checkout under test comes first on sys.path, tests never open the live database, and the
run-path tests (marked `slow`) can be left out with `-m "not slow"`."""
import sqlite3
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))   # the editable install may point at another checkout (a worktree's main repo)


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: runs real `evalkit run` processes against a stub server (about a minute each)")


@pytest.fixture(autouse=True, scope="session")
def never_open_the_live_database(tmp_path_factory):
    """Refuse to open any data/evalkit.sqlite that is not under pytest's temporary directory: a test that reaches the
    live database by accident fails instead of migrating it. (Child processes are not covered; tests give them a
    temporary EVALKIT_ROOT.)"""
    real = sqlite3.connect
    tmp = Path(tmp_path_factory.getbasetemp()).resolve()

    def guarded(database, *a, **k):
        if isinstance(database, (str, Path)):
            name = str(database)
            p = Path(urlsplit(name).path if name.startswith("file:") else name).resolve()
            if p.name == "evalkit.sqlite" and p.parent.name == "data" and tmp not in p.parents:
                raise AssertionError(f"a test opened the live database {p}; build a temporary one instead")
        return real(database, *a, **k)

    sqlite3.connect = guarded
    yield
    sqlite3.connect = real
