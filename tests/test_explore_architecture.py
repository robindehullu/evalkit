"""The model's architecture as a survey fact (PLAN-explore-shorter.md, step 5): read from the model's files through the
engine's adapter, so a later study can tell an earlier one of the same architecture from one of another."""
import json
import struct

import pytest
import yaml

from evalkit import engines, explore_plan
from evalkit.engines import gguf


def gguf_file(path, kv: dict, version=3):
    """A GGUF header with `kv`: str -> string, int -> uint32, list[str] -> array of strings, bool -> bool."""
    def s(text):
        b = text.encode()
        return struct.pack("<Q", len(b)) + b
    out = b"GGUF" + struct.pack("<IQQ", version, 0, len(kv))
    for k, v in kv.items():
        out += s(k)
        if isinstance(v, bool):
            out += struct.pack("<IB", 7, v)
        elif isinstance(v, int):
            out += struct.pack("<II", 4, v)
        elif isinstance(v, str):
            out += struct.pack("<I", 8) + s(v)
        else:
            out += struct.pack("<IIQ", 9, 8, len(v)) + b"".join(s(x) for x in v)
    path.write_bytes(out + b"\0" * 64)   # tensor infos follow; the reader never gets there
    return path


def test_a_gguf_value_is_read_past_keys_of_every_kind(tmp_path):
    f = gguf_file(tmp_path / "m.gguf", {"general.type": "model", "x.count": 7, "x.flag": True,
                                         "tokenizer.ggml.tokens": ["a", "bb", "ccc"],
                                         "general.architecture": "qwen4exp"})
    assert gguf.value(f, "general.architecture") == "qwen4exp"
    assert gguf.value(f, "x.count") == 7
    assert gguf.value(f, "absent") is None


def test_a_file_that_is_not_gguf_is_an_error(tmp_path):
    f = tmp_path / "m.gguf"
    f.write_bytes(b"PK\3\4 not a gguf")
    with pytest.raises(gguf.NotGGUF):
        gguf.value(f, "general.architecture")


def test_a_cut_off_gguf_is_an_error(tmp_path):
    f = gguf_file(tmp_path / "m.gguf", {"general.type": "model", "general.architecture": "qwen4exp"})
    f.write_bytes(f.read_bytes()[:40])
    with pytest.raises(gguf.NotGGUF):
        gguf.value(f, "general.architecture")


def test_each_engine_reads_the_architecture_from_its_own_files(tmp_path):
    gguf_file(tmp_path / "m-00001-of-00002.gguf", {"general.architecture": "qwen4exp"})
    gguf_file(tmp_path / "native.gguf", {"general.architecture": "qwen4exp"})
    (tmp_path / "pack").mkdir()
    (tmp_path / "ckpt").mkdir()
    (tmp_path / "ckpt" / "config.json").write_text(json.dumps({"model_type": "qwen4_moe",
                                                                "text_config": {"model_type": "qwen4_moe_text"}}))
    llama = {"engine": "llama-server", "model": {"file": str(tmp_path / "m-00001-of-00002.gguf")}}
    strata = {"engine": "strata", "model": {"file": str(tmp_path / "pack"), "native": str(tmp_path / "native.gguf")}}
    qengine = {"engine": "qengine", "model": {"file": str(tmp_path / "ckpt")}}
    assert engines.of(llama).architecture(llama) == "qwen4exp"
    assert engines.of(strata).architecture(strata) == "qwen4exp"
    assert engines.of(qengine).architecture(qengine) == "qwen4_moe"
    assert engines.get("external").architecture({"engine": "external", "url": "http://x/v1"}) is None


def test_a_model_path_with_a_tilde_is_read_from_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    gguf_file(tmp_path / "m.gguf", {"general.architecture": "llama"})
    cfg = {"engine": "llama-server", "model": {"file": "~/m.gguf"}}
    assert engines.of(cfg).architecture(cfg) == "llama"


def test_a_gguf_without_the_key_has_no_architecture(tmp_path):
    cfg = {"engine": "llama-server", "model": {"file": str(gguf_file(tmp_path / "m.gguf", {"general.type": "model"}))}}
    assert engines.of(cfg).architecture(cfg) is None


def survey(tmp_path, monkeypatch, cfg):
    est = {"gpu_model": 100, "gpu_ctx": 10, "gpu_compute": 5, "host_model": 0, "host_ctx": 0, "host_compute": 0}
    monkeypatch.setattr(explore_plan, "_gpu", lambda datadir: (24000, 0, 0))
    monkeypatch.setattr(explore_plan.hw, "meminfo_mib", lambda: {"MemTotal": 64000, "MemAvailable": 40000})
    monkeypatch.setattr(explore_plan, "fit_estimate", lambda *a, **k: est)
    (tmp_path / "explore" / "options").mkdir(parents=True)
    (tmp_path / "explore" / "options" / "llama-server.yaml").write_text(yaml.safe_dump({"options": {}}))
    return explore_plan.survey({"name": "s", "groups": {"a": {"base": "base"}}}, {"base": cfg}, tmp_path)["a"]


def test_the_survey_records_the_architecture(tmp_path, monkeypatch):
    cfg = {"name": "base", "engine": "llama-server", "build": "/x/llama-server",
           "model": {"file": str(gguf_file(tmp_path / "m.gguf", {"general.architecture": "qwen4exp"}))},
           "settings": {"context": 8192}}
    facts = survey(tmp_path, monkeypatch, cfg)
    assert facts["architecture"] == "qwen4exp"
    assert "architecture" in explore_plan.FACTS
    assert any("qwen4exp" in line for line in explore_plan.describe({"a": facts}, {}))


def test_facts_stored_before_the_architecture_was_a_fact_read_it_as_unknown():
    """A resumed run reuses the facts its spec stored; those from before step 5 have no `architecture`."""
    old = {k: 0 for k in explore_plan.FACTS - {"architecture", "estimate"}} | {"estimate": {}}
    v = explore_plan._vars({"name": "s"}, old)
    assert set(v) == explore_plan.VARS
    with pytest.raises(explore_plan.UnknownFact):
        bool(v["architecture"] == "qwen4exp")
