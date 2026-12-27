"""The engine adapters (evalkit/engines/): what every one of them owes the rest of evalkit, what makes two setups the
same, and how evalkit starts their servers. A new engine gets a full config in `setups` and has to pass the same
checks."""
import contextlib
import copy
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import textwrap
import time
import types

from pathlib import Path

import pytest

from conftest import free_port, queue_db
from evalkit import configs, db, engines, runner, specs


# prelude-sft-v0.2's config.json, cut to what the size of its KV cache comes from
QWEN3 = {"model_type": "qwen3", "dtype": "bfloat16", "head_dim": 128, "hidden_size": 4096, "num_attention_heads": 32,
         "num_hidden_layers": 36, "num_key_value_heads": 8, "layer_types": ["full_attention"] * 36, "sliding_window": None}


@pytest.fixture
def files(tmp_path):
    for name in ("model", "vision", "drafter", "other"):
        (tmp_path / f"{name}.gguf").write_bytes(name.encode())
    binary = tmp_path / "llama-server"
    binary.write_text("#!/bin/sh\necho 'version: 1 (abc)'\n")
    binary.chmod(0o755)
    (tmp_path / "server.py").write_text("pass")
    for f in ("QEngine/server/app.py", "QEngine/build/libqflash.so", "ckpt/model.safetensors", "ckpt/config.json",
              "ckpt/notes.md", "dflash2.safetensors"):
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text(f)
    (tmp_path / "Strata/terminal/serve").mkdir(parents=True)
    shutil.copy(Path(__file__).with_name("fake_strata.py"), tmp_path / "Strata/terminal/serve/server.py")
    for f in ("Strata/build-q4lite/strata", "sp/pack/dense.bin", "sp/pack/index.txt", "sp/pack/tokenizer/tokenizer.json",
              "sp/trunk40.gguf", "ple.gguf", "ranks.bin", "mtp-rt/experts.bin", "mtp-rt/draft_vocab.bin"):
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text(f)
    (tmp_path / "Strata/build-q4lite/strata").write_text("#!/bin/sh\necho 'strata 0.1.84'\n")
    (tmp_path / "Strata/build-q4lite/strata").chmod(0o755)
    for f, text in {"hf/config.json": json.dumps(QWEN3), "hf/model.safetensors": "weights", "hf/chat_template.jinja": "t",
                    "hf/README.md": "r", "venv/bin/vllm": "#!/bin/sh\n",
                    **{f"venv/lib/python3.12/site-packages/{n}-{v}.dist-info/METADATA": f"Name: {n}\nVersion: {v}\n"
                       for n, v in (("vllm", "0.35.0"), ("torch", "2.14.0"))}}.items():
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text(text)
    return tmp_path


def setups(d):
    """engine -> a full config of it."""
    return {
        "llama-server": {"name": "c", "engine": "llama-server", "build": f"{d}/llama-server",
                         "model": {"file": f"{d}/model.gguf", "vision": f"{d}/vision.gguf", "drafter": f"{d}/drafter.gguf"},
                         "settings": {"context": 8192, "vision": "cpu", "drafter": {"type": "mtp", "max_tokens": 2}, "kv": "q8_0"},
                         "args": ["-ngl", "99", "--jinja"], "env": {"CUDA_VISIBLE_DEVICES": 0}, "port": 5999},
        "qengine": {"name": "c", "engine": "qengine", "build": f"{d}/QEngine",
                    "model": {"file": f"{d}/ckpt", "drafter": f"{d}/dflash2.safetensors"},
                    "settings": {"context": 8192, "vision": "gpu", "drafter": {"type": "dflash2"}, "kv": "q4"},
                    "args": ["--empty-retry", 0, "--loop-guard-tokens", 600, "--loop-guard-turns", 0, "--presence-penalty", 0],
                    "port": 5999},
        "strata": {"name": "c", "engine": "strata", "build": f"{d}/Strata/build-q4lite/strata", "python": sys.executable,
                   "model": {"file": f"{d}/sp/pack", "native": f"{d}/sp/trunk40.gguf", "dense": f"{d}/sp/trunk40.gguf",
                             "ple": f"{d}/ple.gguf", "profile": f"{d}/ranks.bin", "drafter": f"{d}/mtp-rt"},
                   "settings": {"context": 8192, "vision": "off", "drafter": {"type": "mtp", "max_tokens": 3}, "kv": "int8"},
                   "args": ["--expert-cache", "auto", "--prefill", 4096, "--spec-min-p", 0.5], "port": 5999},
        "vllm": {"name": "c", "engine": "vllm", "build": f"{d}/venv", "model": {"file": f"{d}/hf"},
                 "settings": {"context": 8192, "vision": "off", "drafter": {"type": "ngram", "max_tokens": 4}, "kv": "fp8"},
                 "args": ["--reasoning-parser", "qwen3", "--tool-call-parser", "hermes"], "port": 5999},
        "command": {"name": "c", "engine": "command", "command": ["python", f"{d}/server.py"],
                    "hash_files": [f"{d}/server.py"], "env": {"X": "1"}, "port": 5999},
        "external": {"name": "c", "engine": "external", "url": "http://127.0.0.1:1/v1", "served_model": "m"},
    }


NAMES = sorted(engines.ENGINES)
MANAGED = [n for n in NAMES if engines.get(n).managed]
HASHES = sqlite3.connect(":memory:")   # the file hash cache, always empty (store=False)
HASHES.row_factory = sqlite3.Row
HASHES.execute("CREATE TABLE file_hash (path, size, mtime, sha256, source)")
resolve = lambda cfg: configs.resolve(HASHES, cfg, store=False)
setup = lambda cfg: db.setup_hash(resolve(cfg))


@pytest.mark.parametrize("name", NAMES)
def test_every_engine_resolves_a_valid_config_to_a_setup_that_names_it(files, name):
    cfg = setups(files)[name]
    assert specs.check_config({k: v for k, v in cfg.items() if k != "name"}) == []
    spec = resolve(cfg)
    assert spec["engine"] == name and engines.of(spec) is engines.get(name)
    assert engines.get(name).label
    assert "launch" in spec and all("path" not in f for f in spec.get("files", []))


