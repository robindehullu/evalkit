"""What an engine may do differently without any other code knowing which engine it is: the shape of its replies
(Engine.common_reply), the request fields that enforce a grammar (Engine.grammar_fields), how its server is set up
for several requests at once (Engine.for_parallel) and how many it then takes (Engine.served_parallel)."""
import copy
import json
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

from conftest import serve
from evalkit import engines, explore, harness, migrations, runner, server_args, specs, structured, sync
from evalkit.engines.external import External
from test_engines import NAMES, files, resolve, run_config, setup, setups   # noqa: F401 (files: a fixture)
from test_explore_passes import Quiet
from test_runner_errors import stub
from test_views import history   # noqa: F401 (a fixture)

ROOT = Path(__file__).resolve().parent.parent


# ---------- replies of another shape ----------

class Foreign(External):
    """An engine whose replies have a shape of their own: the reasoning under `thoughts`, the speeds under `stats`."""
    name = "foreign"

    def common_reply(self, reply):
        if "stats" not in reply:
            return reply
        s, choice = reply["stats"], reply["choices"][0]
        msg = {**choice["message"], "reasoning_content": choice["message"].get("thoughts")}
        return {**reply, "choices": [{**choice, "message": msg}],
                "timings": {"prompt_n": s["read"], "prompt_ms": 1000 * s["read_s"], "prompt_per_second": s["read"] / s["read_s"],
                            "predicted_n": s["wrote"], "predicted_ms": 1000 * s["wrote_s"],
                            "predicted_per_second": s["wrote"] / s["wrote_s"], "draft_n": 8, "draft_n_accepted": 6}}

    def grammar_fields(self, grammar):
        return {"rules": {"gbnf": grammar}}


RAW = {"choices": [{"message": {"role": "assistant", "content": "ANSWER: 4", "thoughts": "two and two"},
                    "finish_reason": "stop"}],
       "stats": {"read": 100, "read_s": 0.5, "wrote": 60, "wrote_s": 2.0}}


@pytest.fixture
def foreign(monkeypatch):
    eng = Foreign()
    monkeypatch.setitem(engines.ENGINES, eng.name, eng)
    return eng


def test_a_suite_answer_of_another_shape_has_its_speeds_and_reasoning_and_keeps_the_raw_reply(history, foreign):
    root, con = history
    httpd = stub(lambda n: (200, RAW))
    path = root / "configs" / "alpha.yaml"
    path.write_text(yaml.safe_dump({**yaml.safe_load(path.read_text()), "engine": "foreign",
                                    "url": f"http://127.0.0.1:{httpd.server_port}/v1"}))
    sync.run(con, root, log=lambda *a: None)
    try:
        run_id = runner.run(con, root, "extra", "alpha", reps=1, auto_grade=False)
    finally:
        httpd.shutdown()
    rows = con.execute("SELECT * FROM sample WHERE run_id = ?", (run_id,)).fetchall()
    assert rows
    for r in rows:
        assert (r["status"], r["content"], r["reasoning"]) == ("ok", "ANSWER: 4", "two and two")
        assert (r["prompt_tokens"], r["prompt_tps"], r["gen_tokens"], r["gen_tps"]) == (100, 200.0, 60, 30.0)
        assert (r["draft_n"], r["draft_accepted"]) == (8, 6)
        assert json.loads(r["response"]) == RAW


def test_a_study_probe_of_another_shape_has_its_speeds_and_reasoning(tmp_path, foreign, monkeypatch):
    monkeypatch.setattr(runner, "Sampler", Quiet)
    con = migrations.migrated(tmp_path / "e.sqlite")
    con.execute("PRAGMA foreign_keys = OFF")
    srv = types.SimpleNamespace(engine=foreign, pid=None, chat=lambda body, timeout: copy.deepcopy(RAW))
    row = explore.Probe(con, srv, {}, 1, 1, {"seed": 1}).ask("decode:x", "p", 10)
    assert (row["status"], row["prompt_tokens"], row["prompt_tps"], row["gen_tokens"], row["gen_tps"], row["draft_n"],
            row["draft_accepted"]) == ("ok", 100, 200.0, 60, 30.0, 8, 6)
    assert row["text"] == "two and two\n</think>\nANSWER: 4"
    con.close()


