"""Parallel tests end to end on temporary databases and tests/fake_server.py: what several clients gain, failures, a
server that does not start, postpone and continue, the dry run and the report."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml

import fake_server
from conftest import hold_lease, serve, write_yaml
from evalkit import cli, db, engines, lint, parallel, runner, runqueue, specs
from evalkit.engines import Command, External
from test_lint import repo

LEVELS = [1, 2]


def body(n=0):
    return parallel.request_body({"sampling": {"temperature": 0.5}}, "Hello?", 50, n)


def level(srv, clients, requests):
    return parallel.Clients(f"http://127.0.0.1:{srv.server_port}/v1/chat/completions",
                            [body(i) for i in range(requests)], clients)


@pytest.fixture
def stub(tmp_path):
    """Start a fake server in this process: stub(delay, threaded)."""
    up = []

    def start(delay, threaded=True):
        up.append(serve(fake_server.make_server(0, tmp_path, delay=delay, threaded=threaded)))
        return up[-1]
    yield start
    for s in up:
        s.shutdown()


# ---------- the clients ----------

def test_four_clients_on_a_server_with_a_fixed_delay_finish_about_four_times_as_much(stub):
    srv = stub(0.1)
    one = parallel.level_numbers(level(srv, 1, 4).run(), 1)
    four = parallel.level_numbers(level(srv, 4, 16).run(), 4)
    assert 3.2 < four["total_tps"] / one["total_tps"] < 4.8
    assert four["ok"] == 16 and four["ttft_p50_s"] == pytest.approx(0.05, abs=0.04)
    assert four["gen_tokens"] == len(fake_server.DEFAULT_REPLY.split()) and four["cached_tokens"] == 0


def test_a_server_that_takes_one_request_at_a_time_gains_nothing_and_makes_them_wait(stub):
    srv = stub(0.05, threaded=False)
    one = parallel.level_numbers(level(srv, 1, 4).run(), 1)
    four = parallel.level_numbers(level(srv, 4, 12).run(), 4)
    assert 0.7 < four["total_tps"] / one["total_tps"] < 1.3
    assert four["ttft_p50_s"] > 3 * one["ttft_p50_s"]


def test_every_prompt_starts_with_a_line_of_its_own_and_asks_for_the_usage():
    texts = {body()["messages"][0]["content"].split("\n")[0] for _ in range(50)}
    b = body(3)
    assert len(texts) == 50 and b["stream_options"] == {"include_usage": True} and b["stream"] is True
    assert (b["seed"], b["temperature"], b["max_tokens"]) == (parallel.SEED + 3, 0.5, 50)


class Faulty(BaseHTTPRequestHandler):
    """Answers with the status its server's `status` says; 0 drops the connection."""

    def log_message(self, *a):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.server.status:
            out = json.dumps({"error": {"type": "exceed_context_size_error", "message": "too long"}}).encode()
            self.send_response(self.server.status)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)


@pytest.fixture
def faulty():
    s = ThreadingHTTPServer(("127.0.0.1", 0), Faulty)
    s.status = 400
    yield serve(s)
    s.shutdown()


def test_a_refused_request_is_recorded_by_its_kind_and_the_level_goes_on(faulty):
    cl = level(faulty, 2, 8)
    rows = cl.run()
    assert [r["error_kind"] for r in rows] == ["token_limit"] * 8 and cl.stopped is None
    assert "too long" in rows[0]["error_detail"] and rows[0]["duration_s"] > 0


def test_a_lost_server_ends_the_level_after_a_few_failures(faulty):
    faulty.status = 0
    cl = level(faulty, 2, 50)
    rows = cl.run()
    assert {r["error_kind"] for r in rows} == {"server_down"}
    assert parallel.MAX_FAILURES <= len(rows) <= parallel.MAX_FAILURES + 1 and "in a row failed" in cl.stopped


