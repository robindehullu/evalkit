"""Parallel tests: how an engine holds up when several requests arrive at once (`evalkit parallel`, parallel/*.yaml).

parallel/<name>.yaml
  description: ...
  configs: [qwen3.8-27b-q4km-mtp, ...]
  levels: [1, 2, 4, 8]      # requests at once, lowest first
  context: 12288            # tokens each request may use, the same for every config
  workloads: [chat, long]   # WORKLOADS

A run starts each config's server once, for the highest level (Engine.for_parallel changes the config for that), warms
it up, and then runs every workload at every level the server takes at once (Engine.served_parallel; above it a level
would time the server's queue): `level` clients, each sending its next prompt as soon as its last reply ends, until
the level's requests (`requests_for`) are sent. It measures speed only: the replies are not kept or graded, make no
config version and reach no leaderboard. The tables are parallel_run, parallel_setup and parallel_request (SCHEMA.md).

How a request is timed, the same way for every engine: evalkit reads the stream itself. The first token is the first
chunk with generated text, reasoning included; a chunk that only names the role does not count. Token counts are the
final usage's, never a count of chunks (one chunk can hold several drafted tokens). Every prompt starts with a line no
other prompt has, so a prompt cache holds nothing of it.

How a level's numbers follow from its requests (`level_numbers`, computed when read, never stored):
  busy       the time in which `level` requests are in flight. The end of a level, where the clients run out of
             prompts one by one, is not in it, nor is a client's moment between two requests. A failed request is in
             flight until it fails and adds no tokens.
  total      generated tokens in the busy time, divided by it. A request's tokens count as written at an even pace
             from its first token to its end, so one that crosses an edge of the busy time counts for the part
             inside.
  request    tokens/s of one reply after its first token, the median. Replies that end after the busy time are left
             out: they were partly written with fewer clients on the server.
  first      time to first token, from sending the request: median and 95th percentile (nearest rank). Below P95_MIN
             replies the 95th percentile is the slowest reply, so it is not given.

Level 1 is one request on a server set up for the highest level, not the config's own speed with one request: the
places for the others take memory, and the context is the test's (`level_1_text`).

A level is stored when it is complete, in one transaction. A run that is postponed or stopped loses the level it was in,
because a level finished in two parts would not have had its clients busy throughout; starting it again continues with
the levels that are missing."""
import http.client
import io
import json
import math
import statistics
import sys
import threading
import time
import urllib.error
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from . import code_state, configs, db, engines, explore, runner, runqueue, site_config, specs

# prompt_tokens: the most a prompt takes with its first line and the chat template, for the check that it fits in
# `context`. The long text is 7,700-8,500 tokens on the six tokenizers here (llama-tokenize, 2026-12-22).
WORKLOADS = {
    "chat": {"does": "a short question", "prompt_tokens": 500, "max_tokens": 512},
    "long": {"does": "a document of about 8,000 tokens and a question", "prompt_tokens": 9000, "max_tokens": 256},
}
LONG_TEXT, LONG_CHARS = "explore/text/v1/deep.txt", 29_500   # the start of the study's fixed text, to a line end
LONG_QUESTION = ("Explain the document above to someone who has never seen this project: what it is for, its main"
                 " parts and how they work together.")
SEED = 42                 # request n of a level has seed SEED + n, on every config
P95_MIN = 20              # with fewer replies, the nearest-rank 95th percentile is the slowest one
MIN_REQUESTS = 24         # per level: P95_MIN and room for a few that fail
ROUNDS = 4                # requests per client at the least, so the busy time is most of a level
REQUEST_TIMEOUT = 900     # s for one request, its wait for a free place included
MAX_FAILURES = 3          # requests in a row that find no server or time out: the config's part of the run ends
TEXT_KEYS = ("content", "reasoning_content", "reasoning")   # where a chunk's delta carries generated text
CHECK_S = 2.0             # how often a level looks whether the queue asked it to stop
# with no speed measured before, the estimate assumes these (tokens/s, tokens/s, s)
GUESS_GEN_TPS, GUESS_PROMPT_TPS, GUESS_LOAD_S = 40, 1000, 60

OUTCOMES = {              # parallel_setup.outcome -> what it says about the config; NULL: not finished
    "done": "every level ran",
    "fewer": "the server takes fewer requests at once than the highest level, so the levels above did not run",
    "not_able": "the engine cannot answer several requests at once",
    "start_failed": "the server did not start for the highest level",
    "stopped": "the server stopped answering",
}


