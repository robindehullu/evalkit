"""Schemas for the yaml files evalkit reads: task, suite, config, study (and the option catalogue the planned
studies read) and parallel test. One small validator, no dependency: a schema says which keys a file may have, of which type, and
which are required. Unknown keys are errors, with a hint when the key looks like a typo.

Every `check_*` function returns a list of messages ("where: what is wrong"); an empty list means the file is valid.
`raise_if(messages)` raises SpecError with all of them. The schemas describe what the code reads (graders/,
configs.py, runner.py, explore.py, explore_plan.py, parallel.py, suites.py, tasks.py): a new key goes into its schema in the same
change that starts reading it.

Which files get checked, and when: `evalkit lint` checks all of them (tasks, suites, configs, studies, the option
catalogue and parallel tests) and lists every problem. The loaders check what they load: tasks.index/discover every task.yaml,
suites.load_all every suite, configs.load_all every config, explore.load_all every study and the catalogue,
parallel.load_all every parallel test. `evalkit sync` loads them all, so a broken file stops the sync (and with it the queue's next run) before anything is written.
"""
import datetime
import difflib
import re
import string


class SpecError(ValueError):
    """A yaml file does not match its schema. The message lists every problem."""


# ---------- the validator ----------

def _kind(v) -> str:
    return {dict: "a mapping", list: "a list", str: "text", bool: "a yes/no value", int: "a whole number",
            float: "a number", type(None): "empty"}.get(type(v), type(v).__name__)


class Node:
    def check(self, v, where: str, errs: list):
        raise NotImplementedError


class Any(Node):
    def check(self, v, where, errs):
        pass


class Str(Node):
    def __init__(self, nonempty=True, pattern: str | None = None):
        self.nonempty, self.pattern = nonempty, pattern

    def check(self, v, where, errs):
        if not isinstance(v, str):
            errs.append(f"{where}: must be text, is {_kind(v)}" + (" (quote it)" if isinstance(v, (bool, int, float)) else ""))
        elif self.nonempty and not v.strip():
            errs.append(f"{where}: must not be empty")
        elif self.pattern and not re.fullmatch(self.pattern, v):
            errs.append(f"{where}: {v!r} does not match {self.pattern}")


class Num(Node):
    def __init__(self, min=None, min_open=False, integer=False):
        self.min, self.min_open, self.integer = min, min_open, integer

    def check(self, v, where, errs):
        if isinstance(v, bool) or not isinstance(v, int if self.integer else (int, float)):
            errs.append(f"{where}: must be {'a whole number' if self.integer else 'a number'}, is {_kind(v)}")
        elif self.min is not None and (v <= self.min if self.min_open else v < self.min):
            errs.append(f"{where}: must be {'above' if self.min_open else 'at least'} {self.min}, is {v}")


def Int(min=None):
    return Num(min=min, integer=True)


class Bool(Node):
    def check(self, v, where, errs):
        if not isinstance(v, bool):
            errs.append(f"{where}: must be true or false, is {_kind(v)}")


class Enum(Node):
    def __init__(self, *values):
        self.values = values

    def check(self, v, where, errs):
        if not any(v == x and type(v) is type(x) for x in self.values):
            errs.append(f"{where}: must be one of {', '.join(map(str, self.values))}; is {v!r}")


class Date(Node):
    """A day, `2026-11-30` (yaml reads it as a date; quoted, as text), not after today."""

    def check(self, v, where, errs):
        if isinstance(v, str):
            try:
                v = datetime.date.fromisoformat(v)
            except ValueError:
                errs.append(f"{where}: {v!r} is not a day like 2026-11-30")
                return
        if not isinstance(v, datetime.date) or isinstance(v, datetime.datetime):
            errs.append(f"{where}: must be a day like 2026-11-30, is {_kind(v)}")
        elif v > datetime.date.today():
            errs.append(f"{where}: {v} is after today")


class Null(Node):
    def check(self, v, where, errs):
        if v is not None:
            errs.append(f"{where}: must be empty, is {_kind(v)}")


