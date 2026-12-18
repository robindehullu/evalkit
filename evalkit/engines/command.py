"""`engine: command`: any OpenAI-compatible server evalkit starts itself, e.g. a transformers wrapper. evalkit knows
only its command and the files it is told to hash; it must take --host and --port and answer /health with status ok."""
from pathlib import Path

from .. import specs
from .base import ENV, Engine


class Command(Engine):
    name = "command"
    label = "custom server"
    fields = {"command": specs.List(specs.Str(), min=1), "hash_files": specs.List(specs.Str()), "env": ENV,
              "port": specs.Int(min=1), "load_timeout": specs.Num(min=0, min_open=True)}
    required = ("command",)

    def files(self, cfg):
        found = {str(f) for pat in cfg.get("hash_files") or [] for f in Path("/").glob(str(pat).lstrip("/"))}
        return [(Path(f).name, f) for f in sorted(found)]

    def own(self, cfg):
        return {"command": [str(x) for x in cfg["command"]]}

    def argv(self, cfg, host, port):
        return [*map(str, cfg["command"]), "--host", host, "--port", str(port)]
