"""explore/options/vllm.yaml: every level gives a config the vLLM adapter takes, and changes the server's command."""
import pytest
import yaml
from conftest import ROOT

from evalkit import engines, explore, specs

OPTIONS = yaml.safe_load((ROOT / "explore" / "options" / "vllm.yaml").read_text())["options"]
LEVELS = [(o, l) for o, opt in OPTIONS.items() for l in opt["levels"]]

# no level equals this setup; its kv_size is stated, as a checkpoint with a drafter head of its own needs
BASE = {"name": "c", "engine": "vllm", "build": "~/venv", "model": {"file": "~/hf"},
        "settings": {"context": 4096, "drafter": {"type": "mtp", "max_tokens": 5},
                     "kv_size": {"per_token": 1000, "per_request": 5000}},
        "args": ["--reasoning-parser", "qwen3", "--tool-call-parser", "hermes"], "port": 5910}


def argv(cfg):
    return engines.of(cfg).argv(cfg, "127.0.0.1", 5910)


@pytest.mark.parametrize("option,level", LEVELS)
def test_a_level_is_a_valid_config_with_another_command(option, level):
    cfg = explore.apply_change(BASE, OPTIONS[option]["levels"][level])
    assert specs.check_config(cfg) == []
    assert argv(cfg) != argv(BASE)


def test_a_study_can_give_a_level_its_own_kv_size():
    size = {"per_token": 500, "per_request": 7000}
    cfg = explore.apply_change(BASE, {"settings": {"kv": "fp8", "kv_size": size}})
    a = argv(cfg)
    assert a[a.index("--kv-cache-memory-bytes") + 1] == str(4096 * 500 + 7000 + 64 * 500)
