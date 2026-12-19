"""Generate answers: suite x config x reps. Resumable: what is still to run comes from the to_run view."""
import contextlib
import http.client
import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import builds, code_state, configs, db, engines, graders, hw, paths, runqueue, site_config, structured, suites, tasks


class Sampler(threading.Thread):
    """Polls the GPU (memory, power, temperature, utilization, clock), system CPU and RAM, and the server's RSS
    while a request runs. Keeps peaks and averages; GPU energy is power integrated over time."""

    def __init__(self, pid=None, every=0.5):
        super().__init__(daemon=True)
        self.pid, self.every, self.stop_ev = pid, every, threading.Event()
        self.vram = self.rss = self.ram = self.temp = self.power_peak = None
        self.energy, self.n, self.sums = 0.0, 0, {"power": 0.0, "util": 0.0, "clock": 0.0}
        self.cpu0 = self._cpu()
        self.t0 = time.time()

    @staticmethod
    def _cpu():
        try:
            v = [int(x) for x in open("/proc/stat").readline().split()[1:]]
            return sum(v), v[3] + v[4]   # total, idle + iowait
        except (OSError, ValueError):
            return None

    def run(self):
        last = time.time()
        while not self.stop_ev.is_set():
            try:
                rows = hw.gpu_sample(timeout=5)
                now = time.time()
                mem, power = sum(r[0] for r in rows), sum(r[1] for r in rows)
                self.vram = max(self.vram or 0, int(mem))
                self.power_peak = max(self.power_peak or 0, power)
                self.temp = max(self.temp or 0, int(max(r[2] for r in rows)))
                self.energy += power * (now - last)
                last = now
                self.n += 1
                self.sums["power"] += power
                self.sums["util"] += sum(r[3] for r in rows) / len(rows)
                self.sums["clock"] += sum(r[4] for r in rows) / len(rows)
            except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
                pass
            try:
                self.ram = max(self.ram or 0, hw.ram_used_mib())
            except (OSError, KeyError, ValueError):
                pass
            if self.pid:
                try:
                    total, found = 0, False
                    for p in server_processes(self.pid) or [self.pid]:
                        try:
                            for line in open(f"/proc/{p}/status"):
                                if line.startswith("VmRSS"):
                                    total += int(line.split()[1]) // 1024
                                    found = True
                                    break
                        except OSError:
                            pass
                    if found:
                        self.rss = max(self.rss or 0, total)
                except OSError:
                    pass
            self.stop_ev.wait(self.every)

    def stop(self):
        self.stop_ev.set()
        self.join(5)

    def columns(self) -> dict:
        cpu1, cpu = self._cpu(), None
        if self.cpu0 and cpu1 and cpu1[0] > self.cpu0[0]:
            cpu = round(100 * (1 - (cpu1[1] - self.cpu0[1]) / (cpu1[0] - self.cpu0[0])), 1)
        avg = (lambda k: round(self.sums[k] / self.n, 1)) if self.n else (lambda k: None)
        return dict(vram_peak_mib=self.vram, rss_peak_mib=self.rss, ram_used_peak_mib=self.ram,
                    cpu_util_avg_pct=cpu, gpu_power_avg_w=avg("power"), gpu_power_peak_w=self.power_peak,
                    gpu_energy_j=round(self.energy, 1) if self.n else None, gpu_temp_peak_c=self.temp,
                    gpu_util_avg_pct=avg("util"), gpu_clock_avg_mhz=avg("clock"))


class AnswerError(Exception):
    """One answer could not be made. `kind` is what sample.error_kind records (db.ERROR_KINDS); the message is for
    people (sample.error_detail)."""
    kind = None


class ServerUnavailable(AnswerError):
    """The server is down, refused or dropped the connection, or answered HTTP 5xx."""
    kind = "server_down"


class AnswerTimeout(AnswerError):
    kind = "timeout"


class ContextFull(AnswerError):
    """The server refused the request because prompt and reply do not fit in its context."""
    kind = "token_limit"


class RequestRefused(AnswerError):
    """The server refused this request (HTTP 4xx) or sent a reply evalkit cannot read."""
    kind = "request"


class HarnessError(AnswerError):
    """An external harness ended the task with an error of its own (harness.run)."""
    kind = "harness"


CONTEXT_FULL_TYPES = ("exceed_context_size_error",)   # llama-server's `error.type` for a prompt that does not fit


# What a request to a model server can raise and answer_error can classify; an OSError that is none of its cases
# (FileNotFoundError, PermissionError) is a bug, and answer_error says so with None.
REQUEST_ERRORS = (AnswerError, OSError, http.client.HTTPException)


def answer_error(e: BaseException) -> AnswerError | None:
    """The AnswerError for an exception a request to a model server raised; None when it is not one (a bug)."""
    if isinstance(e, AnswerError):
        return e
    if isinstance(e, urllib.error.HTTPError):
        return (ServerUnavailable if e.code >= 500 else RequestRefused)(f"HTTP {e.code} {e.reason}")
    if isinstance(e, urllib.error.URLError):
        return (AnswerTimeout if isinstance(e.reason, TimeoutError) else ServerUnavailable)(f"{type(e).__name__}: {e}")
    if isinstance(e, TimeoutError):
        return AnswerTimeout(f"{type(e).__name__}: {e}")
    if isinstance(e, (ConnectionError, http.client.HTTPException)):
        return ServerUnavailable(f"{type(e).__name__}: {e}")
    return None