# ---------- the test files ----------

def load_all(root: Path, check=True, cfgs=None) -> dict:
    """Every parallel test by name. check: against the schema and the configs (cfgs: configs.load_all, read when not
    given); SpecError lists the problems of all files."""
    out = {}
    for f in sorted((site_config.files_root(root) / "parallel").glob("*.yaml")):
        t = yaml.safe_load(f.read_text())
        out[f.stem] = {**t, "name": t.get("name", f.stem)} if isinstance(t, dict) else t
    if check:
        cfgs = configs.load_all(root) if cfgs is None else cfgs
        specs.raise_if([e for n, t in out.items() for e in specs.check_parallel(t, cfgs, f"parallel test {n}", n)])
    return out


def requests_for(level: int) -> int:
    """How many requests a level sends."""
    return max(MIN_REQUESTS, ROUNDS * level)


def prompts(root: Path, workload: str) -> list[str]:
    """The fixed prompts of a workload, asked in turn. No text of their own: `chat` asks the study's decode questions
    (explore.speed_prompts), `long` the start of the text setups are scored on."""
    if workload == "chat":
        return [p for _, p in explore.speed_prompts(root)]
    text = (root / LONG_TEXT).read_text()[:LONG_CHARS]
    return [text[:text.rindex("\n")] + "\n\n" + LONG_QUESTION]


def _plan(root: Path, test: dict) -> dict:
    """What a run of the test asks, as its row stores it. The texts are in it by hash: a run continues only with the
    texts it started with, and two runs compare only when their hashes agree."""
    return {"description": test["description"], "configs": test["configs"], "levels": test["levels"],
            "context": test["context"], "seed": SEED,
            "workloads": {w: {"max_tokens": WORKLOADS[w]["max_tokens"], "text_hash": db.sha(prompts(root, w))}
                          for w in test["workloads"]},
            "requests": {str(n): requests_for(n) for n in test["levels"]}}


def _hash(plan: dict) -> str:
    return db.sha({k: v for k, v in plan.items() if k != "description"})


def parallel_config(cfg: dict, test: dict) -> dict | None:
    """The config changed for the test's highest level, or None when its engine cannot (Engine.for_parallel)."""
    return engines.of(cfg).for_parallel(cfg, max(test["levels"]), test["context"])


def estimate(con, root: Path, test: dict) -> dict:
    """{eta_s, basis, requests}: how long a run takes about, as if an engine gained nothing from several requests at
    once: every prompt and reply at full length, at the config's speeds in the answers so far."""
    from . import estimate as est
    cfgs, times = configs.load_all(root), est.times(con, before=time.time())   # before: not the dashboard's cache
    eta, asked, guessed = 0.0, 0, []
    for name in test["configs"]:
        if parallel_config(cfgs[name], test) is None:
            continue
        gen, prompt, _ = times.speed(name)
        if not gen:
            guessed.append(name)
        cost = {w: WORKLOADS[w]["prompt_tokens"] / (prompt or GUESS_PROMPT_TPS)
                + WORKLOADS[w]["max_tokens"] / (gen or GUESS_GEN_TPS) for w in test["workloads"]}
        n = sum(map(requests_for, test["levels"]))
        asked += n * len(cost)
        eta += (times.loads.get(name) or GUESS_LOAD_S) + n * sum(cost.values()) \
            + max(test["levels"]) * cost[test["workloads"][0]]   # the warm-up
    basis = f"{asked} requests as if one after another, each config at its own speed"
    if guessed:
        basis += f"; {', '.join(guessed)} at a guessed {GUESS_GEN_TPS} tok/s"
    return {"eta_s": round(eta), "basis": basis, "requests": asked}


# ---------- one request ----------

def request_body(spec: dict, prompt: str, max_tokens: int, n: int) -> dict:
    """Request n of a level: the prompt behind a line of its own, sampled as the config says."""
    body = {"messages": [{"role": "user", "content": f"Request {uuid.uuid4().hex}\n\n{prompt}"}],
            "max_tokens": max_tokens, "seed": SEED + n, **spec.get("sampling", {}), **spec.get("request_extra", {}),
            "stream": True, "stream_options": {"include_usage": True}}
    return {**body, "model": spec["served_model"]} if "served_model" in spec else body