@pytest.mark.parametrize("name", NAMES)
def test_an_engine_that_scores_a_text_says_how(name):
    e = engines.get(name)
    says = type(e).tokenize is not engines.Engine.tokenize and type(e).logprobs is not engines.Engine.logprobs
    assert says == e.scores and e.score_positions in ("few", "many")


@pytest.mark.parametrize("name", NAMES)
def test_an_engine_refuses_a_key_it_does_not_know(files, name):
    cfg = {k: v for k, v in setups(files)[name].items() if k != "name"}
    assert specs.check_config({**cfg, "no_such_key": 1})
    for key in engines.get(name).required:
        assert specs.check_config({k: v for k, v in cfg.items() if k != key})


@pytest.mark.parametrize("name", MANAGED)
def test_where_a_server_listens_changes_the_launch_and_not_the_setup(files, name):
    cfg = setups(files)[name]
    moved = {**cfg, "port": 6001, "load_timeout": 5}
    assert resolve(moved)["launch"]["argv"] != resolve(cfg)["launch"]["argv"]
    assert "6001" in resolve(moved)["launch"]["argv"]
    assert setup(moved) == setup(cfg)


@pytest.mark.parametrize("name", MANAGED)
def test_a_variable_is_part_of_the_setup_and_reaches_the_server(files, name):
    cfg = setups(files)[name]
    other = {**cfg, "env": {"A_SETTING": 7}}
    assert resolve(other)["launch"]["env"]["A_SETTING"] == "7"
    assert resolve(cfg)["launch"]["env"].get("A_SETTING") is None
    assert setup(other) != setup(cfg)


@pytest.mark.parametrize("name", NAMES)
def test_sampling_and_request_extras_are_part_of_the_setup(files, name):
    cfg = setups(files)[name]
    assert len({setup(cfg), setup({**cfg, "sampling": {"temperature": 1}}), setup({**cfg, "request_extra": {"a": 1}})}) == 3


# ---------- llama-server ----------

def change(cfg, path, value):
    cfg = copy.deepcopy(cfg)
    at = cfg
    for k in path[:-1]:
        at = at[k]
    at[path[-1]] = value
    return cfg


def test_llama_server_gets_this_command(files):
    d = files
    assert resolve(setups(d)["llama-server"])["launch"]["argv"] == [
        f"{d}/llama-server", "-m", f"{d}/model.gguf", "-c", "8192", "--mmproj", f"{d}/vision.gguf", "--no-mmproj-offload",
        "--spec-type", "draft-mtp", "--spec-draft-model", f"{d}/drafter.gguf", "--spec-draft-n-max", "2",
        "-ctk", "q8_0", "-ctv", "q8_0", "-ngl", "99", "--jinja", "--host", "127.0.0.1", "--port", "5999"]


def test_a_setting_that_is_left_out_is_not_passed(files):
    cfg = {"name": "c", "engine": "llama-server", "build": f"{files}/llama-server", "model": {"file": f"{files}/model.gguf"}}
    assert resolve(cfg)["launch"]["argv"][1:-4] == ["-m", f"{files}/model.gguf"]
    assert "settings" not in resolve(cfg)


@pytest.mark.parametrize("path, value", [
    (("args",), ["--jinja", "-ngl", "99"]), (("args",), ["--n-gpu-layers", 99, "--jinja"]), (("port",), 1234),
], ids=["order", "spelling", "port"])
def test_the_same_setup_written_differently_is_one_version(files, path, value):
    cfg = setups(files)["llama-server"]
    assert setup(change(cfg, path, value)) == setup(cfg)


def test_moving_a_model_file_keeps_the_version_and_replacing_it_does_not(files):
    cfg = setups(files)["llama-server"]
    (files / "moved.gguf").write_bytes(b"model")
    assert setup(change(cfg, ("model", "file"), f"{files}/moved.gguf")) == setup(cfg)
    assert setup(change(cfg, ("model", "file"), f"{files}/other.gguf")) != setup(cfg)


@pytest.mark.parametrize("path, value", [
    (("settings", "context"), 4096), (("settings", "vision"), "gpu"), (("settings", "kv"), "f16"),
    (("settings", "drafter"), {"type": "mtp", "max_tokens": 3}), (("settings", "drafter"), None),
    (("args",), ["-ngl", "98", "--jinja"]), (("args",), ["-ngl", "99"]), (("env",), {}),
])
def test_any_change_of_the_setup_is_a_new_version(files, path, value):
    cfg = setups(files)["llama-server"]
    assert setup(change(cfg, path, value)) != setup(cfg)


def test_another_build_is_a_new_version(files):
    cfg = setups(files)["llama-server"]
    before = setup(cfg)
    (files / "llama-server").write_text("#!/bin/sh\necho 'version: 2 (def)'\n")
    assert setup(cfg) != before


def test_a_model_file_in_args_is_hashed_and_its_path_is_not_part_of_the_setup(files):
    cfg = change(setups(files)["llama-server"], ("args",), ["--ple", f"{files}/other.gguf"])
    (files / "elsewhere.gguf").write_bytes(b"other")
    assert "--ple" in {f["role"] for f in resolve(cfg)["files"]}
    assert setup(change(cfg, ("args",), ["--ple", f"{files}/elsewhere.gguf"])) == setup(cfg)
    assert setup(change(cfg, ("args",), ["--ple", f"{files}/drafter.gguf"])) != setup(cfg)


def test_vision_off_leaves_the_projector_out(files):
    cfg = change(setups(files)["llama-server"], ("settings", "vision"), "off")
    spec = resolve(cfg)
    assert "--mmproj" not in spec["launch"]["argv"] and "vision" not in {f["role"] for f in spec["files"]}
    assert engines.of(cfg).takes_images(cfg) is False


# ---------- QEngine ----------

def test_qengine_gets_this_command_and_these_variables(files):
    d, spec = files, resolve(setups(files)["qengine"])
    assert spec["launch"]["argv"] == [
        f"{d}/QEngine/.venv/bin/python", f"{d}/QEngine/server/app.py", "--model", f"{d}/ckpt", "--vision", "1",
        "--metrics-port", "0", "--log-file", "0", "--devices", "0", "--max-ctx", "8192", "--empty-retry", "0", "--loop-guard-tokens", "600",
        "--loop-guard-turns", "0", "--presence-penalty", "0", "--host", "127.0.0.1", "--port", "5999"]
    assert spec["launch"]["env"] == {"FLASH_MAX_SEQS": "1", "QE_FETCH_ASSETS": "0", "FLASH_DFLASH": "1",
                                     "FLASH_KV_BITS": "4", "FLASH_DFLASH_MODEL": f"{d}/dflash2.safetensors"}
    roles = {f["role"] for f in spec["files"]}
    assert roles == {"model/model.safetensors", "model/config.json", "drafter", "library/libqflash.so"}


