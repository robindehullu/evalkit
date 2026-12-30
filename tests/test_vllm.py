"""The vLLM adapter (evalkit/engines/vllm.py): its launch command, the size of its KV cache, what it refuses, and the
replies of a real vLLM 0.35.0 (tests/vllm_replies/) through a stub server, to what evalkit records. The checks every
adapter passes are in test_engines.py and test_engine_hooks.py."""
import copy
import json
import re
import sys
import types
from pathlib import Path

import pytest
import yaml

import fake_model
import fake_vllm
from conftest import free_port, serve
from evalkit import engines, harness, parallel, runner, scoring, server_args, specs, structured, sync
from evalkit.engines import vllm
from fake_vllm import saved
from test_engines import QWEN3, expected, files, flat, resolve, scoring_setup, setup, setups   # noqa: F401 (fixtures)
from test_views import history   # noqa: F401 (a fixture)

ROOT = Path(__file__).resolve().parent.parent
E = engines.get("vllm")


def common(name) -> dict:
    return E.common_reply(saved(name)["body"])


def problems(cfg):
    return specs.check_config({k: v for k, v in cfg.items() if k != "name"})


def with_config(files, **conf):
    (files / "hf/config.json").write_text(json.dumps({**QWEN3, **conf}))


@pytest.fixture
def cfg(files):
    return setups(files)["vllm"]


@pytest.fixture
def prelude(cfg):
    """The config the measurements in docs/vllm.md used: BF16 KV, no drafter."""
    return {**cfg, "settings": {"context": 32768}}


# ---------- the launch ----------

def test_vllm_gets_this_command_and_these_variables(files, cfg):
    d, spec = files, resolve(cfg)
    assert spec["launch"]["argv"] == [
        f"{d}/venv/bin/vllm", "serve", f"{d}/hf", "--served-model-name", "evalkit", "--max-model-len", "8192",
        "--max-num-seqs", "1", "--kv-cache-memory-bytes", str((8192 + 64) * 73728), "--generation-config", "vllm",
        "--enable-auto-tool-choice", "--enable-per-request-metrics", "--enable-prompt-tokens-details",
        "--enable-scale-out", "--language-model-only", "--kv-cache-dtype", "fp8", "--spec-method", "ngram",
        "--spec-tokens", "4", "--per-request-spec-decode-metrics", "summary", "--reasoning-parser", "qwen3",
        "--tool-call-parser", "hermes", "--host", "127.0.0.1", "--port", "5999"]
    fixed = {"HF_HUB_OFFLINE": "1", "VLLM_NO_USAGE_STATS": "1", "VLLM_DO_NOT_TRACK": "1"}
    assert spec["env"] == fixed and spec["launch"]["env"] == {**fixed, "CUDA_HOME": "/usr/local/cuda"}
    assert spec["build"] == {"version": ["vllm 0.35.0", "torch 2.14.0"]}
    assert {f["role"] for f in spec["files"]} == {"model/config.json", "model/model.safetensors", "model/chat_template.jinja"}


def test_a_drafter_with_a_checkpoint_of_its_own(files, cfg):
    (files / "draft").mkdir()
    (files / "draft/model.safetensors").write_text("d")
    cfg["settings"].update(drafter={"type": "eagle3", "max_tokens": 3}, kv_size={"per_token": 80000, "per_request": 0})
    assert any("model.drafter" in p for p in problems(cfg))
    cfg["model"]["drafter"] = f"{files}/draft"
    assert problems(cfg) == []
    spec = resolve(cfg)
    assert server_args.get(spec["launch"]["argv"], "--spec-model") == f"{files}/draft"
    assert "drafter/model.safetensors" in {f["role"] for f in spec["files"]}


def test_configs_that_differ_in_their_requests_share_one_server(cfg):
    think = {**cfg, "name": "other", "request_extra": {"chat_template_kwargs": {"enable_thinking": True}}}
    a, b = resolve(cfg), resolve(think)
    assert a["launch"]["argv"] == b["launch"]["argv"] and a["served_model"] == b["served_model"] == "evalkit"


