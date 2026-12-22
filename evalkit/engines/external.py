"""`engine: external`: a server that already runs (llama-swap, vLLM, a remote one). evalkit sends requests and knows
nothing else: which flags, files and build are behind the URL is not part of the setup, so a change there goes
unnoticed. Prefer an engine evalkit starts itself."""
from .. import specs
from .base import Engine


class External(Engine):
    name = "external"
    label = "external endpoint"
    managed = False
    cache_control = True   # the ones used here are llama.cpp behind llama-swap, which also takes a grammar
    fields = {"url": specs.Str(), "served_model": specs.Str(), "service": specs.Str()}
    required = ("url",)

    def own(self, cfg):
        return {k: cfg[k] for k in ("url", "served_model") if k in cfg}

    def grammar_fields(self, grammar):
        return {"grammar": grammar}

    def server_key(self, cfg):
        return {"engine": self.name, "url": cfg.get("url", "").rstrip("/"), "served_model": cfg.get("served_model")}