def test_qengine_with_its_own_drafter_head(files):
    cfg = {**setups(files)["qengine"], "settings": {"drafter": {"type": "mtp", "max_tokens": 3}},
           "model": {"file": f"{files}/ckpt"}}
    spec = resolve(cfg)
    assert spec["launch"]["argv"][spec["launch"]["argv"].index("--mtp-k") + 1] == "3"
    assert spec["launch"]["env"]["FLASH_DFLASH"] == "0" and "FLASH_DFLASH_MODEL" not in spec["launch"]["env"]
    assert "--vision" in spec["launch"]["argv"] and not engines.get("qengine").takes_images(cfg)


@pytest.mark.parametrize("edit, says", [
    (lambda c: {**c, "args": ["--empty-retry", 0, "--loop-guard-tokens", 600]}, "--loop-guard-turns"),
    (lambda c: {**c, "args": ["--empty-retry", 0, "--loop-guard-tokens", 600, "--loop-guard-turns", 0]}, "--presence-penalty"),
    (lambda c: {**c, "args": [*c["args"], "--max-ctx", 4096]}, "settings.context"),
    (lambda c: {**c, "args": [*c["args"], "--devices", "0,1"]}, "one card"),
    (lambda c: {**c, "env": {"FLASH_KV_BITS": 4}}, "settings.kv"),
    (lambda c: {**c, "model": {"file": c["model"]["file"]}}, "model.drafter"),
    (lambda c: {**c, "settings": {**c["settings"], "drafter": {"type": "dflash2", "max_tokens": 3}}}, "0-7"),
    (lambda c: {**c, "settings": {**c["settings"], "vision": "cpu"}}, "vision"),
], ids=["a guard left to its default", "the presence penalty left to the model card", "context as a flag", "more cards", "kv as a variable", "dflash2 without its file",
        "dflash2 with a length", "vision on the cpu"])
def test_qengine_refuses_a_setup_it_would_decide_by_itself(files, edit, says):
    cfg = {k: v for k, v in edit(setups(files)["qengine"]).items() if k != "name"}
    assert any(says in e for e in specs.check_config(cfg)), specs.check_config(cfg)


@pytest.mark.parametrize("path, value", [
    (("model", "drafter"), None), (("settings", "kv"), "fp8"), (("args",), ["--empty-retry", 1, "--loop-guard-tokens", 600, "--loop-guard-turns", 0]),
], ids=["no drafter", "kv", "a guard"])
def test_any_change_of_a_qengine_setup_is_a_new_version(files, path, value):
    cfg = setups(files)["qengine"]
    other = change(cfg, path, value)
    if path == ("model", "drafter"):
        other["settings"]["drafter"] = {"type": "mtp"}
    assert setup(other) != setup(cfg)


def test_a_rebuilt_qengine_library_or_a_new_checkpoint_file_is_a_new_version(files):
    cfg = setups(files)["qengine"]
    before = setup(cfg)
    (files / "QEngine/build/libqflash.so").write_text("rebuilt")
    assert setup(cfg) != before
    (files / "QEngine/build/libqflash.so").write_text("QEngine/build/libqflash.so")
    (files / "ckpt/notes.md").write_text("a note it never reads")
    assert setup(cfg) == before


def test_the_draft_vocabulary_and_expert_prior_of_a_qengine_checkpoint_are_part_of_its_setup(files):
    """The engine reads token_rank.bin (the drafts' vocabulary) and expert_prior.bin (the expert cache's seed)."""
    cfg = setups(files)["qengine"]
    for name in ("token_rank.bin", "expert_prior.bin"):
        (files / "ckpt" / name).write_bytes(b"one")
        before = setup(cfg)
        (files / "ckpt" / name).write_bytes(b"two")
        assert setup(cfg) != before, name


def test_a_degraded_qengine_has_failed_its_start():
    q = engines.get("qengine")
    assert q.healthy({"status": "ok", "vision": "ok"})
    with pytest.raises(engines.EngineFailed, match="encoder"):
        q.healthy({"status": "degraded", "vision": "broken", "error": "encoder out of memory"})


@pytest.fixture
def qengine_stub():
    """QEngine's /props and /v1/messages/count_tokens: 10 tokens per message, 1 per character of the system text."""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    seen = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, obj):
            b = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            self.reply({"default_generation_settings": {"n_ctx": 6144}})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, body))
            self.reply({"input_tokens": 10 * len(body["messages"]) + len(body.get("system", ""))})

    httpd = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}", seen
    httpd.shutdown()
    httpd.server_close()


def test_qengine_tells_its_served_context_and_counts_tokens(qengine_stub):
    base, seen = qengine_stub
    q = engines.get("qengine")
    assert q.served_context(base) == 6144
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "t1", "function": {"name": "f", "arguments": "{\"a\": 1}"}}]},
            {"role": "tool", "tool_call_id": "t1", "content": "done"}]
    assert q.count_tokens(base, msgs) == 33
    assert seen[-1] == ("/v1/messages/count_tokens", {"system": "sys", "messages": [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "f", "input": {"a": 1}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "done"}]}]})


def test_the_64k_harness_counts_its_prompt_through_qengine(qengine_stub, monkeypatch):
    """h2h3 counts with llama.cpp's /apply-template and /tokenize, which QEngine lacks; its own estimate would be
    something else (len of the JSON / 2.5)."""
    from pathlib import Path

    from evalkit import harness
    base, seen = qengine_stub
    mod = harness._module(Path(__file__).resolve().parent.parent, "h2h3")
    monkeypatch.setattr(mod, "TOKEN_PREFIX", "")
    monkeypatch.setattr(mod, "post", harness._counted(mod.post, engines.get("qengine"), base))
    msgs = [{"role": "user", "content": "x" * 1000}]
    assert mod.count_tokens("m", msgs) == 10
    assert [p for p, _ in seen] == ["/v1/messages/count_tokens"]