def _stream_error(url: str, error) -> runner.AnswerError:
    """The AnswerError for an error a server sends inside a stream it has started: classified like the HTTP error
    the same message would have been before the stream began."""
    error = error if isinstance(error, dict) else {"message": str(error)}
    code = error.get("code")
    code = code if isinstance(code, int) and 400 <= code < 600 else 500
    return runner.answer_error(urllib.error.HTTPError(url, code, "in the stream", {},
                                                      io.BytesIO(json.dumps({"error": error}).encode())))


def read_stream(url: str, lines, clock, deadline: float) -> dict:
    """Read a streamed chat reply: {first (clock() at the first generated text, None without any), usage}. An error in
    the stream, one that ends early and one without usage raise the AnswerError they are."""
    first = usage = None
    for raw in lines:
        if clock() > deadline:
            raise runner.AnswerTimeout(f"no complete reply within {REQUEST_TIMEOUT} s")
        line = raw.strip()
        if not line.startswith(b"data:"):
            continue   # the blank line between events, or a keep-alive comment
        data = line[5:].strip()
        if data == b"[DONE]":
            if not usage or usage.get("completion_tokens") is None:
                raise runner.RequestRefused("the stream gave no token usage")
            return {"first": first, "usage": usage}
        try:
            chunk = json.loads(data)
        except ValueError:
            raise runner.RequestRefused(f"a chunk of the stream is not JSON: {data[:200]!r}") from None
        if chunk.get("error"):
            raise _stream_error(url, chunk["error"])
        usage = chunk.get("usage") or usage
        if first is None and any((c.get("delta") or {}).get(k) for c in chunk.get("choices") or [] for k in TEXT_KEYS):
            first = clock()
    raise runner.ServerUnavailable("the stream ended before its [DONE]")


class Clients:
    """`level` clients on one server. Each sends the next of `bodies` when its last reply has ended, until none is
    left. run() returns a row per request, in the order they were sent, and `stopped` says why it gave up early."""

    def __init__(self, url: str, bodies: list[dict], level: int):
        self.url, self.level = url, level
        self.bodies = [json.dumps(b).encode() for b in bodies]   # made before the clock runs
        self.rows, self.failures, self.stopped = {}, 0, None
        self.next, self.lock = iter(range(len(bodies))), threading.Lock()
        self.go, self.ended = threading.Event(), threading.Event()
        self.socks, self.bug = {}, None
        self.epoch = time.time() - time.perf_counter()   # the wall clock's time, with the steady clock's steps

    def clock(self) -> float:
        return self.epoch + time.perf_counter()

    def run(self, check=lambda: None) -> list[dict]:
        """check: called first and then every CHECK_S; what it raises (the queue's stop) ends all clients, as Ctrl-C
        does."""
        check()
        self.gauge = runner.Sampler()
        self.gauge.start()
        threads = [threading.Thread(target=self._client, args=(c,), daemon=True, name=f"client-{c}")
                   for c in range(self.level)]
        try:
            for t in threads:
                t.start()
            self.go.set()
            checked = time.monotonic()
            while alive := [t for t in threads if t.is_alive()]:
                alive[0].join(0.1)
                if time.monotonic() - checked > CHECK_S:
                    check()
                    checked = time.monotonic()
        finally:
            self._end()
            for t in threads:
                if t.ident:
                    t.join(5)
            self.gauge.stop()
        if self.bug:
            raise self.bug
        return [self.rows[n] for n in sorted(self.rows)]

    def _end(self):
        """End every client now: no new request, and the connections of those in flight are cut."""
        self.ended.set()
        self.go.set()
        with self.lock:
            socks = list(self.socks.values())
        for s in socks:
            try:
                s.shutdown(2)
            except OSError:   # it has ended by itself
                pass

    def _client(self, c: int):
        self.go.wait()
        try:
            while not self.ended.is_set():
                with self.lock:
                    n = None if self.stopped else next(self.next, None)
                if n is None:
                    return
                row = self._one(c, n)
                if self.ended.is_set():
                    return   # cut off, not failed
                self._keep(row)
        except BaseException as e:   # a bug: it ends the level, and run() raises it
            self.bug = self.bug or e
            self._end()

    def _keep(self, row: dict):
        with self.lock:
            self.rows[row["n"]] = row
            lost = row["error_kind"] in (runner.ServerUnavailable.kind, runner.AnswerTimeout.kind)
            self.failures = self.failures + 1 if lost else 0
            if self.failures >= MAX_FAILURES and not self.stopped:
                self.stopped = f"{self.failures} requests in a row failed, last: {row['error_detail']}"

    def _one(self, c: int, n: int) -> dict:
        """Send request n and time its reply: its row for parallel_request."""
        row = dict(n=n, client=c, ttft_s=None, prompt_tokens=None, cached_tokens=None, gen_tokens=None,
                   error_kind=None, error_detail=None)
        seen, watts = self.gauge.n, self.gauge.sums["power"]
        at = urlsplit(self.url)
        conn = http.client.HTTPConnection(at.hostname, at.port, timeout=REQUEST_TIMEOUT)
        start = self.clock()
        try:
            conn.connect()
            with self.lock:
                self.socks[c] = conn.sock
            if self.ended.is_set():   # _end did not see this connection
                raise ConnectionAbortedError("ended before it was sent")
            conn.request("POST", at.path, self.bodies[n], {"Content-Type": "application/json"})
            r = conn.getresponse()
            if r.status != 200:
                raise urllib.error.HTTPError(self.url, r.status, r.reason, r.headers, io.BytesIO(r.read()))
            got = read_stream(self.url, r, self.clock, start + REQUEST_TIMEOUT)
            use = got["usage"]
            row.update(ttft_s=None if got["first"] is None else got["first"] - start,
                       prompt_tokens=use.get("prompt_tokens"), gen_tokens=use["completion_tokens"],
                       cached_tokens=(use.get("prompt_tokens_details") or {}).get("cached_tokens"))
        except runner.REQUEST_ERRORS as e:
            err = runner.answer_error(e)
            if err is None and not self.ended.is_set():
                raise
            if err is not None:
                row.update(error_kind=err.kind, error_detail=str(err)[:2000])
        finally:
            conn.close()
        n_new = self.gauge.n - seen
        row.update(started_at=start, duration_s=self.clock() - start, vram_peak_mib=self.gauge.vram,
                   gpu_power_avg_w=round((self.gauge.sums["power"] - watts) / n_new, 1) if n_new else None)
        return row