def _post(url, body, timeout):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as f:
            raw = f.read()
    except urllib.error.HTTPError as e:
        # the start of the server's own explanation (llama-swap: why a model would not start), which urllib's
        # HTTPError leaves out of its message
        try:
            text = e.read()[:2000]
        except OSError:
            text = b""
        detail = " ".join(text[:300].decode(errors="replace").split())
        msg = f"HTTP {e.code} {e.reason}" + (f": {detail}" if detail else "")
        if e.code >= 500:
            raise ServerUnavailable(msg) from None
        try:
            kind = (json.loads(text).get("error") or {}).get("type")
        except (ValueError, AttributeError):
            kind = None
        raise (ContextFull if kind in CONTEXT_FULL_TYPES else RequestRefused)(msg) from None
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        err = answer_error(e)
        if err is None:
            raise
        raise err from e
    try:
        return json.loads(raw)
    except ValueError:
        raise RequestRefused(f"the reply is not JSON: {raw[:200]!r}") from None


MAX_SERVER_ERRORS = 3   # answers in a row with error_kind server_down: the run stops (ServerDown)


class ServerDown(RuntimeError):
    """Several answers in a row failed with a server error: the run stops (status failed) instead of going on."""


class ServerStartError(RuntimeError):
    """The model server could not be started or made free: it exited, never became healthy, or the GPU stayed
    held."""


class PortBusy(ServerStartError):
    """Something already listens on the port evalkit would start its server on."""


def gpu_processes():
    """(total used MiB, [(pid, type, name, MiB)]) from nvidia-smi, graphics processes included; (None, []) without
    nvidia-smi."""
    try:
        return hw.gpu_processes(timeout=15)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None, []


FOREIGN_VRAM_WARN = 300   # MiB; headless, only the driver's own ~25 MiB is left outside the model servers


def _served(pid, groups) -> bool:
    """Does this process belong to a model server: one evalkit started, or one llama-swap runs, which is unloaded
    before evalkit starts its own (free_llama_swap)? evalkit starts each server in a session of its own, whose id is
    the server's pid and its process group (`groups`); a child the server puts in a group of its own (Strata's engine)
    stays in that session."""
    try:
        if os.getpgid(pid) in groups or os.getsid(pid) in groups:
            return True
        while pid > 1:
            stat = Path(f"/proc/{pid}/stat").read_text()
            if stat[stat.index("(") + 1:stat.rindex(")")] == "llama-swap":
                return True
            pid = int(stat[stat.rindex(")") + 1:].split()[1])   # its parent
    except (OSError, ValueError):   # the process is gone, or belongs to another user
        pass
    return False


def server_groups(datadir: Path) -> set[int]:
    """The process groups of the model servers evalkit started that may still run (table model_server)."""
    con = _servers_db(datadir)
    if con is None:
        return set()
    try:
        return {r["pid"] for r in con.execute("SELECT pid FROM model_server")}
    finally:
        con.close()


def foreign_vram(datadir: Path):
    """VRAM held by everything except model servers (desktop session, browsers, other tools, driver), and who holds
    it. Measured at run start: it decides whether a big model fits, and runs with a desktop session up are not
    comparable on speed and VRAM with headless ones."""
    total, procs = gpu_processes()
    if total is None:
        return None, []
    groups = server_groups(datadir)
    served = [_served(pid, groups) for pid, *_ in procs]
    others = [(n, m) for (_, _, n, m), s in zip(procs, served) if not s]
    mine = sum(m for (_, _, _, m), s in zip(procs, served) if s)
    return total - mine, sorted(others, key=lambda x: -x[1])


LLAMA_SWAP = site_config.llama_swap_url()


def free_llama_swap(url=LLAMA_SWAP, timeout=180) -> list[str]:
    """Unload llama-swap's models so a server evalkit starts itself fits on the GPU. llama-swap keeps its last model
    loaded for globalTTL (600 s in ~/llm/config.yaml), so a run right after a llama-swap run ran out of VRAM
    (2026-12-14). The queue runs one job at a time, so nothing of evalkit's is using that model. Returns what it
    unloaded; does nothing when llama-swap is not running or holds no model."""
    def running():
        with urllib.request.urlopen(url + "/running", timeout=5) as f:
            return [r.get("model", "?") for r in json.loads(f.read()).get("running") or []]
    try:
        models = running()
    except (urllib.error.URLError, OSError, ValueError):
        return []
    if not models:
        return []
    print(f"unloading llama-swap model(s) {', '.join(models)} to free the GPU", flush=True)
    req = urllib.request.Request(url + "/api/models/unload", data=b"", method="POST")
    with urllib.request.urlopen(req, timeout=60):
        pass
    t0 = time.time()
    while running():
        if time.time() - t0 > timeout:
            raise ServerStartError(f"llama-swap still holds {', '.join(running())} after {timeout}s")
        time.sleep(2)
    time.sleep(3)   # the model's server process exits and the driver frees its memory
    return models