class Either(Node):
    """The first alternative that accepts the value; when none does, `expected` says what was expected."""

    def __init__(self, *alts, expected: str):
        self.alts, self.expected = alts, expected

    def check(self, v, where, errs):
        tries = []
        for a in self.alts:
            e = []
            a.check(v, where, e)
            if not e:
                return
            tries.append(e)
        # the alternative that fits the value's shape gives the most useful message
        errs.extend(next((e for a, e in zip(self.alts, tries) if _fits(a, v)), [f"{where}: must be {self.expected}, is {_kind(v)}"]))


def _fits(node, v) -> bool:
    return (isinstance(node, Obj) and isinstance(v, dict)) or (isinstance(node, List) and isinstance(v, list))


class List(Node):
    def __init__(self, item: Node, min=0):
        self.item, self.min = item, min

    def check(self, v, where, errs):
        if not isinstance(v, list):
            errs.append(f"{where}: must be a list, is {_kind(v)}")
            return
        if len(v) < self.min:
            errs.append(f"{where}: needs at least {self.min} item(s)")
        for i, x in enumerate(v):
            self.item.check(x, f"{where}[{i}]", errs)


def _key_text(k, where, errs) -> bool:
    if not isinstance(k, str):
        errs.append(f"{where}: key {k!r} is {_kind(k)}, not text (yaml reads on/off/yes/no and numbers as values: quote the key)")
        return False
    return True


class Map(Node):
    """A mapping with free keys (names chosen by the file) and one schema for the values."""

    def __init__(self, value: Node, min=0, keys: Node | None = None):
        self.value, self.min, self.keys = value, min, keys

    def check(self, v, where, errs):
        if not isinstance(v, dict):
            errs.append(f"{where}: must be a mapping, is {_kind(v)}")
            return
        if len(v) < self.min:
            errs.append(f"{where}: needs at least {self.min} entr{'y' if self.min == 1 else 'ies'}")
        for k, x in v.items():
            if _key_text(k, where, errs):
                if self.keys:
                    self.keys.check(k, f"{where}: key {k!r}", errs)
                self.value.check(x, f"{where}.{k}", errs)


class Obj(Node):
    """A mapping with known keys. Unknown keys are errors."""

    def __init__(self, fields: dict, required=(), extra_check=None):
        self.fields, self.required, self.extra_check = fields, tuple(required), extra_check

    def check(self, v, where, errs):
        if not isinstance(v, dict):
            errs.append(f"{where}: must be a mapping, is {_kind(v)}")
            return
        for k in self.required:
            if k not in v:
                errs.append(f"{where}: missing `{k}`")
        for k, x in v.items():
            if not _key_text(k, where, errs):
                continue
            if k not in self.fields:
                near = difflib.get_close_matches(k, self.fields, n=1)
                errs.append(f"{where}: unknown key `{k}`" + (f" (did you mean `{near[0]}`?)" if near else
                                                            f"; known: {', '.join(self.fields)}"))
            else:
                self.fields[k].check(x, f"{where}.{k}", errs)
        if self.extra_check:
            self.extra_check(v, where, errs)


def _one_of(*keys, required=True):
    """Obj.extra_check: exactly one of `keys` (at most one when not required)."""
    def f(v, where, errs):
        n = [k for k in keys if k in v]
        if len(n) > 1:
            errs.append(f"{where}: give only one of {', '.join(f'`{k}`' for k in keys)}")
        elif not n and required:
            errs.append(f"{where}: needs one of {', '.join(f'`{k}`' for k in keys)}")
    return f


def _all(*checks):
    def f(v, where, errs):
        for c in checks:
            c(v, where, errs)
    return f


def run(schema: Node, value, where: str) -> list[str]:
    errs: list[str] = []
    schema.check(value, where, errs)
    return errs


def raise_if(errs: list[str]):
    if errs:
        raise SpecError("\n".join(errs))


# ---------- graders ----------

FIELD = Enum("answer", "content")   # which part of the reply the grader reads (graders/deterministic.py answer_of)
_TEXTS = List(Str(), min=1)