def test_vision_is_loaded_only_when_asked_for_and_there(files, cfg):
    cfg["settings"].update(vision="gpu")
    assert any("no vision tower" in p for p in problems(cfg))
    with_config(files, vision_config={"depth": 2})
    assert problems(cfg) == [] and E.takes_images(cfg)
    assert "--language-model-only" not in resolve(cfg)["launch"]["argv"]


def test_a_new_version_of_vllm_or_a_changed_template_is_a_new_setup(files, cfg):
    cfg["args"] += ["--chat-template", f"{files}/hf/chat_template.jinja"]
    before = setup(cfg)
    assert str(files) not in json.dumps(resolve(cfg)["args"])
    (files / "other.jinja").write_text("t")
    moved = {**cfg, "args": [*cfg["args"][:-1], f"{files}/other.jinja"]}
    assert setup(moved) == before
    (files / "other.jinja").write_text("another")
    assert setup(moved) != before
    meta = files / "venv/lib/python3.12/site-packages/vllm-0.35.0.dist-info/METADATA"
    assert str(meta) in E.program(cfg)
    meta.write_text("Name: vllm\nVersion: 0.36.0\n")
    assert resolve(cfg)["build"]["version"][0] == "vllm 0.36.0" and setup(cfg) != before


def test_an_environment_without_vllm_is_an_error(files, cfg):
    with pytest.raises(FileNotFoundError, match="docs/vllm.md"):
        resolve({**cfg, "build": str(files / "Strata")})


# ---------- the size of the KV cache ----------

def test_the_kv_size_is_what_was_measured_for_prelude(prelude):
    """docs/vllm.md, What fits on this card."""
    assert vllm.kv_cost(prelude) == (147456, 0)
    assert vllm.kv_bytes(prelude) == 4841275392
    fp8 = {**prelude, "settings": {"context": 65536, "kv": "fp8"}}
    assert vllm.kv_bytes(fp8) == 4841275392 - 64 * 73728   # the bytes measured gave 65,664 tokens, a block to spare


def test_the_kv_cache_holds_whole_blocks_for_every_request(prelude):
    assert vllm.kv_bytes({**prelude, "settings": {"context": 1000, "parallel": 3}}) == (3 * 1024 + 64) * 147456
    got = E.for_parallel(prelude, 4, 2000)
    argv = resolve(got)["launch"]["argv"]
    assert [server_args.get(argv, f) for f in ("--max-model-len", "--max-num-seqs", "--kv-cache-memory-bytes")] == [
        "2000", "4", str((4 * 2048 + 64) * 147456)]


@pytest.mark.parametrize("conf, settings, args, why", [
    ({"model_type": "qwen3_5"}, {}, [], "model_type qwen3_5"),
    ({"layer_types": ["full_attention", "linear_attention"]}, {}, [], "whole context"),
    ({"model_type": "mistral", "layer_types": None, "sliding_window": 4096}, {}, [], "whole context"),
    ({}, {"drafter": {"type": "mtp", "max_tokens": 2}}, [], "mtp drafter"),
    ({"quantization_config": {"kv_cache_scheme": {"num_bits": 8}}}, {}, [], "quantizes the KV cache"),
    ({"dtype": "float32"}, {}, [], "float32"),
    ({}, {}, ["--hf-overrides", '{"num_hidden_layers": 2}'], "--hf-overrides"),
], ids=["hybrid model", "hybrid layers", "sliding window", "mtp", "kv scheme", "dtype", "overrides"])
def test_a_kv_size_evalkit_cannot_work_out_must_be_stated(files, prelude, conf, settings, args, why):
    with_config(files, **conf)
    prelude["settings"].update(settings)
    prelude["args"] = [*prelude["args"], *args]
    assert [p for p in problems(prelude) if "kv_size" in p and why in p], problems(prelude)
    with pytest.raises(vllm.KvUnknown, match=re.escape(why)):
        resolve(prelude)
    prelude["settings"]["kv_size"] = {"per_token": 1000, "per_request": 5000}
    assert problems(prelude) == []
    assert vllm.kv_bytes(prelude) == 32768 * 1000 + 5000 + 64000