def ensure_service(unit, url, timeout=60):
    """Start the systemd user service a config's endpoint needs (config `service:`, e.g. llama-swap.service) and
    wait until the endpoint answers. Does nothing when it already answers. The service is left running afterwards,
    and whether it starts at boot is not changed. (2026-12-15: llama-swap was not running after a reboot and four
    queue items failed with "Connection refused".)"""
    def answers():
        try:
            with urllib.request.urlopen(url.rstrip("/") + "/models", timeout=5):
                return True
        except urllib.error.HTTPError:
            return True   # something is listening; the run reports what is wrong with it
        except (urllib.error.URLError, OSError):
            return False
    if answers():
        return
    print(f"{url} does not answer: starting {unit}", flush=True)
    env = {"XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}", **os.environ}   # systemctl --user needs it
    r = subprocess.run(["systemctl", "--user", "start", unit], capture_output=True, text=True, timeout=120, env=env)
    if r.returncode:
        raise ServerStartError(f"could not start {unit}: {(r.stderr or r.stdout).strip()}")
    t0 = time.time()
    while not answers():
        if time.time() - t0 > timeout:
            raise ServerStartError(f"{unit} was started but {url} does not answer after {timeout}s; "
                               f"see journalctl --user -u {unit}")
        time.sleep(1)


_procs = {}                 # servers started by this process, so stopping one also reaps it


def _stop_pid(pid, wait=60):
    """Stop a server: its process group (SIGTERM, then SIGKILL after `wait` seconds), then what is left of its session,
    such as a child it put in a process group of its own (Strata's engine), the same way."""
    _stop_group(pid, wait)
    if isinstance(pid, int):
        _stop_session(pid, wait)


def _stop_group(pid, wait):
    p = _procs.pop(pid, None)
    try:
        os.killpg(pid, signal.SIGTERM)
    except (OSError, TypeError):
        return
    if p:
        try:
            p.wait(wait)
        except subprocess.TimeoutExpired:
            os.killpg(pid, signal.SIGKILL)
            p.wait()
        return
    t0 = time.time()
    while time.time() - t0 < wait:
        try:
            os.killpg(pid, 0)
        except OSError:
            return
        time.sleep(.5)
    with contextlib.suppress(OSError):
        os.killpg(pid, signal.SIGKILL)


def server_processes(pid) -> list[int]:
    """The live processes of a server evalkit started: its session (zombies left out). A child the server put in a
    process group of its own (Strata's engine, which holds the model) is one of them."""
    return _session(pid)


def _session(sid) -> list[int]:
    """The live processes of a session (zombies left out)."""
    out = []
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                stat = (d / "stat").read_text()
            except OSError:
                continue
            fields = stat[stat.rindex(")") + 2:].split()   # state, ppid, pgrp, session, ...
            if int(fields[3]) == sid and fields[0] != "Z":
                out.append(int(d.name))
    return out


def _stop_session(sid, wait):
    left = _session(sid)
    for p in left:
        with contextlib.suppress(OSError):
            os.kill(p, signal.SIGTERM)
    t0 = time.time()
    while left and time.time() - t0 < wait:
        time.sleep(.1)
        left = _session(sid)
    for p in left:
        with contextlib.suppress(OSError):
            os.kill(p, signal.SIGKILL)


def _servers_db(datadir: Path):
    """A connection to the database in datadir, for table model_server; None when there is no database."""
    path = Path(datadir) / "evalkit.sqlite"
    if not path.exists():
        return None
    con = sqlite3.connect(path, timeout=60, isolation_level=None)
    con.row_factory = sqlite3.Row
    return con


def kept(datadir: Path):
    """The server a --keep-server run left running ({pid, argv, env, config, log, since}: the row of table model_server
    that nobody holds), or None. A row whose process is gone is deleted."""
    con = _servers_db(datadir)
    if con is None:
        return None
    try:
        for r in con.execute("SELECT * FROM model_server WHERE holder_pid IS NULL ORDER BY kept_at DESC").fetchall():
            if not runqueue.group_alive(r["pid"]):
                con.execute("DELETE FROM model_server WHERE pid = ? AND holder_pid IS NULL", (r["pid"],))
                continue
            return {"pid": r["pid"], "argv": json.loads(r["argv"]), "env": json.loads(r["env"] or "{}"),
                    "config": r["config"], "log": r["log"], "since": r["kept_at"]}
        return None
    finally:
        con.close()


def _stop_rows(datadir: Path, orphans_only: bool) -> list:
    """Stop the servers nobody can use any more: those whose holder process is gone, and (unless orphans_only) the
    kept ones. Returns the configs of the servers stopped."""
    con = _servers_db(datadir)
    if con is None:
        return []
    stopped = []
    try:
        for r in con.execute("SELECT * FROM model_server").fetchall():
            if r["holder_pid"] is None and orphans_only or r["holder_pid"] is not None and runqueue.alive(r["holder_pid"]):
                continue
            if runqueue.group_alive(r["pid"]):
                why = "kept for" if r["holder_pid"] is None else f"left by a run that is gone (pid {r['holder_pid']}) of"
                print(f"stopping the server {why} {r['config']} (pid {r['pid']})", flush=True)
                _stop_pid(r["pid"])
                stopped.append(r["config"])
            con.execute("DELETE FROM model_server WHERE pid = ? AND holder_pid IS ?", (r["pid"], r["holder_pid"]))
    finally:
        con.close()
    return stopped


