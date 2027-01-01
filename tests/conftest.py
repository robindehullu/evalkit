"""Shared test setup: the checkout under test comes first on sys.path, temporary files live in RAM, tests never open
the live database, and the run-path tests (marked `slow`) can be left out with `-m "not slow"`."""
import contextlib
import os
import shutil
import signal
import socket
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))   # the editable install may point at another checkout (a worktree's main repo)

# Every test builds SQLite databases, and each commit waits for the disk. On tmpfs it does not: the suite runs about
# twice as fast. Set here, before pytest makes its temporary directory, and in TMPDIR for child processes. An explicit
# TMPDIR wins.
if "TMPDIR" not in os.environ and os.access("/dev/shm", os.W_OK):
    os.environ["TMPDIR"] = tempfile.tempdir = "/dev/shm"

# evalkit reads its yaml files with yaml.safe_load, which is pure Python. libyaml's loader builds the same objects about
# nine times as fast, and the tests read the repo's tasks again and again.
if yaml.__with_libyaml__:
    yaml.safe_load = lambda stream: yaml.load(stream, yaml.CSafeLoader)


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: runs real `evalkit run` processes against a stub server (seconds each)")


TMP = None   # pytest's tmp_path_factory, for helpers that are not fixtures (set before any test runs)


@pytest.fixture(autouse=True, scope="session")
def never_open_the_live_database(tmp_path_factory):
    """Refuse to open any data/evalkit.sqlite that is not under pytest's temporary directory: a test that reaches the
    live database by accident fails instead of migrating it. (Child processes are not covered; tests give them a
    temporary EVALKIT_ROOT.)"""
    global TMP
    TMP = tmp_path_factory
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


def new_db(path):
    """A connection to a new database at path, at this code's schema: what `migrations.migrated(path)` makes, copied
    from one this test process made once. Use migrated itself only to test the migrations."""
    from evalkit import db, migrations
    template = TMP.getbasetemp() / "new-db" / "e.sqlite"
    if not template.exists():
        template.parent.mkdir()
        migrations.migrated(template).close()
    assert not path.exists(), f"{path} exists: open it with db.connect"
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(template, path)
    return db.connect(path)


def write_yaml(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data))


@pytest.fixture
def queue_root(tmp_path, monkeypatch):
    """A throwaway evalkit root with its own database and so its own queue (evalkit.runqueue pointed at it), and a few
    suites, configs and a study of its own, so queue tests do not depend on what the repo happens to hold.

    configs `a` and `b` need the same model server (one `command`, two sampling temperatures), `o` another, `x` an
    llama-swap style endpoint; `old` is archived. Studies: `grid`."""
    from evalkit import runqueue
    for name in ("s1", "s2", "ok", "bad", "open", "slow"):   # a task of the repo: run_root links tasks/ in
        write_yaml(tmp_path / "suites" / f"{name}.yaml", {"description": name, "tasks": ["math.divisible_3_or_5_not_7"]})
    server = {"engine": "command", "command": STUB_COMMAND, "port": 5998}
    write_yaml(tmp_path / "configs" / "a.yaml", {**server, "sampling": {"temperature": 0.1}})
    write_yaml(tmp_path / "configs" / "b.yaml", {**server, "sampling": {"temperature": 0.7}})
    write_yaml(tmp_path / "configs" / "o.yaml", {**server, "port": 5997})
    write_yaml(tmp_path / "configs" / "x.yaml", {"engine": "external", "url": "http://127.0.0.1:1/v1", "served_model": "m"})
    write_yaml(tmp_path / "configs" / "base.yaml", {"engine": "llama-server", "build": "/none/llama-server",
                                                    "model": {"file": "/none/m.gguf"}, "settings": {"context": 8192}})
    write_yaml(tmp_path / "configs" / "archive" / "old.yaml", {**server, "archived": "replaced by a"})
    write_yaml(tmp_path / "explore" / "grid.yaml", {"description": "the base setup", "groups": {"g": {"base": "base"}}})
    new_db(tmp_path / "data" / "evalkit.sqlite").close()
    monkeypatch.setattr(runqueue, "ROOT", tmp_path)
    monkeypatch.setattr(runqueue, "LOGDIR", tmp_path / "data" / "logs")
    monkeypatch.delenv(runqueue.ITEM_ENV, raising=False)
    return runqueue