def test_a_stated_kv_size_is_no_part_of_the_setup(prelude):
    stated = {**prelude, "settings": {**prelude["settings"], "kv_size": {"per_token": 200000, "per_request": 0}}}
    assert setup(stated) == setup(prelude)
    assert resolve(stated)["launch"]["argv"] != resolve(prelude)["launch"]["argv"]


def test_a_checkpoint_that_is_not_here_is_not_judged(cfg, tmp_path):
    """evalkit lint on another device."""
    assert problems({**cfg, "model": {"file": str(tmp_path / "gone")}}) == []


# ---------- what a config may not say ----------

@pytest.mark.parametrize("args, says", [
    (["--max-model-len", 4096], "settings.context"), (["--max_model_len", 4096], "settings.context"),
    (["--max-model-len=4096"], "settings.context"), (["--max-num-s", 4], "settings.parallel"),
    (["--no-enable-scale-out"], "evalkit (on)"), (["--disable-scale-out"], "evalkit (on)"),
    (["--speculative-config", '{"method": "mtp"}'], "settings.drafter"), (["-sc", "{}"], "settings.drafter"),
    (["--speculative-config.method", "mtp"], "settings.drafter"), (["--gpu-memory-utilization", 0.9], "kv_size"),
    (["--config", "x.yaml"], "`args`"), (["--dtype=float16"], "two entries"), (["--max_logprobs", 5], "with dashes"),
    (["stray"], "without a flag"),
])
def test_vllm_refuses_an_argument_evalkit_sets_however_it_is_spelled(cfg, args, says):
    assert any(says in p for p in problems({**cfg, "args": [*args, *cfg["args"]]})), problems(
        {**cfg, "args": [*args, *cfg["args"]]})


@pytest.mark.parametrize("args", [
    ["--speculative-config.prompt_lookup_max", 5], ["--max-num-batched-tokens", 512], ["--dtype", "bfloat16"],
    ["--model-impl", "vllm"], ["--tokenizer-mode", "auto"], ["--no-enable-prefix-caching"]])
def test_vllm_takes_the_other_arguments(cfg, args):
    assert problems({**cfg, "args": [*cfg["args"], *args]}) == []


@pytest.mark.parametrize("edit, says", [
    (lambda c: c.update(args=["--reasoning-parser", "qwen3"]), "--tool-call-parser"),
    (lambda c: c.update(args=["--tool-call-parser", "hermes"]), "--reasoning-parser"),
    (lambda c: c.update(env={"CUDA_HOME": "/x"}), "site.toml"), (lambda c: c.update(env={"HF_HUB_OFFLINE": 0}), "evalkit (1)"),
    (lambda c: c["settings"].pop("context"), "context"), (lambda c: c["settings"].update(vision="cpu"), "vision"),
    (lambda c: c["settings"].update(drafter={"type": "ngram"}), "max_tokens"),
    (lambda c: c["model"].update(drafter="/x"), "model.drafter"),
], ids=["tool parser", "reasoning parser", "cuda", "offline", "context", "vision", "draft length", "drafter file"])
def test_vllm_refuses_a_setup_it_would_decide_by_itself(cfg, edit, says):
    edit(cfg)
    assert any(says in p for p in problems(cfg)), problems(cfg)


def test_an_override_of_the_checkpoints_config_can_change_positions(cfg):
    cfg["args"] += ["--hf-overrides.rope_parameters.factor", 2]
    assert E.position_setup(cfg) == {"--hf-overrides.rope_parameters.factor": "2"}


# ---------- replies ----------

def test_the_speeds_of_a_reply():
    raw = saved("context_end_max_tokens_missing")["body"]
    t = common("context_end_max_tokens_missing")["timings"]
    assert (t["prompt_n"], t["predicted_n"]) == (28497, 175)
    assert t["predicted_per_second"] == pytest.approx(37.7, abs=0.05)   # 12.4 by vLLM's own tokens_per_second
    assert raw["metrics"]["tokens_per_second"] == pytest.approx(12.4, abs=0.05)
    assert t["prompt_per_second"] == pytest.approx(3006, abs=5)
    assert 1000 * t["predicted_n"] / t["predicted_ms"] == pytest.approx(t["predicted_per_second"])
    assert "draft_n" not in t