def stop_kept(datadir: Path):
    """Stop the servers nobody uses: the one a --keep-server run left running, and any whose run was killed
    outright. Returns the config of one stopped, or None."""
    return next(iter(_stop_rows(datadir, orphans_only=False)), None)


def stop_orphans(datadir: Path):
    """Stop the servers whose run is gone (killed outright: nothing stopped its server). Whoever takes the GPU calls
    this; a kept server stays for the next run with its command."""
    return _stop_rows(datadir, orphans_only=True)


def _server_row(datadir: Path, sql: str, args=()) -> int:
    """Write the row of a server this process uses; the number of rows changed."""
    con = _servers_db(datadir)
    if con is None:
        return 0
    try:
        return con.execute(sql, args).rowcount
    finally:
        con.close()


def environment(engine, env: dict) -> dict:
    """What a program of an engine is started with: evalkit's own environment without the variables the engine reads
    as settings, plus `env`. A setting left in the shell would change the setup without being recorded."""
    return {**{k: v for k, v in os.environ.items() if not k.startswith(engine.env_prefixes)}, **env}


@contextlib.contextmanager
def gpu_process(engine, name: str, argv: list, env: dict, logdir: Path, cwd=None, **popen):
    """Run a program that holds a model on the GPU without being a server (a scoring program, evalkit/scoring.py) the
    way a server is run: in a session of its own, with the environment a server gets (`environment`), and with a row
    in table model_server while it runs, so that whoever takes the GPU next stops it when this process dies. Its
    output goes to a log in logdir (`proc.log`) unless popen redirects it. Yields the Popen; leaving stops the program
    (its whole session) and deletes the row. It takes no lease: the caller holds the GPU."""
    logdir = Path(logdir)
    logdir.mkdir(parents=True, exist_ok=True)
    log = logdir / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}.log"
    with open(log, "w") as out:
        popen = {"stdout": out, "stderr": out, **popen}
        proc = subprocess.Popen(argv, start_new_session=True, env=environment(engine, env), cwd=cwd, **popen)
    proc.log = log
    _procs[proc.pid] = proc
    try:
        _server_row(logdir.parent, "INSERT OR REPLACE INTO model_server (pid, argv, env, config, log, started_at,"
                    " holder_pid, kept_at) VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                    (proc.pid, json.dumps([str(a) for a in argv]), json.dumps(env), name, str(log), time.time(),
                     os.getpid()))
        yield proc
    finally:
        _stop_pid(proc.pid)
        _server_row(logdir.parent, "DELETE FROM model_server WHERE pid = ?", (proc.pid,))


