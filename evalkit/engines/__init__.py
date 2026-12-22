"""The engines evalkit can run a model with: one adapter per engine (evalkit/engines/base.py says what an adapter
answers). Everything that differs between engines is in its adapter; the rest of evalkit asks it.

Adding an engine: a module here with an Engine subclass, its line in ENGINES, its options in
explore/options/<name>.yaml when studies can try any, and a case in tests/test_engines.py (the checks every adapter
passes)."""
from .base import Engine, EngineFailed, Position, ScoreError
from .command import Command
from .external import External
from .llama_server import LlamaServer
from .qengine import QEngine
from .strata import Strata
from .vllm import Vllm

ENGINES: dict[str, Engine] = {e.name: e for e in (LlamaServer(), QEngine(), Strata(), Vllm(), Command(), External())}


def get(name) -> Engine:
    """The adapter of an engine name; KeyError names the ones that exist."""
    if name not in ENGINES:
        raise KeyError(f"unknown engine {name!r}; known: {', '.join(ENGINES)}")
    return ENGINES[name]


def of(cfg: dict) -> Engine:
    """The adapter of a config yaml or of a resolved spec."""
    return get(cfg.get("engine"))


def find(spec: dict) -> Engine | None:
    """The adapter of a stored spec, or None for one no engine made here (the imports of November 2026)."""
    return ENGINES.get(spec.get("engine"))