# ---------- the numbers ----------

def busy_times(spans, level: int) -> list[tuple[float, float]]:
    """The times at which `level` of the requests [(start, end)] are in flight at once."""
    out, flying, since = [], 0, None
    for t, step in sorted([(a, 1) for a, _ in spans] + [(b, -1) for _, b in spans]):   # an end before a start
        if flying == level and t > since:
            out.append((since, t))
        flying, since = flying + step, t
    return out


def _written_in(r, windows) -> float:
    """The tokens of a reply written inside the windows, at an even pace from its first token to its end. Text that
    came all at once was written at that moment."""
    end = r["started_at"] + r["duration_s"]
    first = end if r["ttft_s"] is None else r["started_at"] + r["ttft_s"]
    if end <= first:
        return r["gen_tokens"] if any(a <= end <= b for a, b in windows) else 0
    inside = sum(max(0.0, min(b, end) - max(a, first)) for a, b in windows)
    return r["gen_tokens"] * inside / (end - first)


def level_numbers(requests: list, level: int) -> dict:
    """What a level's requests (rows of parallel_request) come to; the module docstring says how each number is made.
    None for a number the requests do not give. The power is the average over the requests, by their length."""
    ok = [r for r in requests if r["error_kind"] is None]
    windows = busy_times([(r["started_at"], r["started_at"] + r["duration_s"]) for r in requests], level)
    busy = sum(b - a for a, b in windows)
    last = windows[-1][1] if windows else -math.inf
    speeds = [(r["gen_tokens"] - 1) / (r["duration_s"] - r["ttft_s"]) for r in ok
              if r["ttft_s"] is not None and r["gen_tokens"] > 1 and r["duration_s"] > r["ttft_s"]
              and r["started_at"] + r["duration_s"] <= last]
    first = sorted(r["ttft_s"] for r in ok if r["ttft_s"] is not None)
    failed = {}
    for r in requests:
        if r["error_kind"]:
            failed[r["error_kind"]] = failed.get(r["error_kind"], 0) + 1
    power = [(r["gpu_power_avg_w"], r["duration_s"]) for r in requests if r["gpu_power_avg_w"] is not None]
    mean = lambda k: round(statistics.mean(r[k] for r in ok if r[k] is not None)) \
        if any(r[k] is not None for r in ok) else None
    return {"requests": len(requests), "ok": len(ok), "failed": failed, "busy_s": busy,
            "total_tps": sum(_written_in(r, windows) for r in ok) / busy if busy and ok else None,
            "request_tps": statistics.median(speeds) if speeds else None,
            "ttft_p50_s": statistics.median(first) if first else None,
            "ttft_p95_s": first[math.ceil(0.95 * len(first)) - 1] if len(first) >= P95_MIN else None,
            "prompt_tokens": mean("prompt_tokens"), "cached_tokens": mean("cached_tokens"),
            "gen_tokens": mean("gen_tokens"),
            "vram_peak_mib": max((r["vram_peak_mib"] for r in requests if r["vram_peak_mib"] is not None), default=None),
            "gpu_power_avg_w": sum(p * w for p, w in power) / sum(w for _, w in power) if power else None}