@pytest.fixture(autouse=True)
def no_decode_prompts(monkeypatch):
    """A test root has no suites, so studies in tests ask no decode prompts unless a test sets
    `explore.speed_prompts` (test_explore_decode tests the real one)."""
    from evalkit import explore
    monkeypatch.setattr(explore, "speed_prompts", lambda root: [])


@pytest.fixture(autouse=True)
def quick_server_polls(monkeypatch):
    """A stub server is up in a tenth of a second; evalkit asks a real one every two seconds whether it is ready."""
    from evalkit import runner
    monkeypatch.setattr(runner, "READY_POLL_S", 0.02)
    monkeypatch.setattr(runner, "STOP_POLL_S", 0.02)


@pytest.fixture(autouse=True)
def no_gpu_readings(monkeypatch):
    """Tests see a machine without nvidia-smi: each real reading takes tens of ms and says what else the GPU is doing.
    test_hw overrides this fixture; a test that needs a reading sets the function of hw it is about."""
    from evalkit import hw

    def missing(*args, timeout):
        raise FileNotFoundError("nvidia-smi")
    monkeypatch.setattr(hw, "_smi", missing)


@pytest.fixture(autouse=True)
def no_worker_processes(monkeypatch):
    """No test starts a real queue worker: the queue's own starts (add, requeue, resume ...) go to a Spawned."""
    from evalkit import runqueue
    monkeypatch.setattr(runqueue, "_spawn", Spawned(runqueue._spawn))


class Spawned:
    """runqueue._spawn in tests: counts the workers the queue starts by itself (add, requeue, resume ...) and starts
    none, until a test's worker runs (Worker.start): from then on `then` starts each as a thread, as the real one
    would. `real` is the real _spawn."""

    def __init__(self, real):
        self.real, self.calls, self.then = real, 0, None

    def __call__(self):
        self.calls += 1
        if self.then:
            self.then()


def queue_db(rq):
    """A plain connection to the queue's database, for what only the worker or another process writes."""
    con = sqlite3.connect(rq.db_file(), isolation_level=None)
    con.row_factory = sqlite3.Row
    return con


def set_item(rq, iid, **cols):
    """Put an item into a state only the worker produces: columns of queue_item (state, pid, stop_asked ...)."""
    con = queue_db(rq)
    con.execute(f"UPDATE queue_item SET {', '.join(f'{k} = ?' for k in cols)} WHERE id = ?", (*cols.values(), iid))
    con.close()


def hold_lease(rq, resource="gpu", purpose="run", pid=None, expires_in=60.0, **cols):
    """A lease row as another process would hold it (pid: by default this test's parent, a live process)."""
    now = time.time()
    con = queue_db(rq)
    con.execute("INSERT OR REPLACE INTO lease (resource, holder_pid, purpose, queue_item_id, run_id, explore_run_id,"
                " acquired_at, renewed_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (resource, pid or os.getppid(), purpose, cols.get("queue_item_id"), cols.get("run_id"),
                 cols.get("explore_run_id"), now, now, now + expires_in))
    con.close()


def drop_lease(rq, resource="gpu"):
    con = queue_db(rq)
    con.execute("DELETE FROM lease WHERE resource = ?", (resource,))
    con.close()


class Worker:
    """The queue worker (`runqueue.work`) running in threads of the test, on the throwaway queue of `queue_root`. Once
    started, the workers the queue starts by itself (runqueue._spawn) are threads too. Each thread's return value is
    in `results`; `code` stands in for the checkout's code state (runqueue._code)."""

    def __init__(self, rq):
        self.rq, self.stopping, self.threads, self.results = rq, threading.Event(), [], []
        self.code = lambda: "the code"

    @property
    def thread(self):
        return self.threads[-1] if self.threads else None

    def start(self, poll=0.02):
        self.rq._spawn.then = lambda: self._thread(poll)
        return self._thread(poll)

    def _thread(self, poll):
        def run():
            self.results.append(self.rq.work(poll=poll, stop_when=self.stopping, code=lambda: self.code()))
        t = threading.Thread(target=run, daemon=True)
        self.threads.append(t)
        t.start()
        return self

    def gone(self, limit=10):
        """Wait until every worker thread has ended."""
        for t in list(self.threads):
            t.join(timeout=limit)
            assert not t.is_alive(), "a worker is still running"

    def stop(self):
        """End the workers. A run that is still going would outlive the test, and a worker may be starting one right
        now, so look again until every worker has ended."""
        self.stopping.set()
        end = time.time() + 15
        while alive := [t for t in self.threads if t.is_alive()]:
            assert time.time() < end, "a worker is still running"
            for x in self.rq.read()["items"]:
                if x["state"] == "running" and self.rq.alive(x.get("pid")):
                    with contextlib.suppress(ProcessLookupError):   # it ended meanwhile
                        os.killpg(x["pid"], signal.SIGKILL)
            alive[0].join(timeout=0.02)

    def item(self, iid):
        return next(x for x in self.rq.read()["items"] if x["id"] == iid)

    def wait(self, iid, *states, limit=30):
        t = time.time()
        while self.item(iid)["state"] not in states:
            assert time.time() - t < limit, f"item {iid} is {self.item(iid)['state']}, not {states}"
            time.sleep(0.01)
        return self.item(iid)

    def wait_until(self, what, ok, limit=30):
        t = time.time()
        while not ok():
            assert time.time() - t < limit, f"timed out waiting for {what}"
            time.sleep(0.01)

    def log(self, iid):
        return (self.rq.LOGDIR / f"queue-item-{iid}.log").read_text()