def test_qengine_declares_the_variables_it_reads():
    assert engines.get("qengine").env_prefixes == ("QE_", "FLASH_")


# ---------- Strata ----------

def run_config(spec):
    """The run config a Strata server is started with: the one launch file its command line names."""
    (name, text), = spec["launch"]["write"].items()
    argv = spec["launch"]["argv"]
    assert argv[argv.index("--config") + 1] == name
    return json.loads(text)


def test_strata_gets_this_command_and_run_config(files):
    d, spec = files, resolve(setups(files)["strata"])
    argv = spec["launch"]["argv"]
    name = argv[argv.index("--config") + 1]
    assert name.startswith("strata-") and name.endswith(".json")
    assert argv == [sys.executable, f"{d}/Strata/terminal/serve/server.py", "--engine", "strata", "--config", name,
                    "--offline", "--parallel", "1",
                    "--host", "127.0.0.1", "--port", "5999"]
    assert run_config(spec) == {
        "exe": f"{d}/Strata/build-q4lite/strata", "cwd": f"{d}/Strata", "tokenizer": f"{d}/sp/pack/tokenizer",
        "model_name": "c", "log": "engine.log", "parallel": 1, "sampling": {}, "draft_costs": False,
        "args": ["--pack", f"{d}/sp/pack", "--native", f"{d}/sp/trunk40.gguf", "--native-dense-gguf", f"{d}/sp/trunk40.gguf",
                 "--ple-gguf", f"{d}/ple.gguf", "--expert-profile", f"{d}/ranks.bin", "--max-context", "8192",
                 "--kv", "int8", "--mtp", f"{d}/mtp-rt", "--spec", "3",
                 "--expert-cache", "auto", "--prefill", "4096", "--spec-min-p", "0.5"]}
    assert spec["launch"]["env"] == {"STRATA_NO_ACQUIRE": "1", "STRATA_UPDATE_CHECK": "0",
                                     "STRATA_NO_AUTO_CONVERSATION_CACHE": "1"}
    assert {f["role"] for f in spec["files"]} == {
        "model/dense.bin", "model/index.txt", "model/tokenizer/tokenizer.json", "native", "dense", "ple", "profile",
        "drafter/experts.bin", "drafter/draft_vocab.bin", "library/strata"}
    assert spec["settings"] == {"context": 8192, "drafter": {"type": "mtp", "max_tokens": 3}, "kv": "int8"}
    assert not engines.get("strata").takes_images(setups(files)["strata"])


def test_strata_drafts_by_lookup_without_a_drafter_file(files):
    cfg = {**setups(files)["strata"], "settings": {"drafter": {"type": "lookup", "max_tokens": 2}},
           "model": {k: v for k, v in setups(files)["strata"]["model"].items() if k != "drafter"}}
    args = run_config(resolve(cfg))["args"]
    assert "--mtp" not in args and "--draft" not in args and args[args.index("--spec") + 1] == "2"
    assert "drafter/experts.bin" not in {f["role"] for f in resolve(cfg)["files"]}


def test_a_change_of_the_run_config_changes_the_command_line(files):
    """A kept server is taken over only when its command line and variables are the same: the run config's name
    carries its content."""
    cfg = setups(files)["strata"]
    argv = lambda c: resolve(c)["launch"]["argv"]
    assert argv(change(cfg, ("settings", "kv"), "q4_0")) != argv(cfg)
    assert argv(change(cfg, ("args",), ["--expert-cache", "auto", "--prefill", 2048, "--spec-min-p", 0.5])) != argv(cfg)


def test_what_only_the_run_config_says_about_this_machine_is_no_part_of_the_setup(files):
    cfg = setups(files)["strata"]
    waits = {**cfg, "load_timeout": 600}
    assert run_config(resolve(waits))["engine_ready_s"] == 600 and "engine_ready_s" not in run_config(resolve(cfg))
    assert setup(waits) == setup(cfg)
    (files / "elsewhere").mkdir()
    shutil.copytree(files / "sp/pack", files / "elsewhere/pack")
    assert setup(change(cfg, ("model", "file"), f"{files}/elsewhere/pack")) == setup(cfg)


@pytest.mark.parametrize("path, value", [
    (("settings", "kv"), "q4_0"), (("settings", "context"), 4096), (("settings", "drafter"), {"type": "mtp", "max_tokens": 2}),
    (("args",), ["--expert-cache", "auto", "--prefill", 2048, "--spec-min-p", 0.5]), (("env",), {"STRATA_DETERMINISTIC": 1}),
    (("model", "profile"), "other"), (("model", "dense"), None),
], ids=["kv", "context", "draft length", "an argument", "a variable", "another profile", "no dense projections"])
def test_any_change_of_a_strata_setup_is_a_new_version(files, path, value):
    cfg = setups(files)["strata"]
    if value == "other":
        value = f"{files}/other.gguf"
    other = change(cfg, path, value)
    if value is None:
        del other["model"]["dense"]
    assert setup(other) != setup(cfg)


def test_a_rebuilt_strata_engine_or_another_pack_file_is_a_new_version(files):
    cfg = setups(files)["strata"]
    before = setup(cfg)
    (files / "Strata/build-q4lite/strata").write_text("#!/bin/sh\necho 'strata 0.1.85'\n")
    assert setup(cfg) != before
    (files / "Strata/build-q4lite/strata").write_text("#!/bin/sh\necho 'strata 0.1.84'\n")
    assert setup(cfg) == before
    (files / "sp/pack/index.txt").write_text("repacked")
    assert setup(cfg) != before