class Server:
    """Starts the model server of a resolved config (spec: configs.resolve), or points at one that already runs. How
    a server is started and when it is ready is its engine's to say (evalkit/engines/).

    Each server evalkit starts has a row in table model_server of the database in data/ while it runs, with the
    process that uses it (holder_pid): when that process is killed outright, whoever takes the GPU next stops it.
    keep=True leaves a server evalkit started running when the run ends without an error (holder_pid NULL, kept_at
    set). The next run whose server command and variables (argv, env) are identical takes it over instead of loading
    the model again; any other run stops it first. A run that fails or is interrupted always stops its server.

    service: the systemd user service behind an existing endpoint (config `service:`), started when it is down.
    con: the caller's connection. When an error (Ctrl-C, a queue pause) leaves the block while that connection has a
    write open, the write is rolled back before the server's row changes: the row is written through a connection of
    its own, which would otherwise wait for the caller's lock until the busy timeout, and Ctrl-C couldn't stop it."""

    def __init__(self, spec: dict, logdir: Path, keep=False, service=None, con=None):
        self.service, self.con = service, con
        self.spec, self.engine, self.launch = spec, engines.of(spec), spec["launch"]
        self.proc = self.log = self.load_s = None
        self.logdir, self.datadir, self.keep, self.pid, self.adopted = logdir, Path(logdir).parent, keep, None, False
        if self.engine.managed:
            self.base = f"http://{self.launch['host']}:{self.launch['port']}"
            self.url = self.base + "/v1/chat/completions"
        else:
            self.base = spec["url"].rstrip("/").removesuffix("/v1")
            self.url = spec["url"].rstrip("/") + "/chat/completions"

    def _undo_open_write(self):
        """Roll back the write the caller's connection left open when an error cut it short. Committed work stays."""
        if self.con is not None and self.con.in_transaction:
            self.con.rollback()

    def _healthy(self):
        try:
            return self.engine.ready(self.base)
        except engines.EngineFailed:
            return False

    def _environment(self) -> dict:
        return environment(self.engine, self.launch["env"])

    def __enter__(self):
        if not self.engine.managed:
            stop_kept(self.datadir)   # a kept server would hold the GPU memory this one needs
            if self.service:
                ensure_service(self.service, self.spec["url"])
            return self
        k = kept(self.datadir)
        if k and (k["argv"], k["env"]) == (self.launch["argv"], self.launch["env"]) and self._healthy() and _server_row(
                self.datadir, "UPDATE model_server SET holder_pid = ?, kept_at = NULL WHERE pid = ? AND holder_pid IS NULL",
                (os.getpid(), k["pid"])):   # this run holds it now
            self.pid, self.log, self.load_s, self.adopted = k["pid"], Path(k["log"]) if k.get("log") else None, 0.0, True
            print(f"server kept from the previous run ({k.get('config')}, pid {self.pid}): no reload", flush=True)
            return self
        stop_kept(self.datadir)
        self._check_port_free()
        free_llama_swap()
        self.logdir.mkdir(parents=True, exist_ok=True)
        self.log = self.logdir / f"server-{self.spec['name']}-{time.strftime('%Y%m%d-%H%M%S')}.log"
        cwd = None
        if self.launch.get("write"):   # the files it takes its settings from (Engine.launch_files): it starts beside them
            cwd = self.log.with_suffix("")
            cwd.mkdir(exist_ok=True)
            for name, text in self.launch["write"].items():
                (cwd / name).write_text(text)
        t0 = time.time()
        self.proc = subprocess.Popen(self.launch["argv"], stdout=open(self.log, "w"), stderr=subprocess.STDOUT,
                                     start_new_session=True, env=self._environment(), cwd=cwd)
        self.pid = self.proc.pid
        _procs[self.pid] = self.proc
        try:
            _server_row(self.datadir, "INSERT OR REPLACE INTO model_server (pid, argv, env, config, log, started_at,"
                        " holder_pid, kept_at) VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                        (self.pid, json.dumps(self.launch["argv"]), json.dumps(self.launch["env"]),
                         self.spec.get("name"), str(self.log), t0, os.getpid()))
            while True:
                if self.proc.poll() is not None:
                    raise ServerStartError(f"server exited with {self.proc.returncode}; see {self.log}")
                try:
                    if self.engine.ready(self.base):
                        break
                except engines.EngineFailed as e:
                    raise ServerStartError(f"{self.engine.name}: {e}; see {self.log}") from e
                if time.time() - t0 > self.launch.get("load_timeout", 1200):
                    raise ServerStartError("server did not become healthy in time")
                time.sleep(2)
            asked, served = (self.spec.get("settings") or {}).get("context"), self.engine.served_context(self.base)
            if asked and served is not None and served < asked:
                raise ServerStartError(f"the server gives a conversation {served} tokens of context, the config asks"
                                       f" for {asked}; see {self.log}")
        except BaseException:
            # interrupted (Ctrl-C, queue pause) or failed while loading: __exit__ does not run for a failed
            # __enter__, so stop the server here instead of leaving it holding the port and the GPU
            _stop_pid(self.pid)
            self._undo_open_write()
            _server_row(self.datadir, "DELETE FROM model_server WHERE pid = ?", (self.pid,))
            raise
        self.load_s = round(time.time() - t0, 1)
        print(f"server up in {self.load_s}s (log {self.log})", flush=True)
        return self

    def _check_port_free(self):
        try:
            urllib.request.urlopen(self.base + "/health", timeout=2)
        except (urllib.error.URLError, OSError):
            return
        raise PortBusy(f"something already listens on {self.base}; stop it or change the config's port")

    def __exit__(self, exc_type, *a):
        if self.pid is None:
            return
        if exc_type is not None:
            self._undo_open_write()
        if self.keep and exc_type is None and self._healthy() and _server_row(
                self.datadir, "UPDATE model_server SET holder_pid = NULL, kept_at = ? WHERE pid = ?",
                (time.time(), self.pid)):
            print(f"server kept running for a following run with the same server (pid {self.pid})", flush=True)
            return
        _stop_pid(self.pid)
        _server_row(self.datadir, "DELETE FROM model_server WHERE pid = ?", (self.pid,))

    def chat(self, body, timeout):
        if "served_model" in self.spec:
            body = {**body, "model": self.spec["served_model"]}
        return _post(self.url, body, timeout)


def build_request(tv, spec, params, rep=1, root=None) -> dict:
    msgs = []
    if tv["system"]:
        msgs.append({"role": "system", "content": tv["system"]})
    tspec = json.loads(tv["spec"])
    if tspec.get("image"):   # task.yaml `image: file.png` -> OpenAI-style content parts
        data = json.loads(tv["files"])[tspec["image"]].removeprefix("base64:")
        mime = "image/jpeg" if tspec["image"].lower().endswith((".jpg", ".jpeg")) else "image/png"
        msgs.append({"role": "user", "content": [{"type": "text", "text": tv["prompt"]},
                                                 {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}]})
    else:
        msgs.append({"role": "user", "content": tv["prompt"]})
    limits = tspec.get("limits", {})
    body = {"messages": msgs, "max_tokens": min(params["max_tokens"], limits.get("max_tokens", 10**9)),
            # one seed per rep: seed, seed+1, ...
            "seed": None if params.get("seed") is None else params["seed"] + rep - 1,
            **spec.get("sampling", {}), **params.get("sampling", {}),
            **spec.get("request_extra", {})}
    if params.get("reasoning_effort"):
        body["chat_template_kwargs"] = {**body.get("chat_template_kwargs", {}),
                                        "reasoning_effort": params["reasoning_effort"]}
    # answer-line grammar on tasks that end with ANSWER lines, for configs that can enforce it (structured.py)
    body.update(structured.for_task(root or paths.root(), spec, tv))
    return {k: v for k, v in body.items() if v is not None}