def level_1_text(test: dict) -> str:
    """What level 1 is and is not, for people."""
    return (f"Level 1 is one request on a server set up for up to {max(test['levels'])} requests of {test['context']}"
            " tokens. That is not the config's own speed with one request, so do not compare it with a suite's or a"
            " study's. An engine may also draft at level 1 and not above it, which lowers the gain.")


def summary(con, run_id: int) -> dict:
    """Everything `evalkit parallel --report` and the dashboard show about one run. KeyError when there is no such run.

    run       the row of parallel_run as view parallel_test_run gives it: id, test, status (running, done,
              interrupted, failed), live, started_at, finished_at, notes, queue_item_id, evalkit_commit, evalkit_dirty
    test      what the run asked: description, configs, levels, context (tokens per request), seed, workloads {name:
              {max_tokens, text_hash}}, requests {level as text: requests sent}
    level_1_text  a sentence for people: why level 1 is not the config's own single-request speed
    p95_min   replies a level needs before it gives a 95th percentile
    progress  {done, total}: levels stored or no longer to come, of all levels of all configs and workloads
    setups    one per config, in the test's order:
      config, label (its model variant, None before a sync knows it), engine, engine_build (as in `run`), hash, load_s,
      server_log, served_parallel (requests its server takes at once, from its latest start; None: it does not say or
      did not start), outcome (a key of OUTCOMES, None: not finished), outcome_text, detail (the error, for people)
      levels    one per workload and level that ran (with outcome `fewer` only those up to served_parallel), in the
                test's order: workload, level, and level_numbers():
                requests, ok, failed {error_kind: requests}, busy_s, total_tps, request_tps, ttft_p50_s, ttft_p95_s,
                prompt_tokens, cached_tokens and gen_tokens (means per reply), vram_peak_mib (the whole GPU),
                gpu_power_avg_w; and gain: total_tps over that of level 1 of the same workload (None without one)

    Numbers are not rounded. One that cannot be computed is None: total_tps when the clients were never all busy,
    ttft_p95_s below p95_min replies."""
    run = con.execute("SELECT * FROM parallel_test_run WHERE id = ?", (run_id,)).fetchone()
    if run is None:
        raise KeyError(f"no parallel run {run_id}")
    test, setups, done = json.loads(run["spec"]), [], 0
    cells = [(w, n) for w in test["workloads"] for n in test["levels"]]
    for s in con.execute("SELECT s.*, c.label FROM parallel_setup s LEFT JOIN config c ON c.name = s.config"
                         " WHERE s.parallel_run_id = ? ORDER BY s.position", (run_id,)).fetchall():
        by = {}
        for r in con.execute("SELECT * FROM parallel_request WHERE parallel_setup_id = ? ORDER BY n", (s["id"],)):
            by.setdefault((r["workload"], r["level"]), []).append(r)
        levels = [{"workload": w, "level": n, **level_numbers(by[w, n], n)} for w, n in cells if (w, n) in by]
        one = {x["workload"]: x["total_tps"] for x in levels if x["level"] == 1}
        for x in levels:
            base = one.get(x["workload"])
            x["gain"] = x["total_tps"] / base if base and x["total_tps"] is not None else None
        done += len(cells) if s["outcome"] else len(levels)
        setups.append({**{k: s[k] for k in ("config", "label", "hash", "load_s", "server_log", "served_parallel", "outcome",
                                         "detail")},
                       "engine": json.loads(s["spec"])["engine"] if s["spec"] else None,
                       "engine_build": json.loads(s["engine_build"]) if s["engine_build"] else None,
                       "outcome_text": OUTCOMES.get(s["outcome"]), "levels": levels})
    return {"run": {k: run[k] for k in ("id", "test", "status", "live", "started_at", "finished_at", "notes",
                                        "queue_item_id", "evalkit_commit", "evalkit_dirty")},
            "test": test, "level_1_text": level_1_text(test), "p95_min": P95_MIN,
            "progress": {"done": done, "total": len(cells) * len(test["configs"])}, "setups": setups}


