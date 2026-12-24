"""What a config can take as input, and which questions it can therefore not be asked.

A question a setup cannot take is n/a: it is left out of that config's scores and coverage, and still counts for
every config that can take it. Two things are checked, both about the input:

- vision: the question has an image. A config has vision when its model lists `image` in models.yaml `modalities`
  and the server gets a projector (Engine.takes_images). `info: {vision: false}` in the config yaml says no for a
  server evalkit cannot look into.
- context: the prompt, with the conversation before it, does not fit in the config's context (settings.context, else
  info.context, at most the model's context_max). A model that runs out of context while answering did take the question: that stays a real
  score.

config_support() reads a config yaml; sync stores the result on the config row (vision, context), and that context
is also dim_config_version.context. Readers use the last sync and say when one is due. na_sql() is the rule itself, in SQL: the views (config_task_na, and the n/a of
every answer in fact_answer) are the only place it is applied.

Nothing here is part of a task or config version, so it never makes an answer out of date.
"""
from . import engines

CHARS_PER_TOKEN = 2.35     # the contract prompts: 59,841 characters = 24.5k tokens, 106,338 = 45.2k (2026-12)
REPLY_ROOM = 1000          # tokens that must be left for an answer
LONG_PROMPT = 16000        # tokens; from here a question counts as a long-context question


def config_support(cfg: dict, models: dict) -> dict:
    """{vision: bool, context: tokens or None when unknown} of a config yaml."""
    info = cfg.get("info") or {}
    m = models.get(info.get("model")) or {}
    vision = "image" in (m.get("modalities") or ["text"]) and info.get("vision") is not False
    if engines.of(cfg).takes_images(cfg) is False:
        vision = False
    return {"vision": vision, "context": context(cfg, m)}


def text_only(cfg: dict, models: dict) -> bool:
    """Whether the config's model reads images and its setup takes none: the image questions are n/a for it."""
    m = models.get((cfg.get("info") or {}).get("model")) or {}
    return "image" in (m.get("modalities") or []) and not config_support(cfg, models)["vision"]


def context(cfg: dict, model: dict) -> int | None:
    """The context of a config yaml (or of {info, settings} of a version), in tokens; None when unknown."""
    asked = (cfg.get("settings") or {}).get("context") or (cfg.get("info") or {}).get("context")
    return min((x for x in (asked, model.get("context_max")) if x), default=None)


def needs_sql(tv="tv") -> dict:
    """SQL for what a question needs (tv = a task_version row): vision, context (tokens incl. the reply) and
    long_context (a long prompt)."""
    chars = f"(length({tv}.prompt) + length(COALESCE(json_extract({tv}.spec, '$.conversation'), '')))"
    tokens = f"CAST({chars} / {CHARS_PER_TOKEN} AS INTEGER)"
    return {"vision": f"(COALESCE(json_extract({tv}.spec, '$.image'), '') NOT IN ('', 0))",
            "context": f"({tokens} + {REPLY_ROOM})", "long_context": f"({tokens} >= {LONG_PROMPT})"}


def na_sql(cs="cs", tv="tv") -> tuple[str, str]:
    """SQL (why, kind) for why config row cs cannot take question tv, NULL when it can or nothing is known
    about the config. kind: vision or long_context (the kind of question it is missing)."""
    n = needs_sql(tv)
    no_vision = f"({n['vision']} AND NOT {cs}.vision)"
    too_long = f"({cs}.context AND {n['context']} > {cs}.context)"
    why = (f"CASE WHEN {no_vision} THEN 'no vision' WHEN {too_long} THEN 'prompt does not fit in its ' ||"
           f" ({cs}.context / 1024) || 'k context' END")
    kind = f"CASE WHEN {no_vision} THEN 'vision' WHEN {too_long} THEN 'long_context' END"
    return why, kind