def run(con, root: Path, suite_name: str, config_name: str, reps=None, dry_run=False, notes=None,
        auto_grade=True, collection=None, keep=False, lease=None):
    """Run one plain suite on one config: ask what is still to run (the to_run view), store and grade the answers.
    Refuses to start while a sync is due (sync.SyncDue): the database must know the repo's tasks, suites and configs.

    lease: the GPU lease the caller holds (runqueue.gpu_lease; a collection holds one for all its suites). Without
    one, the run takes it itself before it starts, or refuses (runqueue.GpuBusy). The run row records the lease's
    queue item, and the lease the run, so the run is live (fact_run.live) while the lease is held.

    dry_run: show what would run and stop. It writes nothing (a read-only connection will do): a config version or
    suite version the database does not hold yet is looked up, not stored, and a due sync is reported, not
    refused; the numbers are then as of the last sync."""
    from . import catalog, sync
    due = sync.due(con, root)
    if due and not dry_run:
        raise sync.SyncDue(due)
    if due:
        print(f"note: a sync is due ({', '.join(due)} changed): the numbers below are as of the last sync", flush=True)
    catalog.refuse_retired(con, root, suite=suite_name, config=config_name)
    suite = suites.resolve(suite_name, suites.load_all(root), tasks.index(root))
    cfgs = configs.load_all(root)
    cfg = configs.runnable(root, config_name)
    current = tasks.current_versions(con)
    unknown = [t for t in suite["task_ids"] if t not in current]
    if unknown:   # only when a sync is due (a dry run): these tasks have no version in the database yet
        print(f"suite {suite_name}: {', '.join(unknown)} not in the database yet: `evalkit sync`, then try again",
              flush=True)
        return None
    spec = configs.resolve(con, cfgs[config_name], store=not dry_run)
    reps = reps or suite["reps"]
    tv_ids = [current[t] for t in suite["task_ids"]]
    if dry_run:
        row = con.execute("SELECT id, version FROM config_version WHERE id=?",
                          (db.version_for(con, db.config_hash(config_name, spec)),)).fetchone()
        config_version_id, version = (row["id"], row["version"]) if row else (None, None)
        moved = None if row else builds.only_build_changed(con, config_name, spec)
        if moved:
            print(f"note: {builds.new_version_hint(config_name, moved)}", flush=True)
        suite_version_id = catalog.suite_version_preview(con, {**suite, "reps": reps}, tv_ids)
    else:
        models = configs.load_models(root)
        config_version_id = db.upsert_config_version(con, config_name, spec,
                                                     label=configs.display_name(cfgs[config_name], models))
        version = con.execute("SELECT version FROM config_version WHERE id=?", (config_version_id,)).fetchone()[0]
        if db.set_current(con, config_name, db.config_hash(config_name, spec)):
            print(f"note: config {config_name} resolves to v{version}, not the version the last sync found (a"
                  " server build or file the sync does not watch changed): its older answers are out of date now",
                  flush=True)
        catalog.set_config_info(con, config_version_id, cfgs[config_name].get("info") or {}, spec, models)
        # the exact question versions, reps and params this run asks (another --reps is another suite version)
        suite_version_id = catalog.suite_version_id(con, {**suite, "reps": reps}, tv_ids)
        con.commit()
    params, ph = suite["params"], suite["params_hash"]

    # questions this config cannot take (no vision, prompt larger than its context) are not asked: n/a everywhere
    skipped = dict(con.execute(
        "SELECT task_id, na FROM config_task_na WHERE config = ? AND task_id IN"
        f" ({','.join('?' * len(suite['task_ids']))})",
        (config_name, *suite["task_ids"])).fetchall())
    asked = [t for t in suite["task_ids"] if t not in skipped]
    # all tasks of rep 1 first, so a partial run still covers every task once
    if config_version_id is None:   # a dry run of a version not stored yet: none of its answers exist
        todo = con.execute("SELECT rep, task_id, task_version_id, 0 AS outdated_format FROM suite_version_slot"
                           f" WHERE suite_version_id = ? AND task_id IN ({','.join('?' * len(asked))})"
                           " ORDER BY rep, task_id", (suite_version_id, *asked)).fetchall()
    else:
        todo = con.execute("SELECT rep, task_id, task_version_id, outdated_format FROM to_run"
                           " WHERE suite_version_id = ? AND config = ? ORDER BY rep, task_id",
                           (suite_version_id, config_name)).fetchall()
    total = len(asked) * reps
    n_old = sum(1 for t in todo if t["outdated_format"])
    print(f"suite {suite_name}: {len(asked)} tasks x {reps} reps = {total} samples; "
          f"{total - len(todo)} reused, {len(todo)} to run"
          f"{f' ({n_old} out of date: rerun with enforced answer format)' if n_old else ''};"
          + (f" config {config_name} v{version} (version id {config_version_id})" if config_version_id else
             f" config {config_name}: a new version, stored when it runs"), flush=True)
    for t, why in sorted(skipped.items()):
        print(f"  not asked: {t} ({why})", flush=True)
    if dry_run or not todo:
        return None
    if lease is None:
        with runqueue.gpu_lease(db.db_path(con), "run", queue_item_id=runqueue.queue_item_env()) as own:
            return _run_todo(con, root, suite_name, suite, reps, skipped, collection, config_name, cfgs, spec,
                             config_version_id, suite_version_id, params, ph, todo, notes, auto_grade, keep, own)
    return _run_todo(con, root, suite_name, suite, reps, skipped, collection, config_name, cfgs, spec,
                     config_version_id, suite_version_id, params, ph, todo, notes, auto_grade, keep, lease)


