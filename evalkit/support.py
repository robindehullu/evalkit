"""What a config can take as input, and which questions it can therefore not be asked.

A question a setup cannot take is "not supported" (n/a): it is left out of that config's scores and coverage, and
still counts for every config that can take it. Two things are checked, both about the input:

- vision: the question has an image. A config has vision when its model lists `image` in models.yaml `modalities`
  and the server gets a projector (llama-server: --mmproj in args). `info: {vision: false}` in the config yaml says
  no for a server evalkit cannot look into (llama-swap entry without --mmproj).
- context: the prompt alone does not fit in the config's context (-c, else info.context, at most the model's
  context_max). A model that runs out of context while answering did take the question: that stays a real score.

Nothing here is part of a task or config version, so it never makes an answer stale.
"""
import json
from pathlib import Path

from . import configs

CHARS_PER_TOKEN = 2.35     # the contract prompts: 59,841 characters = 24.5k tokens, 106,338 = 45.2k (2026-12)
REPLY_ROOM = 1000          # tokens that must be left for an answer
LONG_PROMPT = 16000        # tokens; from here a question counts as a long-context question
LABELS = {"vision": "vision", "long_context": "long context"}


def task_needs(spec, prompt) -> dict:
    """{vision: bool, context: tokens, kinds: [vision, long_context]} of a question (spec: dict or JSON text)."""
    spec = json.loads(spec) if isinstance(spec, str) else (spec or {})
    toks = int(len(prompt or "") / CHARS_PER_TOKEN)
    vision = bool(spec.get("image"))
    return {"vision": vision, "context": toks + REPLY_ROOM,
            "kinds": [k for k, v in (("vision", vision), ("long_context", toks >= LONG_PROMPT)) if v]}


def config_support(cfg: dict, models: dict) -> dict:
    """{vision: bool, context: tokens or None when unknown} of a config yaml."""
    info, ep = cfg.get("info") or {}, cfg.get("endpoint") or {}
    m = models.get(info.get("model")) or {}
    args = [str(a) for a in ep.get("args") or []]
    vision = "image" in (m.get("modalities") or ["text"]) and info.get("vision") is not False
    if ep.get("type") == "llama-server":
        vision = vision and any(a in ("--mmproj", "-mm") for a in args)
    ctx = next((int(args[i + 1]) for i, a in enumerate(args[:-1]) if a in ("-c", "--ctx-size")), 0)
    sizes = [x for x in (ctx or info.get("context"), m.get("context_max")) if x]
    return {"vision": vision, "context": min(sizes) if sizes else None}


def why_not(needs: dict, sup: dict | None) -> str | None:
    """Why a config cannot take a question, or None when it can (also when nothing is known about the config)."""
    if not sup:
        return None
    if needs["vision"] and not sup["vision"]:
        return "no vision"
    if sup["context"] and needs["context"] > sup["context"]:
        return f"prompt does not fit in its {sup['context'] // 1024}k context"
    return None


class Support:
    """Support of every config for every current question, read from the repo's yaml files and the database."""

    def __init__(self, con, root: Path):
        models = configs.load_models(root)
        self.configs = {n: config_support(c, models) for n, c in configs.load_all(root).items()}
        self.tasks = {r[0]: task_needs(r[1], r[2]) for r in con.execute(
            "SELECT task_id, spec, prompt FROM task_version WHERE is_current=1")}

    def why_not(self, config: str, task_id: str) -> str | None:
        t = self.tasks.get(task_id)
        return why_not(t, self.configs.get(config)) if t else None

    def kinds(self, task_id: str) -> list[str]:
        return (self.tasks.get(task_id) or {}).get("kinds", [])

    def missing(self, config: str) -> dict:
        """{kind: why} for the kinds of question (vision, long_context) with one or more this config cannot take."""
        out = {}
        for tid, t in self.tasks.items():
            why = why_not(t, self.configs.get(config))
            if why:
                out.setdefault("vision" if why == "no vision" else "long_context", why)
        return out