# ---------- a run ----------

def _unfinished(con, name: str, test_hash: str):
    """The newest run of the test, when it is not done and asked exactly this."""
    r = con.execute("SELECT id, status, test_hash FROM parallel_run WHERE test = ? ORDER BY id DESC LIMIT 1",
                    (name,)).fetchone()
    return r["id"] if r and r["status"] != "done" and r["test_hash"] == test_hash else None


def _stored(con, run_id: int | None) -> dict:
    """{config: its parallel_setup row with `levels`, the (workload, level) pairs it has} of a run."""
    return {r["config"]: {**dict(r), "levels": {tuple(x) for x in con.execute(
        "SELECT DISTINCT workload, level FROM parallel_request WHERE parallel_setup_id = ?", (r["id"],))}}
        for r in con.execute("SELECT * FROM parallel_setup WHERE parallel_run_id = ?", (run_id,)).fetchall()}


def run(con, root: Path, name: str, new=False, dry_run=False, notes=None, lease=None) -> int | None:
    """Run a parallel test, or continue its newest run when that is not done and asked the same (new: always start one).
    Returns the run's id. dry_run: show what would run and change nothing (a read-only connection will do).

    A run holds the GPU lease (runqueue.gpu_lease): `lease` when the caller holds it, else its own, or it refuses
    (runqueue.GpuBusy)."""
    if lease is None and not dry_run:
        with runqueue.gpu_lease(db.db_path(con), "parallel", queue_item_id=runqueue.queue_item_env()) as own:
            return run(con, root, name, new, dry_run, notes, lease=own)
    tests = load_all(root)
    if name not in tests:
        raise specs.SpecError(f"unknown parallel test {name!r}; known: {', '.join(tests) or 'none (parallel/*.yaml)'}")
    test, plan = tests[name], _plan(root, tests[name])
    cfgs = {c: parallel_config(configs.runnable(root, c), test) for c in test["configs"]}
    run_id = None if new else _unfinished(con, name, _hash(plan))
    if dry_run:
        _describe(con, root, test, plan, cfgs, run_id)
        return None
    setups = {c: cfg and configs.resolve(con, cfg) for c, cfg in cfgs.items()}
    if run_id is not None:
        changed = [c for c, s in _stored(con, run_id).items()
                   if s["outcome"] is None and s["levels"] and s["hash"] != (setups[c] and db.setup_hash(setups[c]))]
        if changed:
            print(f"run {run_id} is not continued: {', '.join(changed)} changed since its first levels (the config,"
                  " a file or the engine's build). A new run starts", flush=True)
            run_id = None
    run_id = _start(con, name, plan, setups, notes, lease, run_id)
    foreign, holders = runner.foreign_vram(root / "data")
    if foreign is not None and foreign > runner.FOREIGN_VRAM_WARN:
        print(f"warning: {foreign} MiB of VRAM held outside the model servers"
              f" ({', '.join(f'{n} {m}' for n, m in holders[:6]) or 'driver/graphics'}): a server for"
              f" {max(test['levels'])} requests may not fit, and its speeds do not compare with headless runs", flush=True)
    status = "failed"
    try:
        for c, s in sorted(_stored(con, run_id).items(), key=lambda x: x[1]["position"]):
            if s["outcome"]:
                print(f"{c}: {OUTCOMES[s['outcome']]}, in an earlier part of this run", flush=True)
            elif setups[c] is None:
                _outcome(con, s["id"], "not_able")
            else:
                _outcome(con, s["id"], *_run_setup(con, root, plan, s, setups[c], lease))
        status = "done"
    except (KeyboardInterrupt, runqueue.LeaseLost):
        status = "interrupted"
        raise
    finally:
        con.rollback()   # a level cut short while it was being stored
        con.execute("UPDATE parallel_run SET status = ?, finished_at = ? WHERE id = ?", (status, time.time(), run_id))
        con.commit()
    return run_id