def _run_todo(con, root, suite_name, suite, reps, skipped, collection, config_name, cfgs, spec, config_version_id,
              suite_version_id, params, ph, todo, notes, auto_grade, keep, lease):
    """The part of run() that makes answers, holding the GPU lease."""
    env_id = configs.environment_id(con)
    code = code_state.code_state()
    if code["dirty"]:
        print(f"warning: evalkit's code has uncommitted changes; this run records commit {code['commit']}"
              f" + changes {code['diff_sha'][:12]}", flush=True)
    run_id = con.execute(
        "INSERT INTO run(suite, suite_spec, suite_version_id, collection, config_version_id, environment_id, params_hash,"
        " argv, evalkit_commit, evalkit_dirty, evalkit_diff_sha, started_at, notes, queue_item_id, engine_build)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (suite_name, db.jdump({**suite, "reps": reps, **({"skipped": skipped} if skipped else {})}), suite_version_id,
         collection, config_version_id, env_id, ph, db.jdump(sys.argv), code["commit"], code["dirty"],
         code["diff_sha"], time.time(), notes, lease.queue_item_id,
         # the build that runs, which may be one accepted for the version's own (evalkit/builds.py)
         db.jdump(spec["build"]) if spec.get("build") else None)).lastrowid
    con.commit()
    lease.attach(run_id=run_id)
    foreign, holders = foreign_vram(root / "data")
    con.execute("UPDATE run SET foreign_vram_mib=? WHERE id=?", (foreign, run_id))
    con.commit()
    if foreign is not None and foreign > FOREIGN_VRAM_WARN:
        who = ", ".join(f"{n} {m}" for n, m in holders[:6]) or "driver/graphics"
        print(f"warning: {foreign} MiB of VRAM held outside the model servers ({who} MiB): a large model may not fit,"
              " and speed/VRAM numbers are not comparable with headless runs (desktop GUI on?)", flush=True)
    status = "failed"
    streak = 0
    try:
        with Server(spec, root / "data" / "logs", keep=keep, service=cfgs[config_name].get("service"), con=con) as srv:
            con.execute("UPDATE run SET load_s=?, server_log=? WHERE id=?", (srv.load_s, str(srv.log or ""), run_id))
            con.commit()
            for i, t in enumerate(todo, 1):
                lease.check()   # another process took the GPU (this one was stopped too long): stop here
                tv = con.execute("SELECT * FROM task_version WHERE id=?", (t["task_version_id"],)).fetchone()
                sid = _one(con, srv, run_id, config_version_id, tv, spec, params, ph, t["rep"], root)
                s = con.execute("SELECT status, error_kind, error_detail, gen_tps, gen_tokens, wall_s FROM sample"
                                " WHERE id=?", (sid,)).fetchone()
                msg = (f"[{i}/{len(todo)}] {t['task_id']} rep{t['rep']}: {s['status']} {s['gen_tokens']} tok"
                       f" {s['gen_tps']} tok/s {s['wall_s']}s")
                if auto_grade and s["status"] == "ok":
                    g = graders.grade_sample(con, sid)
                    if g:
                        msg += f" score={g}"
                if s["status"] == "error":
                    msg += f" ({s['error_kind']}: {(s['error_detail'] or '')[:160]})"
                print(msg, flush=True)
                streak = streak + 1 if s["error_kind"] == ServerUnavailable.kind else 0
                if streak >= MAX_SERVER_ERRORS:
                    raise ServerDown(f"{streak} answers in a row failed with a server error, last: "
                                     f"{(s['error_detail'] or '')[:300]}; stopped with {len(todo) - i} still to run")
        status = "done"
    except (KeyboardInterrupt, runqueue.LeaseLost):
        status = "interrupted"
        raise
    finally:
        con.execute("UPDATE run SET finished_at=?, status=? WHERE id=?", (time.time(), status, run_id))
        con.commit()
    return run_id


def split_think(content, reasoning):
    """Servers that do not know a model's template leave '<think>...</think>' in the content. Move it to
    reasoning so graders see only the answer (the raw response is stored unchanged)."""
    if not reasoning and content and "</think>" in content:
        head, _, tail = content.rpartition("</think>")
        return tail.strip(), head.replace("<think>", "", 1).strip()
    return content, reasoning