def test_the_prompt_speed_counts_only_tokens_not_from_the_cache():
    raw = saved("tools_think_result_reasoning_sent")["body"]
    t = common("tools_think_result_reasoning_sent")["timings"]
    assert raw["usage"]["prompt_tokens_details"]["cached_tokens"] == 384 and t["prompt_n"] == 440 - 384
    assert t["prompt_per_second"] == pytest.approx(1000 * 56 / raw["metrics"]["time_to_first_token_ms"])


def test_a_reply_of_one_token_has_no_decode_speed():
    t = common("tokenize_messages_check")["timings"]
    assert t["predicted_n"] == 1 and not {"predicted_ms", "predicted_per_second"} & set(t)


def test_drafted_and_accepted_tokens():
    """The field names are vLLM 0.35.0's source; no saved reply was made with a drafter."""
    raw = copy.deepcopy(saved("chat_think")["body"])
    raw["metrics"]["speculative_decoding"] = {"num_spec_steps": 10, "num_draft_tokens": 40, "num_accepted_draft_tokens": 25}
    t = E.common_reply(raw)["timings"]
    assert (t["draft_n"], t["draft_n_accepted"]) == (40, 25)


def test_reasoning_content_and_tool_calls_in_the_common_form():
    raw = saved("chat_think")["body"]
    before = copy.deepcopy(raw)
    msg = E.common_reply(raw)["choices"][0]["message"]
    assert raw == before
    assert msg["reasoning_content"] == raw["choices"][0]["message"]["reasoning"]
    assert msg["content"].startswith("To find") and raw["choices"][0]["message"]["content"].startswith("\n\nTo find")
    cut = common("chat_think_cut")["choices"][0]
    assert cut["message"]["content"] == "" and cut["message"]["reasoning_content"] and cut["finish_reason"] == "length"
    plain = common("chat_nothink")["choices"][0]["message"]
    assert "reasoning_content" not in plain
    call = common("tools_nothink_call")["choices"][0]
    assert call["message"]["content"] == "" and call["finish_reason"] == "tool_calls"
    assert call["message"]["tool_calls"][0]["function"]["name"] == "list_files"


@pytest.mark.parametrize("reply", [{}, {"choices": []}, {"choices": [None]}, {"choices": [{}]}, [], None,
                                   {"choices": [{"message": None}], "metrics": {}, "usage": None}])
def test_a_reply_with_parts_missing_is_left_alone(reply):
    assert E.common_reply(copy.deepcopy(reply)) == reply


# ---------- a stub vLLM (fake_vllm.py) ----------

@pytest.fixture
def server():
    httpd = fake_vllm.make_server(0)
    serve(httpd)
    yield httpd
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def running(monkeypatch):
    """vLLM's replies from a server evalkit did not start: the adapter, with `url` as the external engine has it."""
    class Running(engines.external.External):
        name = "running-vllm"
        common_reply, grammar_fields = E.common_reply, E.grammar_fields
        context = 28672

        def chat_request(self, spec, body):
            return E.chat_request({"settings": {"context": self.context}}, body)
    monkeypatch.setitem(engines.ENGINES, "running-vllm", Running())


def test_ready_only_when_health_answers(server):
    assert E.ready(server.base)
    assert not E.ready(f"http://127.0.0.1:{free_port()}")   # nothing listens while it loads
    server.health = 500
    assert not E.ready(server.base)
    server.health = 503
    with pytest.raises(engines.EngineFailed, match="died"):
        E.ready(server.base)