def test_what_the_check_raises_ends_every_client_at_once(stub, monkeypatch):
    monkeypatch.setattr(parallel, "CHECK_S", 0.2)
    srv, before = stub(30), threading.active_count()

    def stop():
        raise runqueue.StopAsked("postpone")
    t = time.time()
    with pytest.raises(KeyboardInterrupt):
        level(srv, 4, 8).run(stop)
    assert time.time() - t < 5
    assert not [x for x in threading.enumerate() if x.name.startswith("client-")]


def test_the_last_client_may_end_between_two_looks_at_it(stub, monkeypatch):
    class Ending(threading.Thread):
        """A client seen alive once and gone at the next look."""
        looks = 0

        def is_alive(self):
            if not self.name.startswith("client-"):
                return super().is_alive()
            self.looks += 1
            return self.looks == 1
    monkeypatch.setattr(threading, "Thread", Ending)
    assert len(level(stub(0), 1, 1).run()) == 1


def test_a_bug_in_a_client_is_raised_not_recorded(stub, monkeypatch):
    monkeypatch.setattr(parallel, "read_stream", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        level(stub(0), 2, 8).run()


# ---------- a run ----------

@pytest.fixture
def root(queue_root, tmp_path, monkeypatch, stub):
    """queue_root with parallel test `pair` of configs a and o, whose servers are one fake server in this process
    (`servers`: the config names started). An engine `command` can take several requests, `external` cannot."""
    write_yaml(tmp_path / "parallel" / "pair.yaml", {"description": "a and o", "configs": ["a", "o"], "levels": LEVELS,
                                                     "context": 2048, "workloads": ["chat"]})
    monkeypatch.setattr(parallel, "MIN_REQUESTS", 4)
    monkeypatch.setattr(parallel, "ROUNDS", 2)
    monkeypatch.setattr(parallel, "prompts", lambda root, w: [f"a {w} question", f"another {w} question"])
    monkeypatch.setattr(Command, "for_parallel", lambda self, cfg, n, context: {
        **cfg, "command": [*cfg["command"], "--slots", str(n), "--context", str(context)]}, raising=False)
    monkeypatch.setattr(External, "for_parallel", lambda self, cfg, n, context: None, raising=False)
    monkeypatch.setenv("EVALKIT_ROOT", str(tmp_path))
    srv = stub(None)   # answers at once; FAKE_SERVER_DELAY (s) slows it

    class FakeServer:
        started, broken = [], {}

        def __init__(self, spec, logdir, keep=False, con=None):
            self.spec, self.pid, self.load_s, self.log = spec, None, 1.5, "server.log"
            self.engine, self.base = engines.of(spec), f"http://127.0.0.1:{srv.server_port}"
            self.url = self.base + "/v1/chat/completions"

        def __enter__(self):
            self.started.append(self.spec["name"])
            if self.spec["name"] in self.broken:
                raise self.broken[self.spec["name"]]
            return self

        def __exit__(self, *a):
            pass
    monkeypatch.setattr(runner, "Server", FakeServer)
    return tmp_path, FakeServer


def go(root, name="pair", **k):
    con = db.connect(root / "data" / "evalkit.sqlite")
    try:
        rid = parallel.run(con, root, name, **k)
        return rid, parallel.summary(con, rid)
    finally:
        con.close()


def rows(root, sql, *args):
    con = db.connect(root / "data" / "evalkit.sqlite", readonly=True)
    try:
        return [tuple(r) for r in con.execute(sql, args)]
    finally:
        con.close()


def test_a_run_stores_every_request_and_its_summary_has_every_level(root, capsys, monkeypatch):
    root, server = root
    monkeypatch.setenv("FAKE_SERVER_DELAY", "0.02")   # two clients gain only on a server that takes some time
    rid, s = go(root, notes="hello")
    assert server.started == ["a", "o"]   # one start each, for the highest level
    assert (s["run"]["status"], s["run"]["notes"], s["run"]["live"], s["progress"]) == (
        "done", "hello", 0, {"done": 4, "total": 4})
    a = s["setups"][0]
    assert (a["config"], a["engine"], a["load_s"], a["outcome"]) == ("a", "command", 1.5, "done")
    assert [(x["workload"], x["level"], x["requests"], x["ok"]) for x in a["levels"]] == [("chat", 1, 4, 4), ("chat", 2, 4, 4)]
    assert a["levels"][0]["gain"] == 1 and a["levels"][1]["gain"] > 1
    assert a["levels"][0]["ttft_p95_s"] is None   # 4 replies are too few
    spec = json.loads(rows(root, "SELECT spec FROM parallel_setup WHERE config = 'a'")[0][0])
    assert "--slots" in spec["launch"]["argv"] and "2" in spec["launch"]["argv"]
    assert rows(root, "SELECT COUNT(*), COUNT(DISTINCT n) FROM parallel_request") == [(16, 4)]   # not the warm-up
    json.dumps(s)   # what --json and the dashboard send
    con = db.connect(root / "data" / "evalkit.sqlite", readonly=True)
    parallel.report(con, "pair")
    con.close()
    out = capsys.readouterr().out
    assert "total tok/s" in out and "95th percentile needs 20 replies" in out


def test_a_run_makes_no_answers_and_no_config_versions(root):
    root, _ = root
    go(root)
    for t in ("sample", "run", "config_version", "config", "fact_answer", "leaderboard"):
        assert rows(root, f"SELECT COUNT(*) FROM {t}") == [(0,)], t


def test_a_config_whose_server_does_not_start_is_recorded_and_the_others_go_on(root):
    root, server = root
    server.broken["a"] = runner.ServerStartError("out of memory; see x.log")
    try:
        _, s = go(root)
    finally:
        server.broken.clear()
    a, o = s["setups"]
    assert (a["outcome"], a["detail"], a["levels"]) == ("start_failed", "out of memory; see x.log", [])
    assert o["outcome"] == "done" and s["run"]["status"] == "done" and s["progress"] == {"done": 4, "total": 4}


def test_a_taken_port_says_nothing_about_the_config_and_ends_the_run(root):
    root, server = root
    server.broken["a"] = runner.PortBusy("something listens")
    try:
        with pytest.raises(runner.PortBusy):
            go(root)
    finally:
        server.broken.clear()
    assert rows(root, "SELECT status FROM parallel_run") == [("failed",)]
    assert rows(root, "SELECT outcome FROM parallel_setup") == [(None,), (None,)]
    _, s = go(root)   # it continues once the port is free
    assert s["run"]["id"] == 1 and s["run"]["status"] == "done"


def test_an_engine_that_cannot_is_recorded_as_not_able(root):
    root, server = root
    write_yaml(root / "parallel" / "mixed.yaml", {"description": "d", "configs": ["x", "a"], "levels": [1],
                                                  "context": 2048, "workloads": ["chat"]})
    _, s = go(root, "mixed")
    x, a = s["setups"]
    assert (x["outcome"], x["engine"], x["hash"]) == ("not_able", None, None) and a["outcome"] == "done"
    assert server.started[-1] == "a"


@pytest.mark.parametrize("served, ran", [(3, [1, 2]), (2, [1, 2]), (1, [1])])
def test_a_server_that_takes_fewer_requests_runs_only_the_levels_it_can(root, monkeypatch, capsys, served, ran):
    """A level above what the server takes at once would time its queue."""
    root, _ = root
    t = yaml.safe_load((root / "parallel" / "pair.yaml").read_text())
    write_yaml(root / "parallel" / "pair.yaml", {**t, "levels": [1, 2, 4]})
    monkeypatch.setattr(Command, "served_parallel", lambda self, base: served, raising=False)
    sizes, init = [], parallel.Clients.__init__
    monkeypatch.setattr(parallel.Clients, "__init__", lambda self, url, bodies, level: (
        sizes.append((len(bodies), level)), init(self, url, bodies, level))[1])
    _, s = go(root)
    a = s["setups"][0]
    assert (a["outcome"], a["served_parallel"], [x["level"] for x in a["levels"]]) == ("fewer", served, ran)
    assert a["outcome_text"] == parallel.OUTCOMES["fewer"] and f"{served} of 4" in a["detail"]
    assert sizes[0] == (served, served)   # the warm-up asks no more either
    assert s["run"]["status"] == "done" and s["progress"] == {"done": 6, "total": 6}
    con = db.connect(root / "data" / "evalkit.sqlite", readonly=True)
    parallel.report(con, "pair")
    con.close()
    assert f"{served} of 4" in capsys.readouterr().out.split("parallel test pair, run")[1]


@pytest.mark.parametrize("served", [None, 2, 5])
def test_a_server_that_takes_them_all_or_does_not_say_runs_every_level(root, monkeypatch, served):
    root, _ = root
    monkeypatch.setattr(Command, "served_parallel", lambda self, base: served, raising=False)
    _, s = go(root)
    assert [(x["outcome"], x["served_parallel"], len(x["levels"])) for x in s["setups"]] == [("done", served, 2)] * 2


def test_the_report_says_level_1_is_not_the_configs_own_speed(root, capsys):
    root, _ = root
    _, s = go(root)
    assert "up to 2 requests of 2048 tokens" in s["level_1_text"] and "not the config's own" in s["level_1_text"]
    con = db.connect(root / "data" / "evalkit.sqlite", readonly=True)
    parallel.report(con, "pair")
    con.close()
    assert s["level_1_text"] in capsys.readouterr().out


def test_a_server_that_goes_away_ends_its_config_and_not_the_run(root, faulty, monkeypatch):
    root, server = root
    faulty.status = 0
    init = server.__init__

    def gone(self, spec, *a, **k):
        init(self, spec, *a, **k)
        if spec["name"] == "a":
            self.url = f"http://127.0.0.1:{faulty.server_port}/v1/chat/completions"
    monkeypatch.setattr(server, "__init__", gone)
    _, s = go(root)
    a, o = s["setups"]
    assert a["outcome"] == "stopped" and "in a row failed" in a["detail"]
    assert a["levels"][0]["failed"]["server_down"] >= 3 and a["levels"][0]["total_tps"] is None
    assert o["outcome"] == "done"


def test_an_interrupted_run_continues_with_the_levels_it_lacks(root, monkeypatch):
    root, server = root
    real, calls = parallel._store, []

    def store(con, setup_id, workload, n, got):
        if len(calls) == 1:   # Ctrl-C in the second level of config a, half its rows written
            real_rows = got[:1]
            con.execute("INSERT INTO parallel_request (parallel_setup_id, workload, level, n, client, started_at, duration_s)"
                        " VALUES (?, ?, ?, 0, 0, 0, 1)", (setup_id, workload, n))
            calls.append(real_rows)
            raise KeyboardInterrupt
        calls.append(n)
        real(con, setup_id, workload, n, got)
    monkeypatch.setattr(parallel, "_store", store)
    with pytest.raises(KeyboardInterrupt):
        go(root)
    assert rows(root, "SELECT status FROM parallel_run") == [("interrupted",)]
    assert rows(root, "SELECT DISTINCT level FROM parallel_request") == [(1,)]   # the level it was in is not stored
    first = rows(root, "SELECT id FROM parallel_request")
    rid, s = go(root)
    assert rid == 1 and s["run"]["status"] == "done" and s["progress"]["done"] == 4
    assert rows(root, "SELECT id FROM parallel_request WHERE id <= 4") == first   # what it had was not run again
    assert server.started == ["a", "a", "o"]
    assert go(root)[0] == 2                                                       # a done run is not continued
    assert go(root, new=True)[0] == 3


def test_a_changed_test_starts_a_new_run(root, monkeypatch):
    root, server = root
    server.broken["o"] = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        go(root)
    server.broken.clear()
    t = yaml.safe_load((root / "parallel" / "pair.yaml").read_text())
    write_yaml(root / "parallel" / "pair.yaml", {**t, "description": "said better"})
    assert go(root)[0] == 1
    server.broken["o"] = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        go(root, new=True)
    server.broken.clear()
    write_yaml(root / "parallel" / "pair.yaml", {**t, "context": 4096})
    assert go(root)[0] == 3


def test_a_config_changed_half_way_starts_a_new_run(root, monkeypatch, capsys):
    root, _ = root
    real = parallel._store

    def once(con, setup_id, workload, n, got):
        if n == 2:
            raise KeyboardInterrupt
        real(con, setup_id, workload, n, got)
    monkeypatch.setattr(parallel, "_store", once)
    with pytest.raises(KeyboardInterrupt):
        go(root)
    monkeypatch.setattr(parallel, "_store", real)
    a = yaml.safe_load((root / "configs" / "a.yaml").read_text())
    write_yaml(root / "configs" / "a.yaml", {**a, "sampling": {"temperature": 0.9}})
    assert go(root)[0] == 2 and "a changed since its first levels" in capsys.readouterr().out


def test_a_run_takes_the_gpu_and_is_live_while_it_holds_it(root, monkeypatch):
    root, _ = root
    seen = []
    real = parallel._store

    def look(con, *a):
        h = runqueue.holder("gpu")
        seen.append((h["purpose"], h["parallel_run_id"], runqueue.describe(h).split(" (")[0],
                     con.execute("SELECT live FROM parallel_test_run").fetchone()[0]))
        real(con, *a)
    monkeypatch.setattr(parallel, "_store", look)
    go(root)
    assert seen[0] == ("parallel", 1, "evalkit parallel, parallel run 1", 1)
    assert runqueue.holder("gpu") is None
    hold_lease(runqueue, "gpu", "run")
    with pytest.raises(runqueue.GpuBusy):
        go(root)


def test_a_dry_run_changes_nothing_and_says_what_would_run(root, capsys):
    root, server = root
    path = root / "data" / "evalkit.sqlite"
    con = db.open_raw(path)
    con.execute("PRAGMA journal_mode=DELETE")
    con.close()
    before = path.read_bytes()
    cli.main(["parallel", "pair", "--dry-run"])
    out = capsys.readouterr().out
    assert "2 levels to run" in out and "--slots 2" not in out and "x1 4, x2 4" in out and "as if one after another" in out
    cli.main(["parallel", "pair", "--report"])
    assert "no run of parallel test pair" in capsys.readouterr().out
    cli.main(["parallel"])
    assert "a and o" in capsys.readouterr().out
    assert path.read_bytes() == before and server.started == []


def test_the_command_runs_and_reports(root, capsys):
    cli.main(["parallel", "pair", "--json"])
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["run"]["test"] == "pair"
    with pytest.raises(SystemExit, match="unknown parallel test 'nope'"):
        cli.main(["parallel", "nope"])


# ---------- the queue ----------

def test_a_parallel_test_is_queued_with_an_estimate_and_retried(root):
    rq = runqueue
    it = rq.add_parallel("pair", notes=" why ", front=True)
    assert (it["kind"], it["parallel"], it["suite"], it["config"], it["state"], it["notes"], it["front"]) == (
        "parallel", "pair", "parallel", "pair", "waiting", "why", True)
    n = 2 * (4 + 4)   # configs x requests; no speeds yet: guessed
    cost = 500 / parallel.GUESS_PROMPT_TPS + 512 / parallel.GUESS_GEN_TPS
    assert it["estimate"]["eta_s"] == round(n * cost + 2 * (parallel.GUESS_LOAD_S + 2 * cost))
    assert "guessed" in it["estimate"]["basis"]
    con = rq.connect(readonly=True)
    row = con.execute("SELECT * FROM queue_item").fetchone()
    con.close()
    assert (row["kind"], row["parallel"], row["suite"], row["config"], row["study"]) == ("parallel", "pair", None, None, None)
    assert rq._command(row) == [str(rq.EVALKIT), "parallel", "pair", "--notes", "why"]
    rq.postpone(it["id"])
    assert rq.read()["items"][0]["state"] == "postponed"
    assert rq.requeue(it["id"])["state"] == "waiting"
    assert rq.retry(it["id"])["parallel"] == "pair"


def test_queue_add_and_list_know_parallel_tests(root, capsys):
    cli.main(["queue", "add", "-p", "pair"])
    cli.main(["queue", "list"])
    assert "waiting     parallel test pair" in capsys.readouterr().out
    with pytest.raises(ValueError, match="unknown parallel test 'nope'"):
        runqueue.add_parallel("nope")
    write_yaml(root[0] / "parallel" / "gone.yaml", {"description": "d", "configs": ["old"], "levels": [1],
                                                    "context": 2048, "workloads": ["chat"]})
    with pytest.raises(ValueError, match="archived"):
        runqueue.add_parallel("gone")


# ---------- the files ----------

GOOD = {"description": "d", "configs": ["base"], "levels": [1, 2], "context": 12288, "workloads": ["chat", "long"]}


@pytest.mark.parametrize("change, message", [
    ({"levels": [2, 1]}, "lowest first"), ({"levels": [1, 1]}, "each level once"), ({"levels": [0]}, "at least 1"),
    ({"levels": []}, "at least 1 item"), ({"configs": ["nope"]}, "'nope' does not exist"),
    ({"configs": ["base", "base"]}, "names one twice"), ({"workloads": ["chatty"]}, "unknown workload 'chatty'"),
    ({"context": 8192}, "workload long needs 9256 tokens"), ({"level": [1]}, "unknown key `level`"),
    ({"name": "other"}, "not the file's name"),
])
def test_a_bad_parallel_test_fails_lint(tmp_path, change, message):
    root = repo(tmp_path, [{"id": "math.a", "prompt": "A?"}], ["math.a"])
    write_yaml(root / "configs" / "base.yaml", {"description": "d", "engine": "external", "url": "http://x/v1",
                                                "served_model": "m"})
    write_yaml(root / "parallel" / "m-engines.yaml", GOOD)
    assert lint.check(root) == []
    write_yaml(root / "parallel" / "m-engines.yaml", {**GOOD, **change})
    errs = lint.check(root)
    assert len(errs) == 1 and "parallel test m-engines" in errs[0] and message in errs[0], errs
    with pytest.raises(specs.SpecError):
        parallel.load_all(root)


def test_a_parallel_tests_name_follows_the_rules(tmp_path):
    root = repo(tmp_path, [{"id": "math.a", "prompt": "A?"}], ["math.a"])
    write_yaml(root / "configs" / "base.yaml", {"description": "d", "engine": "external", "url": "http://x/v1",
                                                "served_model": "m"})
    write_yaml(root / "parallel" / "round1.yaml", GOOD)
    assert any("parallel test round1" in e and "naming" in e for e in lint.check(root))


def test_the_long_prompt_is_the_fixed_text_to_a_line_end():
    from pathlib import Path
    repo_root = Path(__file__).resolve().parent.parent
    [p] = parallel.prompts(repo_root, "long")
    text = (repo_root / parallel.LONG_TEXT).read_text()
    head = p[:-len("\n\n" + parallel.LONG_QUESTION)]
    assert text.startswith(head + "\n") and parallel.LONG_CHARS - 500 < len(head) < parallel.LONG_CHARS
