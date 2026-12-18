"""The engine adapters (evalkit/engines/): what every one of them owes the rest of evalkit, what makes two setups the
same, and how evalkit starts their servers. A new engine goes into SETUPS and has to pass the same checks."""
import copy
import os
import sqlite3
import subprocess
import sys
import textwrap

import pytest

from conftest import free_port, queue_db
from evalkit import configs, db, engines, runner, specs


@pytest.fixture
def files(tmp_path):
    for name in ("model", "vision", "drafter", "other"):
        (tmp_path / f"{name}.gguf").write_bytes(name.encode())
    binary = tmp_path / "llama-server"
    binary.write_text("#!/bin/sh\necho 'version: 1 (abc)'\n")
    binary.chmod(0o755)
    (tmp_path / "server.py").write_text("pass")
    return tmp_path


def setups(d):
    """engine -> a full config of it."""
    return {
        "llama-server": {"name": "c", "engine": "llama-server", "build": f"{d}/llama-server",
                         "model": {"file": f"{d}/model.gguf", "vision": f"{d}/vision.gguf", "drafter": f"{d}/drafter.gguf"},
                         "settings": {"context": 8192, "vision": "cpu", "drafter": {"type": "mtp", "max_tokens": 2}, "kv": "q8_0"},
                         "args": ["-ngl", "99", "--jinja"], "env": {"CUDA_VISIBLE_DEVICES": 0}, "port": 5999},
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
    assert resolve(other)["launch"]["env"] == {"A_SETTING": "7"}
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