def _regex(v, where, errs):
    _one_of("pattern", "patterns")(v, where, errs)
    for p in ([v["pattern"]] if "pattern" in v else v.get("patterns") or []):
        if isinstance(p, str):
            try:
                re.compile(p)
            except re.error as e:
                errs.append(f"{where}: pattern {p!r} is not a regular expression ({e})")


GRADERS = {
    "exact": Obj({"type": Any(), "field": FIELD}),
    "regex": Obj({"type": Any(), "field": FIELD, "pattern": Str(), "patterns": _TEXTS}, extra_check=_regex),
    "python_tests": Obj({"type": Any(), "tests": Str(), "allow_imports": List(Str()), "allow_names": List(Str()),
                         "forbid_imports": List(Str()),
                         "per_test_s": Num(min=0, min_open=True), "mem_mb": Int(min=1)}),
    "check": Obj({"type": Any(), "file": Str(), "field": FIELD}),
    "harness_cases": Obj({"type": Any()}),
    "value": Obj({"type": Any(), "kind": Enum("number", "date", "text"), "not": _TEXTS}, required=("type", "kind")),
    "judge": Obj({"type": Any(), "rubric": Str(), "show_reasoning": Bool()}),
    "original_grade": Obj({"type": Any()}),
}


def check_grader(spec, where="grader") -> list[str]:
    """One grader spec ({type: ..., options}) against the options its type reads."""
    if not isinstance(spec, dict) or "type" not in spec:
        return [f"{where}: must be a mapping with a `type` (one of {', '.join(GRADERS)})"]
    if spec["type"] not in GRADERS:
        near = difflib.get_close_matches(str(spec["type"]), GRADERS, n=1)
        return [f"{where}: unknown grader type {spec['type']!r}" + (f" (did you mean `{near[0]}`?)" if near else
                                                                   f"; known: {', '.join(GRADERS)}")]
    return run(GRADERS[spec["type"]], spec, f"{where} ({spec['type']})")


def check_graders(spec, where="grader") -> list[str]:
    """A task's `grader:`: one spec or a non-empty list of specs."""
    if isinstance(spec, list):
        if not spec:
            return [f"{where}: needs at least one grader"]
        return [e for i, g in enumerate(spec) for e in check_grader(g, f"{where}[{i}]")]
    return check_grader(spec, where)


# ---------- task.yaml ----------