@pytest.mark.parametrize("module, cat", [("h2h2", "single"), ("h2h2", "agent"), ("h2h3", "single"), ("h2h3", "agent")])
def test_a_harness_record_of_another_shape_has_its_speeds(foreign, monkeypatch, module, cat):
    """h2h2 posts a body, h2h3 a path and a body; only chat replies are translated, never h2h3's token counts."""
    mod = harness._module(ROOT, module)
    task = next(t["id"] for t in mod.all_tasks() if t.get("cat") == cat)
    translated, posts = [], []
    real = foreign.common_reply
    monkeypatch.setattr(foreign, "common_reply", lambda r: translated.append(real(r)) or translated[-1], raising=False)

    def post(*args, **kw):
        path = args[0] if isinstance(args[0], str) else "/v1/chat/completions"
        posts.append(path)
        if path.endswith("/apply-template"):
            return {"prompt": "p"}
        return {"tokens": [1, 2, 3]} if path.endswith("/tokenize") else copy.deepcopy(RAW)

    monkeypatch.setattr(mod, "post", post)
    spec = {"name": "f", "engine": "foreign", "url": "http://127.0.0.1:9/v1", "served_model": "m"}
    srv = types.SimpleNamespace(base="http://127.0.0.1:9", url="http://127.0.0.1:9/v1/chat/completions")
    _, rec, failure = harness.run(ROOT, srv, spec, {"harness": {"module": module, "task": task}}, {"seed": 1}, 1)
    row = runner.harness_row(rec, failure)
    assert failure is None
    assert (row["prompt_tokens"], row["prompt_tps"], row["gen_tokens"], row["gen_tps"]) == (100, 200.0, 60, 30.0)
    chats = [p for p in posts if p.endswith("/chat/completions")]
    assert len(translated) == len(chats) == 1
    assert translated[0]["choices"][0]["message"]["reasoning_content"] == "two and two"   # what the harness was given


@pytest.mark.parametrize("name", NAMES)
def test_a_reply_in_the_common_form_stays_as_it_is(name):
    reply = {"choices": [{"message": {"content": "x", "reasoning_content": "y"}}], "timings": {"prompt_n": 1}}
    before = copy.deepcopy(reply)
    assert engines.get(name).common_reply(reply) == before and reply == before


@pytest.mark.parametrize("name", [n for n in NAMES if n != "vllm"])
def test_a_request_is_sent_as_it_was_made(name):
    body = {"messages": [], "max_tokens": 10**6}
    assert engines.get(name).chat_request({"settings": {"context": 5}}, body) == {"messages": [], "max_tokens": 10**6}


# ---------- grammars ----------

@pytest.mark.parametrize("name", NAMES)
def test_who_takes_a_grammar(name):
    field = {"llama-server": lambda g: {"grammar": g}, "external": lambda g: {"grammar": g},
             "vllm": lambda g: {"structured_outputs": {"grammar": g}}}.get(name)
    takes, field = field is not None, field or (lambda g: {})
    assert engines.get(name).grammar_fields("g") == field("g")
    spec, lines = {"engine": name}, [("ANSWER", "int")]
    assert structured.enforces(spec) is takes
    assert structured.fields(spec, lines) == field(structured.grammar(lines))


def test_an_engine_names_its_own_grammar_field_and_a_config_can_opt_out(foreign):
    lines = [("ANSWER", "int")]
    assert structured.enforces({"engine": "foreign"})
    assert structured.fields({"engine": "foreign"}, lines) == {"rules": {"gbnf": structured.grammar(lines)}}
    assert structured.fields({"engine": "foreign"}, []) == {}
    off = {"engine": "foreign", "structured_output": False}
    assert not structured.enforces(off) and structured.fields(off, lines) == {}
    assert not structured.enforces({"engine": "an import without an engine"})


# ---------- several requests at once ----------

PARALLEL = ("llama-server", "qengine", "strata", "vllm")


@pytest.mark.parametrize("name", NAMES)
def test_who_can_be_set_up_for_parallel_requests(files, name):
    cfg = setups(files)[name]
    before = copy.deepcopy(cfg)
    got = engines.get(name).for_parallel(cfg, 4, 2048)
    assert cfg == before
    if name not in PARALLEL:
        assert got is None
        return
    assert specs.check_config({k: v for k, v in got.items() if k != "name"}) == []
    assert setup(got) != setup(cfg)
    assert got == engines.get(name).for_parallel(got, 4, 2048)   # a changed config changes to the same again
    got["settings"]["context"] = 1
    assert cfg == before   # nothing in it is shared with the config it came from