@pytest.mark.parametrize("edit, says", [
    (lambda c: {**c, "args": [*c["args"], "--pack", "x"]}, "model.file"),
    (lambda c: {**c, "args": [*c["args"], "--max-context", 4096]}, "settings.context"),
    (lambda c: {**c, "args": [*c["args"], "--spec", 4]}, "settings.drafter.max_tokens"),
    (lambda c: {**c, "env": {"STRATA_NO_ACQUIRE": 0}}, "evalkit"),
    (lambda c: {**c, "model": {k: v for k, v in c["model"].items() if k != "drafter"}}, "model.drafter"),
    (lambda c: {**c, "settings": {**c["settings"], "drafter": {"type": "lookup", "max_tokens": 2}}}, "model.drafter"),
    (lambda c: {**c, "settings": {**c["settings"], "drafter": {"type": "mtp"}}}, "max_tokens"),
    (lambda c: {**c, "settings": {**c["settings"], "vision": "gpu"}}, "vision"),
    (lambda c: {**c, "settings": {k: v for k, v in c["settings"].items() if k != "drafter"}}, "drafter"),
], ids=["the pack as a flag", "context as a flag", "draft length as a flag", "a fixed variable", "mtp without its file",
        "lookup with a file", "no draft length", "vision", "no drafting said"])
def test_strata_refuses_a_setup_it_would_decide_by_itself(files, edit, says):
    cfg = {k: v for k, v in edit(setups(files)["strata"]).items() if k != "name"}
    assert any(says in e for e in specs.check_config(cfg)), specs.check_config(cfg)


def test_strata_is_ready_only_once_the_model_is_loaded():
    s = engines.get("strata")
    assert s.healthy({"status": "ok", "loaded": True, "max_context": 8192})
    assert not s.healthy({"status": "ok", "loaded": False, "max_context": 8192})
    assert not s.healthy({"status": "ok"})


def test_strata_counts_tokens_as_qengine_does(qengine_stub):
    base, seen = qengine_stub
    assert engines.get("strata").count_tokens(base, [{"role": "user", "content": "hi"}]) == 10
    assert seen[-1] == ("/v1/messages/count_tokens", {"messages": [{"role": "user", "content": "hi"}]})


def test_strata_declares_what_it_reads_and_lacks():
    s = engines.get("strata")
    assert s.env_prefixes == ("STRATA_",) and s.studies and s.own_token_count
    assert not (s.grammar_fields("g") or s.distributions or s.cache_control or s.fit_tool)
    assert s.scores and s.score_positions == "many"


# ---------- the server evalkit starts ----------

SERVER = """
import json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        b = json.dumps({"status": os.environ.get("STATUS", "ok"), "env": dict(os.environ)}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
port = int(sys.argv[sys.argv.index("--port") + 1])
HTTPServer(("127.0.0.1", port), H).serve_forever()
"""


@pytest.fixture
def server(tmp_path):
    (tmp_path / "srv.py").write_text(textwrap.dedent(SERVER))
    return lambda port, **kw: resolve({"name": "c", "engine": "command", "port": port, "load_timeout": 20,
                                       "command": [sys.executable, str(tmp_path / "srv.py")], **kw})


def environment_of(srv):
    import json
    import urllib.request
    with urllib.request.urlopen(srv.base + "/health", timeout=5) as f:
        return json.loads(f.read())["env"]


def test_a_shell_variable_the_engine_reads_never_reaches_the_server(queue_root, server, monkeypatch):
    """LLAMA_ARG_* left in the shell would change the setup without a trace; other variables pass through."""
    monkeypatch.setattr(engines.get("command"), "env_prefixes", ("LLAMA_ARG_",), raising=False)
    monkeypatch.setenv("LLAMA_ARG_CTX_SIZE", "512")
    monkeypatch.setenv("LLAMA_ARG_JINJA", "1")
    monkeypatch.setenv("A_PLAIN_VARIABLE", "kept")
    with runner.Server(server(free_port(), env={"LLAMA_ARG_JINJA": 0, "B": "x"}), queue_root.ROOT / "data" / "logs") as srv:
        env = environment_of(srv)
    assert "LLAMA_ARG_CTX_SIZE" not in env
    assert (env["LLAMA_ARG_JINJA"], env["B"], env["A_PLAIN_VARIABLE"]) == ("0", "x", "kept")


def test_llama_server_declares_the_variables_it_reads():
    assert engines.get("llama-server").env_prefixes == ("LLAMA_ARG_",)


def test_a_kept_server_is_only_taken_over_with_the_same_variables(queue_root, server):
    logs, port = queue_root.ROOT / "data" / "logs", free_port()
    with runner.Server(server(port, env={"A": "1"}), logs, keep=True) as first:
        pass
    with runner.Server(server(port, env={"A": "1"}), logs, keep=True) as same:
        assert same.adopted and same.pid == first.pid
    with runner.Server(server(port, env={"A": "2"}), logs) as other:   # the same command line
        assert not other.adopted and other.pid != first.pid
        assert environment_of(other)["A"] == "2"


def test_a_server_that_says_it_cannot_serve_fails_the_start_at_once(queue_root, server, monkeypatch):
    def healthy(reply):
        raise engines.EngineFailed(f"status {reply['status']}")
    monkeypatch.setattr(engines.get("command"), "healthy", healthy, raising=False)
    with pytest.raises(runner.ServerStartError, match="status degraded"):
        with runner.Server(server(free_port(), env={"STATUS": "degraded"}), queue_root.ROOT / "data" / "logs"):
            pass
    con = queue_db(queue_root)
    assert con.execute("SELECT COUNT(*) FROM model_server").fetchone()[0] == 0   # and it is stopped
    con.close()


def test_a_server_with_less_context_than_the_config_asks_fails_the_start(queue_root, server, monkeypatch):
    monkeypatch.setattr(engines.get("command"), "served_context", lambda base: 4096, raising=False)
    spec = server(free_port())
    logs = queue_root.ROOT / "data" / "logs"
    with pytest.raises(runner.ServerStartError, match="4096 tokens of context.*8192"):
        with runner.Server({**spec, "settings": {"context": 8192}}, logs):
            pass
    with runner.Server({**spec, "settings": {"context": 4096}}, logs):
        pass


def test_vram_counts_as_foreign_by_who_started_the_process_not_by_its_name(tmp_path, monkeypatch):
    """Two processes, both or neither called llama-server: only the one evalkit started is a model server."""
    ours, theirs = (subprocess.Popen(["sleep", "30"], start_new_session=True) for _ in range(2))
    try:
        monkeypatch.setattr(runner, "server_groups", lambda datadir: {ours.pid})
        for name in ("llama-server", "python3"):
            monkeypatch.setattr(runner, "gpu_processes", lambda: (1000, [(ours.pid, "C", name, 700), (theirs.pid, "C", name, 250)]))
            assert runner.foreign_vram(tmp_path) == (300, [(name, 250)])
    finally:
        for p in (ours, theirs):
            p.kill()
            p.wait()