def _start(con, name, plan, setups, notes, lease, run_id) -> int:
    """The row of the run, new or continued, with a row for each config; the lease is held for it from here."""
    if run_id is None:
        code = code_state.code_state()
        if code["dirty"]:
            print(f"warning: evalkit's code has uncommitted changes; this run records commit {code['commit']}"
                  f" + changes {code['diff_sha'][:12]}", flush=True)
        env_id = configs.environment_id(con)
        run_id = con.execute(
            "INSERT INTO parallel_run (test, test_hash, spec, environment_id, evalkit_commit, evalkit_dirty,"
            " evalkit_diff_sha, argv, notes, started_at, status, queue_item_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (name, _hash(plan), db.jdump(plan), env_id, code["commit"], code["dirty"], code["diff_sha"],
             db.jdump(sys.argv), notes, time.time(), "running", lease.queue_item_id)).lastrowid
    else:
        print(f"continuing parallel run {run_id}", flush=True)
        con.execute("UPDATE parallel_run SET status = 'running', finished_at = NULL WHERE id = ?", (run_id,))
    for i, (c, spec) in enumerate(setups.items()):
        made = (db.setup_hash(spec), db.jdump(spec), db.jdump(spec["build"]) if spec.get("build") else None) \
            if spec else (None, None, None)
        con.execute("INSERT INTO parallel_setup (parallel_run_id, position, config, hash, spec, engine_build)"
                    " VALUES (?,?,?,?,?,?) ON CONFLICT (parallel_run_id, config) DO UPDATE SET hash = excluded.hash,"
                    " spec = excluded.spec, engine_build = excluded.engine_build WHERE outcome IS NULL",
                    (run_id, i, c, *made))
    con.commit()
    lease.attach(parallel_run_id=run_id)
    return run_id


def _outcome(con, setup_id: int, outcome: str, detail: str | None = None):
    con.execute("UPDATE parallel_setup SET outcome = ?, detail = ? WHERE id = ?", (outcome, detail, setup_id))
    con.commit()
    print(f"  {OUTCOMES[outcome]}" + (f": {detail}" if detail else ""), flush=True)


def _run_setup(con, root: Path, plan: dict, setup: dict, spec: dict, lease) -> tuple:
    """Every level a config still lacks and its server takes at once, on one server: (outcome, detail). A taken
    port says nothing about the config, so runner.PortBusy ends the run instead."""
    todo = [(w, n) for w in plan["workloads"] for n in plan["levels"] if (w, n) not in setup["levels"]]
    print(f"{setup['config']}: {len(todo)} levels to run", flush=True)
    if not todo:
        return ("done",)
    lease.check()
    texts = {w: prompts(root, w) for w in plan["workloads"]}

    def clients(workload, level, n):
        ask = texts[workload]
        return Clients(srv.url, [request_body(spec, ask[i % len(ask)], plan["workloads"][workload]["max_tokens"], i)
                                 for i in range(n)], level)
    try:
        with runner.Server(spec, root / "data" / "logs", con=con) as srv:
            top, served = max(plan["levels"]), srv.engine.served_parallel(srv.base)
            con.execute("UPDATE parallel_setup SET load_s = ?, server_log = ?, served_parallel = ? WHERE id = ?",
                        (srv.load_s, str(srv.log or ""), served, setup["id"]))
            con.commit()
            fewer = served is not None and served < top
            if fewer:
                top, todo = served, [(w, n) for w, n in todo if n <= served]
                if not todo:
                    return "fewer", _taken(served, plan)
            clients(todo[0][0], top, top).run(lease.check)   # the warm-up: every place of the server once, not stored
            for w, n in todo:
                cl = clients(w, n, plan["requests"][str(n)])
                rows = cl.run(lease.check)
                _store(con, setup["id"], w, n, rows)
                print(f"  {w} x{n}: {_line(level_numbers(rows, n))}", flush=True)
                if cl.stopped:
                    return "stopped", cl.stopped
    except runner.PortBusy:
        raise
    except runner.ServerStartError as e:
        return "start_failed", str(e)
    return ("fewer", _taken(served, plan)) if fewer else ("done",)


def _taken(served: int, plan: dict) -> str:
    return f"{served} of {max(plan['levels'])}"


def _store(con, setup_id: int, workload: str, level: int, rows: list[dict]):
    """A complete level, in one transaction."""
    for r in rows:
        r = {"parallel_setup_id": setup_id, "workload": workload, "level": level, **r}
        con.execute(f"INSERT INTO parallel_request ({', '.join(r)}) VALUES ({', '.join('?' * len(r))})", list(r.values()))
    con.commit()