def _one(con, srv, run_id, config_version_id, tv, spec, params, ph, rep, root=None) -> int:
    if json.loads(tv["spec"]).get("harness"):
        return _one_harness(con, srv, run_id, config_version_id, tv, spec, params, ph, rep, root)
    body = build_request(tv, spec, params, rep, root)
    sampler = Sampler(srv.pid)
    sampler.start()
    t0 = time.time()
    row = dict(run_id=run_id, task_version_id=tv["id"], config_version_id=config_version_id, params_hash=ph,
               params=db.jdump(params), rep=rep, request=db.jdump(body), started_at=t0)
    try:
        r = srv.chat(body, timeout=json.loads(tv["spec"]).get("limits", {}).get("timeout_s", 3600))
        try:
            choice = r["choices"][0]
            msg = choice["message"]
        except (KeyError, IndexError, TypeError):
            raise RequestRefused(f"the reply has no message: {db.jdump(r)[:200]}") from None
        tm, us = r.get("timings", {}), r.get("usage", {})
        content, reasoning = split_think(msg.get("content"), msg.get("reasoning_content"))
        row.update(status="ok", response=db.jdump(r), content=content,
                   reasoning=reasoning, finish_reason=choice.get("finish_reason"),
                   prompt_tokens=tm.get("prompt_n", us.get("prompt_tokens")),
                   gen_tokens=tm.get("predicted_n", us.get("completion_tokens")),
                   prompt_tps=tm.get("prompt_per_second"), gen_tps=tm.get("predicted_per_second"),
                   draft_n=tm.get("draft_n"), draft_accepted=tm.get("draft_n_accepted"))
    except AnswerError as e:   # stored; the next run asks it again
        row.update(status="error", error_kind=e.kind, error_detail=str(e))
    finally:
        sampler.stop()
    row.update(wall_s=round(time.time() - t0, 2), structured=structured.state(root, spec, tv, row), **sampler.columns())
    return structured.insert_replacing(con, row)


def _one_harness(con, srv, run_id, config_version_id, tv, spec, params, ph, rep, root) -> int:
    from . import harness
    sampler = Sampler(srv.pid)
    sampler.start()
    t0 = time.time()
    row = dict(run_id=run_id, task_version_id=tv["id"], config_version_id=config_version_id, params_hash=ph,
               params=db.jdump(params), rep=rep, request=db.jdump({"harness": json.loads(tv["spec"])["harness"]}),
               started_at=t0)
    try:
        req, rec, failure = harness.run(root, srv, spec, json.loads(tv["spec"]), params, rep)
        row.update(harness_row(rec, failure), request=db.jdump(req))
    except AnswerError as e:   # a request of the harness failed and the harness did not catch it
        row.update(status="error", error_kind=e.kind, error_detail=str(e))
    finally:
        sampler.stop()
    row.update(wall_s=round(time.time() - t0, 2), structured=structured.state(root, spec, tv, row), **sampler.columns())
    return structured.insert_replacing(con, row)


# kinds that make a harness task an error even after the model worked: its files are not its answer
ERRORS_AFTER_WORK = (ServerUnavailable.kind, AnswerTimeout.kind, HarnessError.kind)


def harness_row(rec: dict, failure: AnswerError | None = None) -> dict:
    """Sample columns from a harness record. failure: the error of the server request that ended the task, as
    harness.run saw it raised; without it (the November imports), the kind comes from the record's own words, by
    the rule the schema-5 migration used for the same texts (db.legacy_error_kind).

    An agent task always has results: the harness grades the files as they are, also when the server went away. So a
    task that ended on an error ("error: ...": a lost server, a timeout, the harness's own error) is an error, to be
    retried, whatever the results say. A request the server refused (HTTP 4xx) after the model has worked (context
    full) is the model's own end; before it worked, it is an error."""
    from . import harness
    stop = str(rec.get("stop") or "")
    end = harness.stop_end(stop)
    kind = failure.kind if failure else (db.legacy_error_kind(stop, "harness" if end == "error" else "request")
                                         if end is not None else None)
    worked = bool(rec.get("results") and rec.get("tokens"))
    failed = end == "error" or (kind is not None and (kind in ERRORS_AFTER_WORK or not worked))
    content = rec.get("content")
    if content is None and rec.get("files"):
        content = "\n\n".join(f"### {k}\n{v}" for k, v in sorted(rec["files"].items()))
    gen_s = rec.get("gen_s") or 0
    return dict(status="error" if failed else "ok", error_kind=kind if failed else None,
                error_detail=f"{rec.get('stop')}" if failed else None, content=content,
                finish_reason=rec.get("stop") or None, prompt_tokens=rec.get("prompt_tokens"),
                gen_tokens=rec.get("tokens"),
                gen_tps=round(rec["tokens"] / gen_s, 1) if gen_s and rec.get("tokens") else None,
                prompt_tps=round(rec["prompt_tokens"] / rec["prompt_s"], 1) if rec.get("prompt_s") else None,
                extra=db.jdump({"harness_record": {k: v for k, v in rec.items() if k != "content"}}))