def test_the_groups_of_evalkits_servers_come_from_the_database(queue_root, server):
    data = queue_root.ROOT / "data"
    with runner.Server(server(free_port()), data / "logs") as srv:
        assert runner.server_groups(data) == {srv.pid} == {os.getpgid(srv.pid)}
    assert runner.server_groups(data) == set()


ENGINE_CHILD = "import os, sys, time; os.setpgid(0, 0); print(os.getpid(), flush=True); time.sleep(30)"


def test_a_child_in_a_process_group_of_its_own_still_belongs_to_its_server(tmp_path, monkeypatch):
    """Strata's server starts its engine (`strata-host`) in a process group of its own, in the server's session: its
    VRAM is the server's, not foreign."""
    server = subprocess.Popen([sys.executable, "-c", f"import subprocess, sys; subprocess.run([sys.executable, '-c', {ENGINE_CHILD!r}])"],
                              start_new_session=True, stdout=subprocess.PIPE, text=True)
    stranger = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        engine = int(server.stdout.readline())
        assert os.getpgid(engine) == engine != server.pid and os.getsid(engine) == server.pid
        monkeypatch.setattr(runner, "server_groups", lambda datadir: {server.pid})
        monkeypatch.setattr(runner, "gpu_processes", lambda: (1000, [(engine, "C", "strata-host", 700),
                                                                     (stranger.pid, "C", "python3", 250)]))
        assert runner.foreign_vram(tmp_path) == (300, [("python3", 250)])
    finally:
        os.killpg(server.pid, 9)
        with contextlib.suppress(OSError):
            os.killpg(engine, 9)
        stranger.kill()
        for p in (server, stranger):
            p.wait()


def gone(pid, wait=5.0):
    """Has the process ended (a zombie waiting for init counts as ended)?"""
    t0 = time.time()
    while time.time() - t0 < wait:
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            return True
        if stat[stat.rindex(")") + 2] == "Z":
            return True
        time.sleep(0.01)
    return False


def strata_health(srv):
    import urllib.request
    with urllib.request.urlopen(srv.base + "/health", timeout=5) as f:
        return json.loads(f.read())


def test_a_strata_server_starts_from_its_run_config_and_stops_with_its_engine(queue_root, files):
    spec = resolve({**setups(files)["strata"], "port": free_port(), "load_timeout": 20})
    data = queue_root.ROOT / "data"
    with runner.Server(spec, data / "logs") as srv:
        health = strata_health(srv)
        engine = health["engine_pid"]
        assert health["config"] == run_config(spec)   # written before the start: the server read it as it started
        assert (srv.log.with_suffix("") / spec["launch"]["argv"][5]).exists()
        assert runner._served(engine, runner.server_groups(data))
    assert gone(engine)


def test_a_server_that_ignores_sigterm_is_killed_with_its_engine(queue_root, files):
    spec = resolve({**setups(files)["strata"], "port": free_port(), "load_timeout": 20, "env": {"STUB_IGNORE_TERM": 1}})
    with runner.Server(spec, queue_root.ROOT / "data" / "logs") as srv:
        engine = strata_health(srv)["engine_pid"]
        runner._stop_pid(srv.pid, wait=0.1)
        assert gone(srv.pid) and gone(engine)


def test_a_server_with_less_context_than_strata_serves_fails_the_start(queue_root, files):
    spec = resolve({**setups(files)["strata"], "port": free_port(), "load_timeout": 20})
    with pytest.raises(runner.ServerStartError, match="4096 tokens of context.*8192"):
        with runner.Server({**spec, "launch": {**spec["launch"], "write": {
                name: text.replace('"--max-context", "8192"', '"--max-context", "4096"')
                for name, text in spec["launch"]["write"].items()}}}, queue_root.ROOT / "data" / "logs"):
            pass


def test_a_studys_memory_snapshot_counts_an_engine_in_a_group_of_its_own():
    """Strata's engine holds the model in RAM, not its server: a study's RAM numbers count every process of the
    server's session."""
    from evalkit import explore
    engine_code = "import os, time; os.setpgid(0, 0); x = bytearray(300 << 20); print(os.getpid(), flush=True); time.sleep(30)"
    server = subprocess.Popen([sys.executable, "-c", f"import subprocess, sys; subprocess.run([sys.executable, '-c', {engine_code!r}])"],
                              start_new_session=True, stdout=subprocess.PIPE, text=True)
    try:
        engine = int(server.stdout.readline())
        assert sorted(runner.server_processes(server.pid)) == sorted([server.pid, engine])
        assert explore.server_mem(server.pid)["rss_mib"] >= 300 > explore.proc_mem(server.pid)["rss_mib"]
    finally:
        os.killpg(server.pid, 9)
        with contextlib.suppress(OSError):
            os.killpg(engine, 9)
        server.wait()


# ---------- scoring a text (evalkit/scoring.py) ----------

TESTS = Path(__file__).resolve().parent
STRATA_TOKENIZER = f"""
import sys
sys.path.insert(0, {str(TESTS)!r})
import fake_model
class Tokenizer:
    def __init__(self, tokens, merges, types, pre, special_ids, normalizer=None):
        pass
    def encode(self, text, parse_special=False):
        return fake_model.tokenize(text)
"""
HF_TOKENIZERS = """
import fake_model
class Encoding:
    def __init__(self, ids):
        self.ids = ids
class Tokenizer:
    @staticmethod
    def from_file(path):
        return Tokenizer()
    def encode(self, text, add_special_tokens=True):
        return Encoding(fake_model.tokenize(text))
"""