def test_llama_server_shares_one_cache_and_caps_each_request(files):
    cfg = {**setups(files)["llama-server"], "args": ["-ngl", 99, "-np", 1, "--no-kv-unified", "--jinja"]}
    got = engines.get("llama-server").for_parallel(cfg, 4, 2048)
    argv = resolve(got)["launch"]["argv"]
    assert server_args.get(argv, "-c") == "8192" and argv.count("-c") == 1
    assert got["args"] == ["-ngl", "99", "-np", "4", "--jinja", "--kv-unified", "--kv-unified-per-slot", "2048"]


def test_llama_server_for_one_request_shares_nothing(files):
    got = engines.get("llama-server").for_parallel(setups(files)["llama-server"], 1, 2048)
    assert got["args"] == ["-ngl", "99", "--jinja", "--parallel", "1"] and got["settings"]["context"] == 2048


def test_llama_server_without_settings_gets_a_context(files):
    cfg = {"name": "c", "engine": "llama-server", "build": f"{files}/llama-server", "model": {"file": f"{files}/model.gguf"}}
    got = engines.get("llama-server").for_parallel(cfg, 2, 1000)
    assert got["settings"] == {"context": 2000} and "settings" not in cfg


def test_qengine_gets_the_seats_and_a_pool_for_all_of_them(files):
    """On one card its KV pool is one --max-ctx, which all conversations share."""
    spec = resolve(engines.get("qengine").for_parallel(setups(files)["qengine"], 4, 2048))
    assert spec["launch"]["env"]["FLASH_MAX_SEQS"] == "4"
    assert server_args.get(spec["launch"]["argv"], "--max-ctx") == "8192"


def test_strata_gets_the_slots_and_the_context_of_each(files):
    """Every slot is a session of --max-context tokens."""
    spec = resolve(engines.get("strata").for_parallel(setups(files)["strata"], 4, 2048))
    argv, rc = spec["launch"]["argv"], run_config(spec)
    assert argv[argv.index("--parallel") + 1] == "4" and argv.count("--parallel") == 1
    assert rc["parallel"] == 4 and rc["args"][rc["args"].index("--max-context") + 1] == "2048"


@pytest.mark.parametrize("name, most", [("llama-server", 256), ("qengine", 32), ("strata", 8)])
def test_more_requests_than_the_engine_has_slots_for(files, name, most):
    cfg, e = setups(files)[name], engines.get(name)
    full = e.for_parallel(cfg, most, 2048)
    assert full is not None and e.for_parallel(cfg, most + 1, 2048) is None
    if "parallel" in full["settings"]:
        full["settings"]["parallel"] += 1
        assert specs.check_config({k: v for k, v in full.items() if k != "name"}) == [
            f"config.settings.parallel: at most {most}, is {most + 1}"]


@pytest.mark.parametrize("name", ["qengine", "strata", "vllm"])
def test_one_request_at_a_time_is_the_same_setup_said_or_not(files, name):
    cfg = setups(files)[name]
    one = {**cfg, "settings": {**cfg["settings"], "parallel": 1}}
    assert specs.check_config({k: v for k, v in one.items() if k != "name"}) == []
    assert resolve(one) == resolve(cfg) and "parallel" not in resolve(one)["settings"]
    assert setup(engines.get(name).for_parallel(cfg, 1, cfg["settings"]["context"])) == setup(cfg)


# ---------- how many requests the running server takes ----------

STATUS = {   # engine: the path it is asked at and what its server answers there, cut to what matters
    "llama-server": ("/props", {"default_generation_settings": {"n_ctx": 2048}, "total_slots": 4}),
    "qengine": ("/props", {"total_slots": 4, "slots_active": 1, "slots_peak": 2, "max_num_seqs": 4}),
    "strata": ("/v1/status", {"service": "strata", "concurrency": {"serving": 4, "requested": 8}}),
}


@pytest.mark.parametrize("name", NAMES)
def test_a_running_server_says_how_many_requests_it_takes_at_once(name):
    """The number it runs, not the one asked for (Strata names both) or in use now (QEngine). vLLM has no route that
    says it."""
    path, reply = STATUS.get(name, ("/", {}))
    asked = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            asked.append(self.path)
            out = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    httpd = serve(HTTPServer(("127.0.0.1", 0), H))
    try:
        got = engines.get(name).served_parallel(f"http://127.0.0.1:{httpd.server_port}")
    finally:
        httpd.shutdown()
    assert (got, asked) == ((4, [path]) if name in STATUS else (None, []))