def test_the_context_and_the_tokens_the_server_tells(server, cfg):
    assert E.served_context(server.base) == 28672
    assert E.tokenize(cfg, ["ab", "c"], server.base) == [fake_model.tokenize("ab"), fake_model.tokenize("c")]
    assert server.seen[0] == ("/tokenize", {"prompt": "ab", "add_special_tokens": False})
    msgs = [{"role": "user", "content": "hi"}]
    assert E.count_tokens(server.base, msgs) == len(json.dumps(msgs))
    assert server.seen[-1] == ("/tokenize", {"messages": msgs})


@pytest.fixture
def program(files, cfg):
    """The environment's `vllm` program, as the fake server."""
    f = files / "venv/bin/vllm"
    f.write_text(f'#!/bin/sh\nexec {sys.executable} {fake_vllm.__file__} "$@"\n')
    f.chmod(0o755)
    return {**cfg, "port": free_port(), "load_timeout": 20}


def test_evalkit_starts_a_vllm_server_and_asks_it(queue_root, program, monkeypatch):
    monkeypatch.setenv("VLLM_MAX_TOKENIZE_TOKENS", "5")   # left in the shell: it never reaches the server
    logs = queue_root.ROOT / "data" / "logs"
    with runner.Server(resolve(program), logs) as srv:
        started = json.loads(srv.log.read_text().splitlines()[-1])
        reply = srv.chat({"messages": [{"role": "user", "content": "hi"}]}, 10)
    assert started["env"] == {"CUDA_HOME": "/usr/local/cuda", "HF_HUB_OFFLINE": "1", "VLLM_DO_NOT_TRACK": "1",
                              "VLLM_NO_USAGE_STATS": "1"}
    assert reply == saved("chat_think")["body"]


def test_a_vllm_server_with_less_context_fails_the_start(queue_root, program):
    program["env"] = {"STUB_CONTEXT": 4096}
    with pytest.raises(runner.ServerStartError, match="4096 tokens of context.*8192"):
        with runner.Server(resolve(program), queue_root.ROOT / "data" / "logs"):
            pass


def record(history, server, chat, suite="extra"):
    root, con = history
    path = root / "configs" / "alpha.yaml"
    path.write_text(yaml.safe_dump({**yaml.safe_load(path.read_text()), "engine": "running-vllm",
                                    "url": server.base + "/v1", "served_model": "evalkit"}))
    sync.run(con, root, log=lambda *a: None)
    server.chat = chat
    run_id = runner.run(con, root, suite, "alpha", reps=1, auto_grade=False)
    rows = con.execute("SELECT * FROM sample WHERE run_id = ?", (run_id,)).fetchall()
    body, message = saved(chat)["body"], saved(chat)["body"]["choices"][0]["message"]
    for r in (json.loads(r["response"]) for r in rows if r["status"] == "ok"):   # as vLLM words it, put together again
        got = r["choices"][0]["message"]
        assert (got["content"], got.get("reasoning")) == (message["content"] or "", message.get("reasoning"))
        assert (r["usage"], r["metrics"]) == (body["usage"], body["metrics"])
    assert rows
    return rows


def test_an_answer_cut_by_the_end_of_the_context_is_recorded_as_cut(history, server, running):
    """vLLM ends the reply at the context when the prompt leaves less than max_tokens: finish_reason length, and the
    counts add up to it."""
    for r in record(history, server, "context_end_max_tokens_missing"):
        assert (r["status"], r["finish_reason"], r["prompt_tokens"], r["gen_tokens"]) == ("ok", "length", 28497, 175)
        assert r["gen_tps"] == pytest.approx(37.7, abs=0.05) and json.loads(r["response"])["usage"]["total_tokens"] == 28672
        assert r["content"].startswith("Okay") and r["reasoning"] is None


def test_an_answer_cut_while_thinking_has_empty_content(history, server, running):
    for r in record(history, server, "chat_think_cut"):
        assert (r["status"], r["finish_reason"], r["content"]) == ("ok", "length", "")
        assert r["reasoning"].strip().startswith("Okay, so I need")