@pytest.fixture
def scoring_setup(files, queue_root, tmp_path, monkeypatch):
    """Configs of every scoring engine whose programs are the fakes of fake_model, a small text, and the log
    directory of a database with table model_server. Temporary files go to tmp_path/tmp, which starts empty."""
    from evalkit import scoring
    d = files
    for path, fake in (("Strata/build-q4lite/strata", "fake_strata_engine.py"), ("QEngine/build/flash_run_q35", "fake_flash_run.py")):
        (d / path).parent.mkdir(parents=True, exist_ok=True)
        (d / path).write_text(f"#!/bin/sh\nexec {sys.executable} {TESTS / fake} \"$@\"\n")
        (d / path).chmod(0o755)
    (d / "Strata/terminal/tools").mkdir(parents=True)
    (d / "Strata/terminal/tools/strata_tokenizer.py").write_text(STRATA_TOKENIZER)
    for f, text in (("vocab.json", "{}"), ("merges.txt", ""), ("token_type.json", "[]")):
        (d / "sp/pack/tokenizer" / f).write_text(text)
    (d / "ckpt/config.json").write_text(json.dumps({"text_config": {"vocab_size": 50}}))
    (tmp_path / "pylib").mkdir()
    (tmp_path / "pylib/tokenizers.py").write_text(HF_TOKENIZERS)
    monkeypatch.setenv("PYTHONPATH", f"{tmp_path / 'pylib'}:{TESTS}")
    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    text = tmp_path / "text" / "explore" / "text" / "t"
    text.mkdir(parents=True)
    (text / "a.txt").write_text("The quick brown fox jumps over the lazy dog, twice.")
    (text / "b.txt").write_text("Pack my box with five dozen liquor jugs, then rest.")
    (text / "text.yaml").write_text("segments:\n  - {name: a, file: a.txt, first: 8, few: 4, many: 12}\n"
                                    "  - {name: b, file: b.txt, first: 30, few: 3, many: 15}\n")
    cfgs = setups(d)
    cfgs["qengine"]["python"] = sys.executable
    return {"cfg": cfgs, "text": scoring.load("t", tmp_path / "text"), "logs": queue_root.ROOT / "data" / "logs",
            "tmp": tmp_path / "tmp", "db": lambda: queue_db(queue_root)}


def expected(text, which):
    """What fake_model gives each scored position: [(segment, k, log p of the real next token)]."""
    import fake_model
    from evalkit import scoring
    out = []
    for s in text.segments:
        ids = fake_model.tokenize(s.text)
        for k in range(s.first, s.first + scoring.scored(s, ids[:s.first + s.many], which)):
            out.append((s.name, k, fake_model.logsoftmax(ids[:k])[ids[k]]))
    return out


def flat(score):
    return [(s.name, s.first + i, lp) for s in score.segments for i, lp in enumerate(s.lp)]