# ---------- for people ----------

def _num(v, digits=1) -> str:
    return "–" if v is None else f"{v:.{digits}f}"


def _line(x: dict) -> str:
    return (f"{_num(x['total_tps'])} tok/s in all, {_num(x['request_tps'])} per request, time to first token"
            f" {_num(x['ttft_p50_s'], 2)} s, {x['ok']}/{x['requests']} ok")


def _describe(con, root, test, plan, cfgs, run_id):
    """What a dry run prints."""
    have, e = _stored(con, run_id), estimate(con, root, test)
    print(f"parallel test {test['name']}: {len(cfgs)} configs, {' '.join(map(str, test['levels']))} requests at once,"
          f" {test['context']} tokens each; ~{e['eta_s'] // 60} min ({e['basis']})")
    for w, x in plan["workloads"].items():
        print(f"  {w}: {WORKLOADS[w]['does']}, a reply of at most {x['max_tokens']} tokens")
    print("  requests per level: " + ", ".join(f"x{n} {k}" for n, k in plan["requests"].items()))
    if run_id is not None:
        print(f"continues run {run_id}")
    for c, cfg in cfgs.items():
        s = have.get(c)
        state = (OUTCOMES["not_able"] if cfg is None else OUTCOMES[s["outcome"]] if s and s["outcome"] else
                 f"{len(plan['workloads']) * len(plan['levels']) - len(s['levels'] if s else ())} levels to run")
        print(f"  {c}: {state}" + (f"; {explore.setup_text(cfg)}" if cfg else ""))


COLUMNS = (("at once", 7), ("total tok/s", 11), ("gain", 5), ("tok/s per request", 17), ("time to first token", 19), ("p95", 8),
           ("replies", 7), ("failed", 6), ("VRAM MiB", 8), ("power W", 7))


def report(con, name: str, run_id: int | None = None, as_json=False):
    """Print a run of the test (the newest when run_id is None): summary() as a table, or as JSON."""
    r = con.execute("SELECT id FROM parallel_run WHERE test = ? AND id = COALESCE(?, id) ORDER BY id DESC LIMIT 1",
                    (name, run_id)).fetchone()
    if r is None:
        print(f"no run of parallel test {name}" + (f" with id {run_id}" if run_id else ""))
        return
    s = summary(con, r["id"])
    if as_json:
        print(json.dumps(s, ensure_ascii=False))
        return
    run_, test = s["run"], s["test"]
    print(f"parallel test {name}, run {run_['id']} ({run_['status']}, started"
          f" {time.strftime('%F %T', time.localtime(run_['started_at']))}): {s['progress']['done']} of"
          f" {s['progress']['total']} levels; {test['context']} tokens of context per request")
    for w, x in test["workloads"].items():
        print(f"\n{w}: {WORKLOADS[w]['does']}, a reply of at most {x['max_tokens']} tokens" if w in WORKLOADS else f"\n{w}")
        for c in s["setups"]:
            print(f"\n  {c['config']}" + (f" ({c['outcome_text']}{': ' + c['detail'] if c['detail'] else ''})"
                                          if c["outcome"] != "done" and c["outcome"] else ""))
            rows = [y for y in c["levels"] if y["workload"] == w]
            if rows:
                print("    " + "  ".join(f"{t:>{n}}" for t, n in COLUMNS))
            for y in rows:
                cells = (str(y["level"]), _num(y["total_tps"]), _num(y["gain"], 2), _num(y["request_tps"]),
                         _num(y["ttft_p50_s"], 2) + " s", _num(y["ttft_p95_s"], 2) + (" s" if y["ttft_p95_s"] else ""),
                         str(y["ok"]), str(y["requests"] - y["ok"]), _num(y["vram_peak_mib"], 0),
                         _num(y["gpu_power_avg_w"], 0))
                print("    " + "  ".join(f"{v:>{n}}" for v, (_, n) in zip(cells, COLUMNS)))
                if y["failed"]:
                    print("      failed: " + ", ".join(f"{k} {n}" for k, n in y["failed"].items()))
    print(f"\nTotal tok/s counts only the time in which all clients had a request in flight. The 95th percentile needs"
          f" {s['p95_min']} replies.\n{s['level_1_text']}")
