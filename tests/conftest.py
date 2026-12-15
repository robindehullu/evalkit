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


STUB_COMMAND = [sys.executable, str(ROOT / "tests" / "fake_server.py")]


def write_yaml(path, data):
    import yaml
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data))


@pytest.fixture
def queue_root(tmp_path, monkeypatch):
    """A throwaway evalkit root with its own queue (evalkit.runqueue pointed at it) and a few suites, configs and a
    study of its own, so queue tests do not depend on what the repo happens to hold.

    configs `a` and `b` need the same model server (one `command`, two sampling temperatures), `o` another, `x` an
    llama-swap style endpoint; `old` is archived. Studies: `grid`."""
    from evalkit import runqueue
    for name in ("s1", "s2", "ok", "bad", "held", "slow"):
        write_yaml(tmp_path / "suites" / f"{name}.yaml", {"description": name, "tasks": []})
    server = {"type": "command", "command": STUB_COMMAND, "port": 5998}
    write_yaml(tmp_path / "configs" / "a.yaml", {"endpoint": server, "sampling": {"temperature": 0.1}})
    write_yaml(tmp_path / "configs" / "b.yaml", {"endpoint": server, "sampling": {"temperature": 0.7}})
    write_yaml(tmp_path / "configs" / "o.yaml", {"endpoint": {**server, "port": 5997}})
    write_yaml(tmp_path / "configs" / "x.yaml", {"endpoint": {"type": "openai", "url": "http://127.0.0.1:1/v1", "model": "m"}})
    write_yaml(tmp_path / "configs" / "base.yaml", {"endpoint": {"type": "llama-server", "binary": "/none/llama-server",
                                                                 "model": "/none/m.gguf", "args": ["-c", "8192"]}})
    write_yaml(tmp_path / "configs" / "archive" / "old.yaml", {"endpoint": server, "archived": "replaced by a"})
    write_yaml(tmp_path / "explore" / "grid.yaml", {"groups": {"g": {"base": "base"}},
                                                    "axes": {"kv": {"f16": None, "q8": {"add": ["-ctk", "q8_0"]}}}})
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(runqueue, "ROOT", tmp_path)
    monkeypatch.setattr(runqueue, "QFILE", tmp_path / "data" / "run-queue.json")
    monkeypatch.setattr(runqueue, "LOCK", tmp_path / "data" / "run-queue.lock")
    monkeypatch.setattr(runqueue, "LOGDIR", tmp_path / "data" / "logs")
    monkeypatch.setattr(runqueue, "other_runs", lambda: [])   # whatever the real machine runs is not this queue's business
    return runqueue