@pytest.mark.parametrize("asked, sent", [(32768, 8192), (8193, 8192), (8192, 8192), (100, 100), (None, None)])
def test_a_request_asks_for_no_more_than_the_context(cfg, asked, sent):
    body = {"messages": [], **({"max_tokens": asked} if asked else {})}
    before = dict(body)
    assert E.chat_request(cfg, body).get("max_tokens") == sent and body == before


def test_a_suite_that_allows_more_than_the_context_is_answered(history, server, running):
    """vLLM refuses a max_tokens above its context; the stored request is the one that was sent."""
    server.context = engines.get("running-vllm").context = 5
    rows = record(history, server, "chat_think")
    assert all(json.loads(r["params"])["max_tokens"] > 5 for r in rows)
    assert {(r["status"], json.loads(r["request"])["max_tokens"]) for r in rows} == {("ok", 5)}
    assert {b["max_tokens"] for p, b in server.seen if p.endswith("/chat/completions")} == {5}


@pytest.mark.parametrize("module", ["h2h2", "h2h3"])
def test_a_harness_that_allows_more_than_the_context_is_answered(server, running, monkeypatch, module):
    mod = harness._module(ROOT, module)
    task = next(t["id"] for t in mod.all_tasks() if t.get("cat") == "single")
    server.context = engines.get("running-vllm").context = 1000
    monkeypatch.setattr(engines.get("running-vllm"), "own_token_count", True, raising=False)
    monkeypatch.setattr(engines.get("running-vllm"), "count_tokens", E.count_tokens, raising=False)
    spec = {"name": "v", "engine": "running-vllm", "url": server.base + "/v1", "served_model": "evalkit"}
    srv = types.SimpleNamespace(base=server.base, url=server.base + "/v1/chat/completions")
    _, _, failure = harness.run(ROOT, srv, spec, {"harness": {"module": module, "task": task}}, {"seed": 1}, 1)
    assert failure is None
    assert {b["max_tokens"] for p, b in server.seen if p.endswith("/chat/completions")} == {1000}


@pytest.mark.parametrize("name, kind", [
    ("error_max_tokens_over_context", runner.RequestRefused), ("error_prompt_too_long", runner.ContextFull), ("error_prompt_far_too_long", runner.ContextFull),
    ("error_broken_grammar", runner.RequestRefused), ("error_unknown_model", runner.RequestRefused)])
def test_what_a_refused_request_was(server, name, kind):
    server.chat = name
    req = runner.urllib.request.Request(server.base + "/v1/chat/completions", data=b"{}")
    with pytest.raises(runner.urllib.error.HTTPError) as e:
        runner.urllib.request.urlopen(req)
    assert type(runner.answer_error(e.value)) is kind


def test_the_grammar_field_is_the_one_the_saved_replies_were_made_with():
    sent = saved("grammar_int_think")["request"]["body"]["structured_outputs"]
    made = structured.fields({"engine": "vllm"}, [("ANSWER", "int")])["structured_outputs"]
    assert list(sent) == list(made) == ["grammar"] and made["grammar"].startswith("root ::= ")


@pytest.mark.parametrize("name", ["stream", "stream_tools"])
def test_the_parallel_client_reads_a_vllm_stream(name):
    d = saved(name)
    lines = [(e + "\n").encode() for e in d["first"] + d["middle"] + d["last"]]
    ticks = iter(range(1000))
    got = parallel.read_stream("u", lines, lambda: next(ticks), 10**6)
    assert got["usage"]["completion_tokens"] > 0
    if name == "stream":
        assert got["first"] is not None


