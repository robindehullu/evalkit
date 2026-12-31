"""What a config can take as input, and which questions it can therefore not be asked.

A question a setup cannot take is n/a: it is left out of that config's scores and coverage, and still counts for
every config that can take it. Three things are checked:

- vision: the question has an image. A config has vision when its model lists `image` in models.yaml `modalities`
  and the server gets a projector (Engine.takes_images). `info: {vision: false}` in the config yaml says no for a
  server evalkit cannot look into.
- context: the prompt, with the conversation before it, does not fit in the config's context (settings.context, else
  info.context, at most the model's context_max). A model that runs out of context while answering did take the question: that stays a real
  score.
- language: the question is in a language (task.yaml `language`, English when left out) that is not in the list the model's
  maker publishes (models.yaml `languages`). A model can always try, so only the maker's list decides, never how well it
  answers: else a weak model would have its failures left out. A model without a list is asked everything, and an
  English question is asked of every model.

config_support() reads a config yaml; sync stores the result on the config row (vision, context, languages), and that context
is also dim_config_version.context. Readers use the last sync and say when one is due. na_sql() is the rule itself, in SQL: the views (config_task_na, and the n/a of
every answer in fact_answer) are the only place it is applied.

CAPABILITIES lists what a question can need of a config. Everything about them comes from it: the n/a rule, the views'
`needs`, and the switches of the leaderboards (pick). To add one (sound, making images): an entry here, what a config
has of it in config_support (a column on `config`, written by sync), and its icon in dashboard/static/model.js.

Nothing here is part of a task or config version, so it never makes an answer out of date.
"""
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from . import engines, specs

CHARS_PER_TOKEN = 2.35     # the contract prompts: 59,841 characters = 24.5k tokens, 106,338 = 45.2k (2026-12)
REPLY_ROOM = 1000          # tokens that must be left for an answer
LONG_PROMPT = 16000        # tokens; from here a question counts as a long-context question


@dataclass(frozen=True)
class Capability:
    """Something a question can need. needs, lacks, why: SQL over a config row (cs) and a task_version row (tv): the
    question needs it; the config cannot take the question for lack of it; the reason a person reads. default: whether
    the leaderboards count its questions until the person switches it."""
    label: str
    text: str
    default: bool
    needs: Callable[[str], str]
    lacks: Callable[[str, str], str]
    why: Callable[[str, str], str]


def _tokens(tv):
    chars = f"(length({tv}.prompt) + length(COALESCE(json_extract({tv}.spec, '$.conversation'), '')))"
    return f"CAST({chars} / {CHARS_PER_TOKEN} AS INTEGER)"


def _image(tv):
    return f"(COALESCE(json_extract({tv}.spec, '$.image'), '') NOT IN ('', 0))"


def _language(tv):
    return f"COALESCE(json_extract({tv}.spec, '$.language'), 'en')"


def _language_name(tv):
    return f"CASE {_language(tv)} " + " ".join(f"WHEN '{k}' THEN '{name}'" for k, name in specs.LANGUAGES.items()) + " END"


# in the order the reasons are checked: a config that lacks two gets the first as its reason
CAPABILITIES = {
    "vision": Capability(
        "Vision", "questions about an image", False, needs=_image,
        lacks=lambda cs, tv: f"({_image(tv)} AND NOT {cs}.vision)", why=lambda cs, tv: "'no vision'"),
    "long_context": Capability(
        "Long context", f"questions with a prompt of {LONG_PROMPT // 1000}k tokens or more", True,
        needs=lambda tv: f"({_tokens(tv)} >= {LONG_PROMPT})",
        # also a shorter prompt that is too large for a very small context
        lacks=lambda cs, tv: f"({cs}.context AND ({_tokens(tv)} + {REPLY_ROOM}) > {cs}.context)",
        why=lambda cs, tv: f"'prompt does not fit in its ' || ({cs}.context / 1024) || 'k context'"),
    "language": Capability(
        "Other languages", "questions in another language than English", True,
        needs=lambda tv: f"({_language(tv)} <> 'en')",
        lacks=lambda cs, tv: f"({_language(tv)} <> 'en' AND {cs}.languages IS NOT NULL AND {_language(tv)} NOT IN"
                             f" (SELECT value FROM json_each({cs}.languages)))",
        why=lambda cs, tv: f"'no ' || {_language_name(tv)}"),
}