def _conversation(v, where, errs):
    """`conversation`: the turns before the prompt. The prompt is the user's next message, so they go user, assistant,
    ... and end with the assistant (some chat templates refuse any other order)."""
    turns = v.get("conversation")
    if not isinstance(turns, list):
        return
    roles = [t.get("role") if isinstance(t, dict) else None for t in turns]
    if roles != ["user", "assistant"] * (len(turns) // 2):
        errs.append(f"{where}.conversation: turns must alternate user, assistant and end with the assistant (`prompt` is"
                    f" the user's next message)")
    if "harness" in v:
        errs.append(f"{where}: a harness task builds its own conversation: leave out `conversation`")


# The languages a task can be in (task.yaml `language`), by ISO 639-1 code, with the name a person reads
LANGUAGES = {"en": "English", "nl": "Dutch"}
# models.yaml `languages`: the languages the maker lists, which can be ones no task is in
MODEL_LANGUAGES = List(Str(pattern="[a-z]{2}"), min=1)

TURN = Obj({"role": Enum("user", "assistant"), "text": Str()}, required=("role", "text"))
TASK = Obj({
    "id": Str(), "title": Str(), "labels": List(Str()), "difficulty": Str(), "description": Str(),
    "language": Enum(*LANGUAGES), "prompt": Str(), "prompt_file": Str(), "answer_format": Enum("answer_line", "python_block"), "conversation": List(TURN, min=2),
    "expected": Any(), "reference": Str(),
    "image": Str(),
    "harness": Obj({"name": Str(), "settings": Map(Any())}, required=("name",)),
    "grader": Any(),
}, required=("id", "grader"), extra_check=_all(_one_of("prompt", "prompt_file"), _conversation))
# harnesses/<name>/harness.yaml (evalkit/harness.py says what each key is for)
HARNESS = Obj({"description": Str(), "files": List(Str()), "data": Map(Str()), "settings": Map(Any())},
              required=("description", "settings"))


def check_harness(spec, where="harness") -> list[str]:
    return run(HARNESS, spec, where)


_HASH = Str(pattern="[0-9a-f]{16,64}")
KEPT_VERSIONS = List(Obj({"reason": Str(), "versions": List(Obj({"task": Str(), "was": _HASH, "now": _HASH},
                                                                required=("task", "was", "now")), min=1)},
                         required=("reason", "versions")))


def check_kept_versions(spec, where="kept_versions") -> list[str]:
    return run(KEPT_VERSIONS, spec, where)


GOLDEN = ("golden", "golden_script")   # the one answer key of task.yaml before `expected` and `reference`


def _answer_key(spec: dict, where: str) -> list[str]:
    """The answer key goes with the graders that read it (graders.TASK_KEYS): `expected` with exact, which needs
    it; `reference` with the judge, which shows it when it is there."""
    from .graders import TASK_KEYS
    g = spec["grader"] if isinstance(spec["grader"], list) else [spec["grader"]]
    types = [x["type"] for x in g if isinstance(x, dict) and x.get("type") in GRADERS]
    reads = {TASK_KEYS[t][0] for t in types if t in TASK_KEYS}
    errs = []
    given_keys = {"expected": "expected" in spec, "reference": "reference" in spec}
    for key, given in given_keys.items():
        users = [t for t, (k, _) in TASK_KEYS.items() if k == key]
        if given and key not in reads:
            errs.append(f"{where}: `{key}` is read only by the {' and '.join(users)} grader"
                        f"{'s' if len(users) > 1 else ''}, and this task has none")
        need = [t for t in types if TASK_KEYS.get(t) == (key, True)]
        if need and not given:
            errs.append(f"{where}: the {need[0]} grader needs `{key}`")
    return errs


def check_models(models: dict) -> list[str]:
    """The `languages` of every model in models.yaml: a wrong list would make questions n/a, or ask them, unseen."""
    errs = []
    for name, m in models.items():
        if "languages" in (m or {}):
            MODEL_LANGUAGES.check(m["languages"], f"models.yaml: {name}.languages", errs)
    return errs


def check_task(spec, where="task") -> list[str]:
    errs = []
    if isinstance(spec, dict) and any(k in spec for k in GOLDEN):
        errs.append(f"{where}: `golden` is gone: write what exact compares against as `expected`, and the prose"
                    f" the judge is shown as `reference`")
        spec = {k: v for k, v in spec.items() if k not in GOLDEN}
    errs += run(TASK, spec, where)
    if isinstance(spec, dict) and "grader" in spec:
        grader_errs = check_graders(spec["grader"], f"{where}.grader")
        errs += grader_errs or _answer_key(spec, where)
    return errs


# ---------- suites ----------

_SAMPLING = Map(Num())
SUITE = Obj({
    "name": Str(), "description": Str(), "reps": Int(min=1), "grade": Bool(),
    "tasks": List(Str(), min=1),
    "params": Obj({"max_tokens": Int(min=1), "seed": Int(), "seed_step": Int(), "harness_overrides": Map(Any()),
                   "reasoning_effort": Either(Null(), Str(), expected="text or empty"),
                   "sampling": _SAMPLING}),
}, required=("description", "tasks"))
COLLECTION = Obj({"name": Str(), "description": Str(), "collection": List(Str(), min=1)},
                 required=("description", "collection"))


GONE = ("select", "include", "exclude")   # how suites chose their tasks before they listed them


def check_suite(spec, where="suite") -> list[str]:
    errs = run(COLLECTION if isinstance(spec, dict) and "collection" in spec else SUITE, spec, where)
    if isinstance(spec, dict) and any(k in spec for k in GONE):
        errs.append(f"{where}: a suite lists its task ids under tasks: (select, include and exclude are gone)")
    return errs


# ---------- configs ----------

_INFO = {"model": Str(), "quant": Str(), "variant": Str(), "mode": Str(), "engine": Str(), "engine_build": Str(),
         "context": Int(min=1), "sampling": _SAMPLING, "label": Str(), "vision": Bool()}
EFFORTS = ("off", "low", "medium", "high", "xhigh", "max")   # lowest first; off: without thinking


class Effort(Node):
    """One of EFFORTS. yaml reads a bare `off` as no, so the message says to quote it."""

    def check(self, v, where, errs):
        if isinstance(v, bool):
            errs.append(f"{where}: is a yes/no value; quote it: \"off\"")
        else:
            Enum(*EFFORTS).check(v, where, errs)


CONFIG = {   # the keys every config can have; its engine adds its own (Engine.fields)
    "name": Str(), "description": Str(), "info": Obj(_INFO), "imported": Obj(_INFO), "engine": Str(),
    "sampling": _SAMPLING, "request_extra": Map(Any()), "structured_output": Bool(),
    "preferred": Str(), "archived": Str(), "test": Str(), "effort": Effort(), "efforts": List(Effort(), min=1),
}


def check_config(spec, where="config", stem=None) -> list[str]:
    """A config yaml: the common keys and those of its engine. `stem`: the file's name without .yaml, which a `name:`
    in the file must repeat."""
    from . import engines   # the adapters describe their keys with this module's nodes
    if not isinstance(spec, dict):
        return [f"{where}: must be a mapping, is {_kind(spec)}"]
    if spec.get("engine") not in engines.ENGINES:
        return [f"{where}: `engine` must be one of {', '.join(engines.ENGINES)}; is {spec.get('engine')!r}"
                + (" (`endpoint:` is the format from before engines: see evalkit/configs.py)" if "endpoint" in spec else "")]
    eng = engines.of(spec)
    errs = run(Obj({**CONFIG, **eng.fields}, required=("engine", *eng.required)), spec, where)
    if not errs:
        errs += eng.check(spec, where) + _check_effort(spec, eng, where)
    if stem and isinstance(spec, dict) and spec.get("name") not in (None, stem):
        errs.append(f"{where}: `name` is {spec['name']!r} but the file is {stem}.yaml; drop `name` or make them match")
    return errs


def _check_effort(spec, eng, where) -> list[str]:
    """`effort` says what the config does and `efforts` what else it is run with (configs.with_efforts)."""
    own, more = spec.get("effort"), spec.get("efforts") or []
    if own is None:
        return [f"{where}: `efforts` needs `effort`: how hard the model thinks when it is not asked"] if more else []
    errs = []
    quiet = eng.thinks(spec) is False
    if quiet and own != "off":
        errs.append(f"{where}: `effort` is {own}, but it answers without thinking: write \"off\"")
    if own == "off" and not quiet:
        errs.append(f"{where}: `effort` is off, but it lets the model think")
    if quiet and more:
        errs.append(f"{where}: a config that answers without thinking has no `efforts`: write them in the one that thinks")
    asked = ((spec.get("request_extra") or {}).get("chat_template_kwargs") or {}).get("reasoning_effort")
    if asked is not None and asked != own:
        errs.append(f"{where}: `effort` is {own}, but `request_extra` asks for {asked}")
    if own in more:
        errs.append(f"{where}: `efforts`: {own} is this file's own `effort`")
    errs += [f"{where}: `efforts` has {e} twice" for e in EFFORTS if more.count(e) > 1]
    return errs


# ---------- studies and the option catalogue ----------

def _fields(text) -> set:
    """The {names} of a format string; ValueError when the braces are unbalanced."""
    return {f.split(".")[0].split("[")[0] for _, f, _, _ in string.Formatter().parse(text) if f}


def _dynamic(items, names, where, errs):
    """Format strings, against the names that exist when they are evaluated."""
    for kind, text in items:
        if not isinstance(text, str):
            continue
        try:
            unknown = sorted(_fields(text) - set(names))
            if unknown:
                errs.append(f"{where}: {text!r} uses {', '.join('{' + u + '}' for u in unknown)}, unknown here; known: "
                            f"{', '.join(sorted(names))}")
        except ValueError as e:
            errs.append(f"{where}: {e}")


_SCALAR = Either(Str(nonempty=False), Num(), expected="text or a number (quote on/off/yes/no)")
_FLAG = Str(pattern=r"-.*")
CHANGE = Obj({"set": Map(Either(_SCALAR, Null(), expected="text, a number or empty (empty removes the flag)"), keys=_FLAG),
              "remove": List(_FLAG), "add": List(_SCALAR),        # the engine's own arguments
              "settings": Map(Any()), "env": Map(Either(_SCALAR, Null(), expected="text, a number or empty")),
              "model": Either(Str(), Map(Either(Str(), Null(), expected="a path or empty")), expected="a path or a mapping"),
              "build": Str()})                                    # another build of the engine (evalkit/builds.py)
_LEVELS = Map(Either(CHANGE, Null(), expected="a change"))
OPTION_FIELDS = {
    "does": Str(), "kind": Enum("data", "numerics", "weights", "capability"), "trades": Str(), "when": Str(),
    "why": Str(), "why_not": Str(), "levels": _LEVELS,
}
OPTION_PATCH = Obj(OPTION_FIELDS)   # a study's `options:` entry adds to or overrides the catalogue's option of that name
OPTION = Obj(OPTION_FIELDS, required=("does", "kind"))

CATALOGUE = Obj({
    "survey": Obj({"gpu_overhead_mib": Int(min=0), "mmproj_compute_mib": Int(min=0), "fit_margin_mib": Int(min=0),
                   "spill_noise_mib": Int(min=0)}),
    "options": Map(OPTION, min=1),
}, required=("options",))

PROBE = Obj({"kl_positions": Int(min=0), "kl_top": Int(min=1), "kl_max": Num(min=0, min_open=True),
             "decode_tokens": Int(min=1), "long_tokens": Int(min=1), "reps": Int(min=1), "depths": List(Int(min=1)),
             "cold": Bool(), "reasoning_effort": Either(Null(), Str(), expected="text or empty"), "seed": Int(),
             "score_text": Str(pattern=r"[A-Za-z0-9][A-Za-z0-9._-]*"),   # a directory name under explore/text/
             "score_positions": Int(min=1), "loss_max": Num(min=0, min_open=True)})


class DepthWeights(Node):
    """A mapping from a context depth (a whole number of tokens, above 0) to a weight above 0."""

    def check(self, v, where, errs):
        if not isinstance(v, dict) or not v:
            errs.append(f"{where}: must be a mapping from a context depth to a weight, e.g. `{{16384: 0.5}}`")
            return
        for depth, w in v.items():
            if isinstance(depth, bool) or not isinstance(depth, int) or depth < 1:
                errs.append(f"{where}: key {depth!r} must be a context depth (a whole number of tokens, above 0)")
            Num(min=0, min_open=True).check(w, f"{where}.{depth}", errs)


def _needs_a_weight(v, where, errs):
    if not any(k in v for k in ("decode", "prefill")):
        errs.append(f"{where}: needs at least one weight: `decode` and/or `prefill`")


OBJECTIVE = Obj({"decode": Num(min=0, min_open=True), "prefill": DepthWeights()}, extra_check=_needs_a_weight)
STUDY = Obj({
    "name": Str(), "description": Str(), "rounds": Int(min=1), "race": Bool(), "probe": PROBE,
    "groups": Map(Obj({"base": Str(), "change": CHANGE}, required=("base",)), min=1),
    "objective": OBJECTIVE, "anchor": Str(), "min_context": Int(min=1),
    "consider": Either(Enum("all"), List(Str(), min=1), expected="`all` or a list of option names"),
    "options": Map(OPTION_PATCH),
}, required=("description", "groups"))


def levels_of(opt) -> int:
    """Upper bound of the levels one option can have: its listed levels."""
    return len(opt.get("levels") or {})


def check_catalogue(cat, names, where="options catalogue") -> list[str]:
    """An option catalogue (explore/options/<engine>.yaml). `names`: the facts and settings its conditions may use."""
    errs = run(CATALOGUE, cat, where)
    if errs or not isinstance(cat, dict):
        return errs
    for name, opt in cat["options"].items():
        errs += _check_option(opt, names, f"{where}.options.{name}")
    return errs


def _check_option(opt, names, where) -> list[str]:
    errs: list[str] = []
    when = opt.get("when")
    if when:
        from .explore_plan import WHEN
        if when not in WHEN:
            errs.append(f"{where}: unknown condition {when!r}; known: {', '.join(WHEN)}")
    _dynamic([("text", opt.get(k)) for k in ("why", "why_not", "trades")], names, where, errs)
    return errs


def _strings(x):
    if isinstance(x, dict):
        for k, v in x.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(x, list):
        for v in x:
            yield from _strings(v)
    elif isinstance(x, str):
        yield x


def check_study(study, *, names, catalogue=None, configs=None, where="study") -> list[str]:
    """A study file. `names`: what its option conditions may use. With `catalogue` (the parsed option catalogue) the
    options a planned study considers are checked to exist; with `configs` (configs.load_all) every group's base
    config must exist and be one evalkit starts itself."""
    from . import engines
    errs = run(STUDY, study, where)
    if errs or not isinstance(study, dict):
        return errs
    planned = "consider" in study
    if "options" in study and not planned:
        errs.append(f"{where}: `options` goes with `consider`")
    if planned:
        errs += _check_planned(study, names, catalogue, where)
    errs += _check_objective_anchor(study, where)
    for g, grp in study["groups"].items():
        if configs is not None:
            base = (configs or {}).get(grp.get("base"))
            if base is None:
                errs.append(f"{where}.groups.{g}: base config {grp.get('base')!r} does not exist")
            elif base.get("effort_of"):
                errs.append(f"{where}.groups.{g}: base config {grp['base']} is an effort of {base['effort_of']}: a study"
                            " tunes the file's own config, and its efforts follow")
            elif not engines.of(base).studies:
                errs.append(f"{where}.groups.{g}: studies cannot change the setup of base config {grp['base']}"
                            f" (engine {base['engine']})")
            else:
                errs += _check_changes(study, grp, base, f"{where}.groups.{g}")
    if configs is not None:
        errs += _check_one_variant(study, configs, where)
    return errs


def _check_one_variant(study, cfgs, where) -> list[str]:
    """A study covers one set of weights (configs.display_name: model, quant, mode): its groups are engines or base
    setups of the same weights, whether or not they take images. Sizes are never raced: a smaller quant trades accuracy for speed, which a pick by
    speed and RAM cannot weigh."""
    from . import explore
    variants = explore.variants(study, cfgs)
    if len(variants) < 2:
        quiet = explore.without_thinking(study, cfgs)
        if quiet and len(quiet) < sum(map(len, variants.values())):
            return [f"{where}: the groups {', '.join(quiet)} answer without thinking and the others think, which a pick"
                    " by speed cannot weigh: write one study for each"]
        return []
    return [f"{where}: a study covers one model variant, these groups are of "
            + "; ".join(f"{v} ({', '.join(gs)})" for v, gs in variants.items())
            + ": write one study per variant"]


def _check_changes(study, group, base, where) -> list[str]:
    """Every change a study makes to a group's base config, one at a time, has to give a config its engine accepts."""
    from . import explore
    errs = []
    plain = {k: v for k, v in base.items() if k != "status"}   # configs.load_all adds the status
    start = explore.apply_change(plain, group.get("change"))
    changes = {"change": None}
    changes.update({f"{o}.{lv}": ch for o, opt in (study.get("options") or {}).items()
                    for lv, ch in (opt.get("levels") or {}).items()})
    for name, ch in changes.items():
        errs += [e for e in check_config(explore.apply_change(start, ch), f"{where} with {name}") if e not in errs]
    return errs


def _check_objective_anchor(study, where) -> list[str]:
    errs = []
    depths = (study.get("probe") or {}).get("depths")   # the default depths live in explore.PROBE, which imports this module
    if depths:
        for d in (study.get("objective") or {}).get("prefill") or {}:
            if d not in depths:
                errs.append(f"{where}.objective.prefill: depth {d} is not one of probe.depths ({', '.join(map(str, depths))})")
    if "anchor" in study and study["anchor"] not in study["groups"]:
        errs.append(f"{where}.anchor: unknown group {study['anchor']!r}; groups: {', '.join(study['groups'])}")
    return errs


def merged_options(catalogue: dict | None, study: dict) -> dict:
    """The options a study can use: the catalogue's, each with the study's additions (`options:`) laid over it."""
    opts = {k: dict(v) for k, v in ((catalogue or {}).get("options") or {}).items()}
    for k, extra in (study.get("options") or {}).items():
        opts[k] = {**opts.get(k, {}), **extra}
    return opts


def considered(study: dict, opts: dict) -> list[str]:
    """The options a planned study considers: its list, or for `consider: all` every option that does not change the
    weights or give up a capability (those only when listed)."""
    if study["consider"] == "all":
        return [k for k, o in opts.items() if o.get("kind") not in ("weights", "capability")]
    return list(study["consider"])


def _check_planned(study, names, catalogue, where) -> list[str]:
    errs = []
    opts = merged_options(catalogue, study)
    for k, patch in (study.get("options") or {}).items():
        errs += _check_option(patch, names, f"{where}.options.{k}")
        if catalogue is not None:   # the option as the planner will see it: the catalogue's, with these additions
            errs += run(OPTION, opts[k], f"{where}.options.{k}")
    if catalogue is not None and study["consider"] != "all":
        for k in study["consider"]:
            if k not in opts:
                errs.append(f"{where}.consider: option `{k}` is not in the options catalogue nor in the study's `options`;"
                            f" known: {', '.join(opts)}")
    return errs


PARALLEL = Obj({"name": Str(), "description": Str(), "configs": List(Str(), min=1), "levels": List(Int(min=1), min=1),
                "context": Int(min=1), "workloads": List(Str(), min=1)},
               required=("description", "configs", "levels", "context", "workloads"))


def check_parallel(test, configs=None, where="parallel test", stem=None) -> list[str]:
    """A parallel test (evalkit/parallel.py). configs (configs.load_all): every config it names must exist. Each
    workload's prompt and reply must fit in the context a request gets. stem: the file's name without .yaml, which a
    `name:` in the file must repeat."""
    from .parallel import WORKLOADS
    errs = run(PARALLEL, test, where)
    if errs:
        return errs
    if stem is not None and test.get("name", stem) != stem:
        errs.append(f"{where}: name {test['name']!r} is not the file's name")
    for key in ("configs", "workloads"):
        if len(set(test[key])) < len(test[key]):
            errs.append(f"{where}.{key}: names one twice")
    if test["levels"] != sorted(set(test["levels"])):
        errs.append(f"{where}.levels: list each level once, lowest first")
    for c in test["configs"] if configs is not None else ():
        if c not in configs:
            errs.append(f"{where}.configs: config {c!r} does not exist")
    for w in test["workloads"]:
        if w not in WORKLOADS:
            errs.append(f"{where}.workloads: unknown workload {w!r}; known: {', '.join(WORKLOADS)}")
            continue
        need = WORKLOADS[w]["prompt_tokens"] + WORKLOADS[w]["max_tokens"]
        if need > test["context"]:
            errs.append(f"{where}.context: workload {w} needs {need} tokens (a prompt of up to"
                        f" {WORKLOADS[w]['prompt_tokens']} and a reply of {WORKLOADS[w]['max_tokens']}), a request"
                        f" gets {test['context']}")
    return errs