def test_the_64k_harness_ends_on_a_tool_call_with_broken_json(server, running, monkeypatch):
    """vLLM leaves the call in `content` without tool_calls, finish_reason stop: the model's own end, graded as it is."""
    mod = harness._module(ROOT, "h2h3")
    task = next(t["id"] for t in mod.all_tasks() if t.get("cat") == "agent")
    server.chat = "tools_think_result_reasoning_sent"
    raw = saved(server.chat)["body"]["choices"][0]
    assert "<tool_call>" in raw["message"]["content"] and not raw["message"].get("tool_calls")
    monkeypatch.setattr(engines.get("running-vllm"), "own_token_count", True, raising=False)
    monkeypatch.setattr(engines.get("running-vllm"), "count_tokens", E.count_tokens, raising=False)
    spec = {"name": "v", "engine": "running-vllm", "url": server.base + "/v1", "served_model": "evalkit"}
    srv = types.SimpleNamespace(base=server.base, url=server.base + "/v1/chat/completions")
    _, rec, failure = harness.run(ROOT, srv, spec, {"harness": {"module": "h2h3", "task": task}}, {"seed": 1}, 1)
    assert failure is None and rec["stop"] == "stopped without finish"
    row = runner.harness_row(rec, failure)
    assert row["status"] == "ok" and row["gen_tokens"] == 22 and row["prompt_tokens"] == 56
    chats = [b for p, b in server.seen if p.endswith("/chat/completions")]
    assert chats[0]["model"] == "evalkit" and any(p == "/tokenize" and "messages" in b for p, b in server.seen)


# ---------- scoring ----------

def test_vllm_scores_every_position_on_its_running_server(scoring_setup, server):
    text = scoring_setup["text"]
    got = scoring.score(scoring_setup["cfg"]["vllm"], scoring_setup["logs"], base=server.base, text=text)
    assert flat(got) == [(s, k, pytest.approx(lp, abs=1e-4)) for s, k, lp in expected(text, "many")]
    assert all(len(t) == scoring.TOP for s in got.segments for t in s.top)
    asked = [b for p, b in server.seen if p == "/inference/v1/generate"]
    assert [(len(b["token_ids"]), b["sampling_params"]["prompt_logprob_start"]) for b in asked] == [(20, 7), (45, 29)]


def test_a_position_vllm_leaves_out_is_an_error(scoring_setup, server):
    server.drop = 12
    with pytest.raises(scoring.ScoreError, match="position 12"):
        scoring.score(scoring_setup["cfg"]["vllm"], scoring_setup["logs"], base=server.base, text=scoring_setup["text"])


def test_a_refused_score_is_an_error(server, cfg):
    with pytest.raises(scoring.ScoreError, match="400"):
        E.logprobs(cfg, [([1, 2, 3], 3, 0)], 10, server.base)


def test_the_saved_scores_are_read_at_the_right_positions(cfg, monkeypatch):
    """Entry k is about token k given the ones before it: the saved reply names the text's real tokens."""
    d = saved("score_generate")
    shown, real = d["body"]["prompt_logprobs"]["shown"], {int(k): v for k, v in d["real_next_tokens"].items()}
    ids = [real.get(k, 0) for k in range(700)]
    rows = [shown.get(str(k)) for k in range(700)]
    monkeypatch.setattr(vllm, "post_json", lambda *a: {"prompt_logprobs": rows})
    (part,) = E.logprobs(cfg, [(ids, 32, 2)], 10, "http://x")
    assert part[0].lp == pytest.approx(-1.3947768) and part[0].top[0] == (4769, pytest.approx(-0.8947768))
    assert len(part[0].top) == 10


# ---------- the log ----------

def test_the_weights_and_the_kv_cache_from_the_log(tmp_path):
    log = tmp_path / "s.log"
    log.write_text(
        "(EngineCore pid=1) INFO 12-22 16:44:24 [model_runner.py:461] Model loading took 17.04 GiB memory and 10.3 seconds\n"
        "(EngineCore pid=1) INFO 12-22 16:44:27 [gpu_worker.py:779] Initial free memory 23.24 GiB, reserved 3.97 GiB memory "
        "for KV Cache as specified by kv_cache_memory_bytes config and skipped memory profiling.\n")
    assert E.buffers(log) == {"model": 17449, "KV": 4065}
    assert E.buffers(tmp_path / "none.log") == {}


def test_vllm_declares_what_it_reads_and_lacks():
    assert "VLLM_" in E.env_prefixes and "HF_" in E.env_prefixes
    assert (E.studies, E.scores_on_server, E.score_positions, E.own_token_count) == (True, True, "many", True)
    assert not (E.distributions or E.cache_control or E.fit_tool)