SUDO = f"""#!{sys.executable}
import json, sys
from pathlib import Path
here = Path(__file__).parent
args = sys.argv[1:]
if (here / "refuse").exists():
    sys.exit(1)
if "-S" in args and sys.stdin.readline() != "right horse\\n":
    sys.exit("Sorry, try again.")
(here / "sudo-args").write_text(json.dumps(args))
unit = next(a.split("=", 1)[1] for a in args if a.startswith("--unit="))
(here / "units" / f"{{unit}}.path").write_text("")
"""


@pytest.fixture
def sudo(tmp_path, monkeypatch):
    """A stand-in for sudo: no test asks for a password or can power anything off. Its folder: `sudo-args` is what it
    was last asked, `units` holds the unit files systemd-run would make, `refuse` makes it fail. The one password it
    takes on its standard input is "right horse"."""
    from evalkit import poweroff
    here = tmp_path / "sudo"
    (here / "units").mkdir(parents=True)
    script = here / "sudo"
    script.write_text(SUDO)
    script.chmod(0o700)
    monkeypatch.setattr(poweroff, "SUDO", str(script))
    monkeypatch.setattr(poweroff, "UNITS", here / "units")
    return here


@pytest.fixture
def queue_worker(queue_root):
    w = Worker(queue_root)
    yield w
    w.stop()


def serve(httpd):
    """Serve httpd from a daemon thread and return it. It checks for shutdown() every 10 ms, not the default 0.5 s,
    which every test that stops its server would otherwise wait out."""
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    return httpd


_ports = []   # the sockets that hold the ports free_port gave out, until this test process ends


def free_port():
    """A port for a server that starts later, kept for it: a socket stays bound to it without listening, so no other
    program is given it meanwhile, and a connection to it is refused. Only a server that sets SO_REUSEADDR can take
    it, which every http.server does."""
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", 0))
    _ports.append(s)
    return s.getsockname()[1]


def listening(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


# One harness task of every kind, by what differs in how it is asked: an agent with its whole history and one with a
# shortened history, a program and a document asked with the whole context and with what the prompt leaves of it
AGENT, AGENT_COMPACT = "agent.fix_inventory_order_bugs", "agent.fix_spreadsheet_engine"
PROGRAM, PROGRAM_FITTED = "hard_coding.domino_tilings_huge_n", "hard_coding.count_strings_avoiding_substrings"
DOCUMENT, DOCUMENT_FITTED = "long_context.contract_recall_1000_clauses", "long_context.contract_recall_harder"


def harness_task(task_id):
    """The task.yaml of a harness task of the repo, as harness.run takes it."""
    from evalkit import harness, tasks
    return tasks.read_spec(harness.task_folder(ROOT, {"id": task_id}), ROOT)


def answer_harness(monkeypatch, post):
    """Let post(path, body) stand in for the model server (http://127.0.0.1:9) of a harness task (harness.run): it gets
    the chat requests and the token routes."""
    from evalkit import runner, stream

    def path(url):
        return url.removeprefix("http://127.0.0.1:9")
    monkeypatch.setattr(stream, "ask", lambda url, body, deadline, worked=False: stream.Read(post(path(url), body)))
    monkeypatch.setattr(runner, "_post", lambda url, body, timeout: post(path(url), body))