def config_support(cfg: dict, models: dict) -> dict:
    """{vision: bool, context: tokens, languages: codes} of a config yaml; context and languages are None when unknown."""
    info = cfg.get("info") or {}
    m = models.get(info.get("model")) or {}
    vision = "image" in (m.get("modalities") or ["text"]) and info.get("vision") is not False
    if engines.of(cfg).takes_images(cfg) is False:
        vision = False
    return {"vision": vision, "context": context(cfg, m), "languages": m.get("languages")}


def thinks(cfg: dict, models: dict) -> bool:
    """Whether a config yaml lets the model think before it answers: not when the model cannot (`thinking: false` in
    models.yaml) or the config switches it off (Engine.thinks). It takes every question either way, so this is no
    capability and nothing is n/a for it. It is part of the model variant (configs.variant), which the pages show as an
    icon after the name. Sync stores it on the config row."""
    m = models.get((cfg.get("info") or {}).get("model")) or {}
    return m.get("thinking") is not False and engines.of(cfg).thinks(cfg) is not False


def effort(cfg: dict, models: dict) -> str | None:
    """How hard a config makes the model think (specs.EFFORTS): what its yaml states, "off" for one that does not think, None when
    it is not stated. Sync stores it on the config row."""
    return cfg.get("effort") or (None if thinks(cfg, models) else "off")


def context(cfg: dict, model: dict) -> int | None:
    """The context of a config yaml (or of {info, settings} of a version), in tokens; None when unknown."""
    asked = (cfg.get("settings") or {}).get("context") or (cfg.get("info") or {}).get("context")
    return min((x for x in (asked, model.get("context_max")) if x), default=None)


def needs_context_sql(tv="tv") -> str:
    """SQL for the context a question needs, in tokens, with room for the reply (tv = a task_version row)."""
    return f"({_tokens(tv)} + {REPLY_ROOM})"


def needs_json_sql(tv="tv") -> str:
    """SQL for the capabilities a question needs, as a JSON array of their names."""
    each = " UNION ALL ".join(f"SELECT '{k}' AS k WHERE {c.needs(tv)}" for k, c in CAPABILITIES.items())
    return f"(SELECT json_group_array(k) FROM ({each}))"


def na_sql(cs="cs", tv="tv") -> tuple[str, str]:
    """SQL (why, kind) for why config row cs cannot take question tv, NULL when it can or nothing is known
    about the config. kind: the capability it lacks."""
    def case(value):
        return "CASE " + " ".join(f"WHEN {c.lacks(cs, tv)} THEN {value(k, c)}" for k, c in CAPABILITIES.items()) + " END"
    return case(lambda k, c: c.why(cs, tv)), case(lambda k, c: f"'{k}'")


class UnknownCapability(ValueError):
    """A capability that is not in CAPABILITIES was asked for."""


@dataclass(frozen=True)
class Pick:
    """Which questions a leaderboard counts. off: the capabilities whose questions are dropped; switches: the
    capabilities the board's questions need, as the page shows them (fixed: every question needs it, so it stays on);
    asked: every capability the person has on, also one this board does not offer."""
    off: list[str]
    switches: list[dict]
    asked: list[str]

    def counts(self, needs: Iterable[str]) -> bool:
        """Whether a question that needs these capabilities counts."""
        return not set(needs) & set(self.off)


EVERYTHING = Pick([], [], [])   # every question, as the Results tab and `evalkit report` show them


def pick(asked: Iterable[str] | None, questions: list[list[str]]) -> Pick:
    """The capabilities a board compares on. asked: the ones the person has on (None: the defaults); questions: what
    each question of the board needs. A capability none of them needs is not offered and leaves nobody out."""
    asked = {k for k, c in CAPABILITIES.items() if c.default} if asked is None else set(asked)
    if unknown := asked - set(CAPABILITIES):
        raise UnknownCapability(f"no capability {', '.join(sorted(unknown))}; there are {', '.join(CAPABILITIES)}")
    switches = []
    for k, c in CAPABILITIES.items():
        n = sum(k in needs for needs in questions)
        if n:
            fixed = n == len(questions)
            switches.append({"name": k, "label": c.label, "text": c.text, "questions": n, "fixed": fixed,
                             "on": fixed or k in asked})
    return Pick([s["name"] for s in switches if not s["on"]], switches, sorted(asked))


def left_out(na: dict, questions: set) -> dict:
    """{config: why} for the configs that cannot take one or more of these questions. na: {config: {question: why}}.
    A board leaves them out, so every model on it is scored on the same questions."""
    out = {}
    for config, by in na.items():
        whys = dict.fromkeys(why for q, why in by.items() if q in questions)
        if whys:
            out[config] = ", ".join(whys)
    return out