def records(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_strata_scores_each_window_after_its_prefix_sent_one_token_short(scoring_setup, tmp_path, monkeypatch):
    """Strata logs only what its verify windows read, at most --short-read new tokens: each window is read after its
    prefix without the prefix's last token, which the prompt cache then holds."""
    from evalkit import scoring
    from evalkit.engines import strata
    monkeypatch.setattr(strata, "WINDOW", 5)
    monkeypatch.setenv("STUB_RECORD", str(tmp_path / "strata.jsonl"))
    got = scoring.score(scoring_setup["cfg"]["strata"], scoring_setup["logs"], text=scoring_setup["text"])
    assert flat(got) == [(s, k, pytest.approx(lp, abs=1e-4)) for s, k, lp in expected(scoring_setup["text"], "many")]
    start, *gens = records(tmp_path / "strata.jsonl")
    # segment a: positions 8-19 in windows 8-12, 13-17, 18-19; segment b: 30-44 in 30-34, 35-39, 40-44. A prefix
    # shorter than the cached prompt is read again whole; then the window's request reads from the prefix's end.
    # Without its conversation cache: that would restore the longer prompt parked before, and skip a position.
    assert [(g["gen"], g["cached"]) for g in gens] == [
        (7, 0), (13, 7), (12, 0), (18, 12), (17, 0), (20, 17),
        (29, 0), (35, 29), (34, 0), (40, 34), (39, 0), (45, 39)]
    argv = start["argv"]
    assert argv[0] == "--serve" and argv[-4:] == ["--conversation-cache-mib", "0", "--short-read", "500"]
    assert argv[1:-4] == run_config(resolve(scoring_setup["cfg"]["strata"]))["args"]   # the config's own flags
    assert start["env"]["STRATA_LOGPOS_TOPK"] == str(scoring.TOP) and start["env"]["STRATA_NO_ACQUIRE"] == "1"
    assert not Path(start["env"]["STRATA_LOGPOS"]).exists() and list(scoring_setup["tmp"].iterdir()) == []
    con = scoring_setup["db"]()
    assert con.execute("SELECT COUNT(*) FROM model_server").fetchone()[0] == 0
    con.close()


def test_a_position_strata_leaves_out_is_an_error(scoring_setup, monkeypatch):
    from evalkit import scoring
    monkeypatch.setenv("STUB_DROP", "10")   # the row of position 10 scores the token at 11
    with pytest.raises(scoring.ScoreError, match="position 11"):
        scoring.score(scoring_setup["cfg"]["strata"], scoring_setup["logs"], text=scoring_setup["text"])
    assert list(scoring_setup["tmp"].iterdir()) == []


def test_qengine_scores_through_a_pipe_and_leaves_no_file(scoring_setup, tmp_path, monkeypatch):
    from evalkit import scoring
    monkeypatch.setenv("STUB_RECORD", str(tmp_path / "qe.json"))
    got = scoring.score(scoring_setup["cfg"]["qengine"], scoring_setup["logs"], text=scoring_setup["text"])
    assert flat(got) == [(s, k, pytest.approx(lp, abs=1e-4)) for s, k, lp in expected(scoring_setup["text"], "many")]
    run = json.loads((tmp_path / "qe.json").read_text())
    assert run["argv"][run["argv"].index("--ctx") + 1] == "8192"
    assert (run["env"]["FLASH_KV_BITS"], run["env"]["FLASH_DFLASH"], run["env"]["FLASH_MAX_SEQS"]) == ("4", "1", "1")
    assert run["env"]["FLASH_DFLASH_MODEL"] == scoring_setup["cfg"]["qengine"]["model"]["drafter"]
    assert list(scoring_setup["tmp"].iterdir()) == []   # the pipe and the files beside it


@pytest.mark.parametrize("stub", [{"STUB_FAIL_AFTER": "3"}, {"STUB_SHORT": "1"}], ids=["it fails", "a row too few"])
def test_qengine_leaves_no_file_after_a_failure_and_a_missing_position_is_an_error(scoring_setup, monkeypatch, stub):
    from evalkit import scoring
    for k, v in stub.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(scoring.ScoreError):
        scoring.score(scoring_setup["cfg"]["qengine"], scoring_setup["logs"], text=scoring_setup["text"])
    assert list(scoring_setup["tmp"].iterdir()) == []
    con = scoring_setup["db"]()
    assert con.execute("SELECT COUNT(*) FROM model_server").fetchone()[0] == 0
    con.close()


def test_qengine_rows_are_read_alike_with_and_without_numpy(tmp_path):
    """qengine_rows.py runs with QEngine's Python, which has numpy; without it, plain Python reads the same."""
    import struct
    import fake_model
    from evalkit.engines import qengine
    contexts = [[1, 2, 3], [4], [7, 7, 7, 7]]
    (tmp_path / "rows.f32").write_bytes(b"".join(struct.pack("<50f", *fake_model.logsoftmax(c)) for c in contexts))
    (tmp_path / "targets").write_text("5,9,0")
    r = subprocess.run([sys.executable, "-I", str(qengine.ROWS), str(tmp_path / "rows.f32"), "50", "3",
                        str(tmp_path / "targets"), str(tmp_path / "out")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    lines = (tmp_path / "out").read_text().splitlines()
    for line, c, t in zip(lines, contexts, (5, 9, 0)):
        lps = fake_model.logsoftmax(c)
        lp, *top = line.split()
        assert float(lp) == pytest.approx(lps[t], abs=1e-5)
        assert [int(x.split(":")[0]) for x in top] == fake_model.ranked(lps)[:3]
    (tmp_path / "targets").write_text("5,9,0,1")
    r = subprocess.run([sys.executable, "-I", str(qengine.ROWS), str(tmp_path / "rows.f32"), "50", "3",
                        str(tmp_path / "targets"), str(tmp_path / "out")], capture_output=True, text=True)
    assert r.returncode == 3


def test_llama_server_scores_the_few_positions_on_its_running_server(scoring_setup):
    """One request per position; a real next token outside the listed ones gets the last listed log p."""
    import fake_model
    import fake_server
    from conftest import serve
    from evalkit import scoring
    httpd = serve(fake_server.make_server(0))
    try:
        got = scoring.score(scoring_setup["cfg"]["llama-server"], scoring_setup["logs"],
                            base=f"http://127.0.0.1:{httpd.server_port}", text=scoring_setup["text"])
    finally:
        httpd.shutdown()
        httpd.server_close()
    want, outside = [], 0
    for s, k, lp in expected(scoring_setup["text"], "few"):
        ids = fake_model.tokenize(next(x.text for x in scoring_setup["text"].segments if x.name == s))
        lps = fake_model.logsoftmax(ids[:k])
        listed = fake_model.ranked(lps)[:fake_server.LISTED]
        outside += ids[k] not in listed
        want.append((s, k, pytest.approx(lp if ids[k] in listed else lps[listed[-1]], abs=1e-4)))
    assert flat(got) == want and got.positions == 4 + 3 and outside
    assert all(len(t) == scoring.TOP for s in got.segments for t in s.top)


@pytest.fixture
def llama_base():
    """The URL of a stub llama.cpp server."""
    import fake_server
    from conftest import serve
    httpd = serve(fake_server.make_server(0))
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


def test_a_likeliest_token_that_ends_inside_a_character_costs_no_position(scoring_setup, llama_base, monkeypatch):
    """llama.cpp then leaves the probabilities out; asked again for a whole token, it lists the same ones."""
    import fake_model
    import fake_server
    from evalkit import explore, scoring

    def read():
        s = scoring.score(scoring_setup["cfg"]["llama-server"], scoring_setup["logs"], base=llama_base,
                          text=scoring_setup["text"])
        return s, explore.distributions(types.SimpleNamespace(base=llama_base), scoring_setup["logs"], 8, 5)
    whole = read()
    monkeypatch.setattr(fake_server, "PARTIAL", frozenset(range(fake_model.VOCAB)) - set(fake_model.tokenize("a")))
    assert read() == whole


def test_a_reply_without_probabilities_is_an_error_that_says_so(scoring_setup, llama_base, monkeypatch):
    import fake_model
    import fake_server
    from evalkit import explore, scoring
    monkeypatch.setattr(fake_server, "PARTIAL", frozenset(range(fake_model.VOCAB)))
    with pytest.raises(engines.ScoreError, match=r"position \d+: the reply has no completion_probabilities"):
        scoring.score(scoring_setup["cfg"]["llama-server"], scoring_setup["logs"], base=llama_base,
                      text=scoring_setup["text"])
    with pytest.raises(runner.RequestRefused, match="the reply has no completion_probabilities"):
        explore.distributions(types.SimpleNamespace(base=llama_base), scoring_setup["logs"], 8, 5)


def test_one_model_scores_the_same_on_every_engine_that_reads_it_whole(scoring_setup):
    """Strata and QEngine scores of the same model compare as equal: the same ids, no loss, no changed prediction."""
    from evalkit import scoring
    st, qe = (scoring.score(scoring_setup["cfg"][e], scoring_setup["logs"], text=scoring_setup["text"])
              for e in ("strata", "qengine"))
    assert st.ids_hash == qe.ids_hash and st.text_hash == qe.text_hash == scoring_setup["text"].hash
    c = scoring.compare(st, qe)
    assert c.n == st.positions and abs(c.difference) < 1e-4 and c.changed == 0 and c.kl < 1e-6


def test_a_scoring_program_has_a_row_like_a_server_while_it_runs(queue_root):
    """So whoever takes the GPU next stops it when evalkit dies; its VRAM counts as a model server's."""
    data = queue_root.ROOT / "data"
    with runner.gpu_process(engines.get("strata"), "score-c", [sys.executable, "-c", "import time; time.sleep(30)"],
                            {"STRATA_X": "1"}, data / "logs") as proc:
        con = queue_db(queue_root)
        row = dict(con.execute("SELECT * FROM model_server").fetchone())
        con.close()
        assert (row["pid"], row["holder_pid"], row["config"], row["log"]) == (proc.pid, os.getpid(), "score-c", str(proc.log))
        assert runner.server_groups(data) == {proc.pid} == {os.getpgid(proc.pid)}
    assert gone(proc.pid) and runner.server_groups(data) == set()
