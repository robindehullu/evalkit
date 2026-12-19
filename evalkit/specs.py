"""Schemas for the yaml files evalkit reads: task, suite, config and study (and the option catalogue the planned
studies read). One small validator, no dependency: a schema says which keys a file may have, of which type, and
which are required. Unknown keys are errors, with a hint when the key looks like a typo.

Every `check_*` function returns a list of messages ("where: what is wrong"); an empty list means the file is valid.
`raise_if(messages)` raises SpecError with all of them. The schemas describe what the code reads (graders/,
configs.py, runner.py, explore.py, explore_plan.py, suites.py, tasks.py): a new key goes into its schema in the same
change that starts reading it.

Which files get checked, and when: `evalkit lint` checks all of them (tasks, suites, configs, studies and the option
catalogue) and lists every problem. The loaders check what they load: tasks.index/discover every task.yaml,
suites.load_all every suite, configs.load_all every config, explore.load_all every study and the catalogue. `evalkit
sync` loads all four, so a broken file stops the sync (and with it the queue's next run) before anything is written.
"""
import ast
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


def _contains(v, where, errs):
    """`all` (every text must appear: score = share found) or `any` (one is enough): exactly one, and not empty.
    An empty list has no meaning and made the grade function divide by zero."""
    _one_of("all", "any")(v, where, errs)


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
    "numeric": Obj({"type": Any(), "field": FIELD, "tol_abs": Num(min=0), "tol_rel": Num(min=0)}),
    "regex": Obj({"type": Any(), "field": FIELD, "pattern": Str(), "patterns": _TEXTS}, extra_check=_regex),
    "contains": Obj({"type": Any(), "field": FIELD, "all": _TEXTS, "any": _TEXTS}, extra_check=_contains),
    "python_tests": Obj({"type": Any(), "tests": Str(), "allow_imports": List(Str()), "timeout_s": Num(min=0, min_open=True),
                         "per_test_s": Num(min=0, min_open=True), "mem_mb": Int(min=1)}),
    "check": Obj({"type": Any(), "file": Str(), "field": FIELD}),
    "harness_cases": Obj({"type": Any()}),
    "judge": Obj({"type": Any(), "rubric": Str(), "show_reasoning": Bool()}),
    "human": Obj({"type": Any()}),
    "none": Obj({"type": Any()}),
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

TASK = Obj({
    "id": Str(), "title": Str(), "labels": List(Str()), "difficulty": Str(), "description": Str(), "aka": Str(),
    "prompt": Str(), "prompt_file": Str(), "system": Str(), "answer_format": Enum("answer_line"),
    "expected": Any(), "expected_script": Str(), "reference": Str(),
    "image": Str(), "limits": Obj({"max_tokens": Int(min=1), "timeout_s": Num(min=0, min_open=True)}),
    "harness": Obj({"module": Str(), "task": Str(), "files": List(Str())}, required=("module", "task")),
    "grader": Any(),
}, required=("id", "grader"), extra_check=_all(_one_of("prompt", "prompt_file"),
                                               _one_of("expected", "expected_script", required=False)))
GOLDEN = ("golden", "golden_script")   # the one answer key of task.yaml before `expected` and `reference`


def _answer_key(spec: dict, where: str) -> list[str]:
    """The answer key goes with the graders that read it (graders.TASK_KEYS): `expected` (or `expected_script`) with
    exact and numeric, which need it; `reference` with the judge, which shows it when it is there."""
    from .graders import TASK_KEYS
    g = spec["grader"] if isinstance(spec["grader"], list) else [spec["grader"]]
    types = [x["type"] for x in g if isinstance(x, dict) and x.get("type") in GRADERS]
    reads = {TASK_KEYS[t][0] for t in types if t in TASK_KEYS}
    errs = []
    given_keys = {"expected": "expected" in spec or "expected_script" in spec, "reference": "reference" in spec}
    for key, given in given_keys.items():
        users = [t for t, (k, _) in TASK_KEYS.items() if k == key]
        if given and key not in reads:
            errs.append(f"{where}: `{key}` is read only by the {' and '.join(users)} grader"
                        f"{'s' if len(users) > 1 else ''}, and this task has none")
        need = [t for t in types if TASK_KEYS.get(t) == (key, True)]
        if need and not given:
            errs.append(f"{where}: the {need[0]} grader needs `{key}`" +
                        (" (or `expected_script`)" if key == "expected" else ""))
    return errs


def check_task(spec, where="task") -> list[str]:
    errs = []
    if isinstance(spec, dict) and any(k in spec for k in GOLDEN):
        errs.append(f"{where}: `golden` is gone: write what exact or numeric compares against as `expected` (or"
                    f" `expected_script`), and the prose the judge is shown as `reference`")
        spec = {k: v for k, v in spec.items() if k not in GOLDEN}
    errs += run(TASK, spec, where)
    if isinstance(spec, dict) and "grader" in spec:
        grader_errs = check_graders(spec["grader"], f"{where}.grader")
        errs += grader_errs or _answer_key(spec, where)
    return errs


# ---------- suites ----------

_SAMPLING = Map(Num())
SUITE = Obj({
    "name": Str(), "description": Str(), "aka": Str(), "reps": Int(min=1), "grade": Bool(),
    "tasks": List(Str(), min=1),
    "params": Obj({"max_tokens": Int(min=1), "seed": Int(), "seed_step": Int(), "harness_overrides": Map(Any()),
                   "reasoning_effort": Either(Null(), Str(), expected="text or empty"),
                   "sampling": _SAMPLING}),
}, required=("description", "tasks"))
COLLECTION = Obj({"name": Str(), "description": Str(), "aka": Str(), "collection": List(Str(), min=1)},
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
CONFIG = {   # the keys every config can have; its engine adds its own (Engine.fields)
    "name": Str(), "description": Str(), "info": Obj(_INFO), "imported": Obj(_INFO), "engine": Str(),
    "sampling": _SAMPLING, "request_extra": Map(Any()), "structured_output": Bool(),
    "preferred": Str(), "archived": Str(), "test": Str(),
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
        errs += eng.check(spec, where)
    if stem and isinstance(spec, dict) and spec.get("name") not in (None, stem):
        errs.append(f"{where}: `name` is {spec['name']!r} but the file is {stem}.yaml; drop `name` or make them match")
    return errs


# ---------- studies and the option catalogue ----------

FUNCTIONS = {"ceil", "floor", "min", "max"}   # what `when` and `sizes` expressions may call (explore_plan._eval)
_CONSTANTS = {"True", "False", "None"}
_OPS = (ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.USub, ast.UAdd, ast.BinOp, ast.Add, ast.Sub,
        ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow, ast.Compare, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt,
        ast.GtE, ast.Is, ast.IsNot, ast.IfExp, ast.Constant, ast.Load)


def expression(expr, names) -> "code":
    """Compile a `when` or `sizes` expression of an option. Only arithmetic, comparisons, and/or/not, the functions
    ceil, floor, min and max, and the names in `names` (the facts a survey measures and the study's own settings) are
    allowed: a name that is not one of them is a SpecError, not a condition that quietly does not hold."""
    try:
        tree = ast.parse(str(expr).strip(), mode="eval")
    except SyntaxError as e:
        raise SpecError(f"{expr!r} is not an expression ({e.msg})") from None
    for n in ast.walk(tree):
        if isinstance(n, ast.Name):
            if n.id not in names and n.id not in FUNCTIONS and n.id not in _CONSTANTS:
                near = difflib.get_close_matches(n.id, sorted(names), n=1)
                raise SpecError(f"{expr!r}: unknown name `{n.id}`" + (f" (did you mean `{near[0]}`?)" if near else
                                                                    f"; known: {', '.join(sorted(names))}"))
        elif isinstance(n, ast.Call):
            if not (isinstance(n.func, ast.Name) and n.func.id in FUNCTIONS and not n.keywords):
                raise SpecError(f"{expr!r}: only {', '.join(sorted(FUNCTIONS))} can be called")
        elif not isinstance(n, _OPS):
            raise SpecError(f"{expr!r}: `{type(n).__name__}` is not allowed in a condition")
    return compile(tree, "<option>", "eval")


def _fields(text) -> set:
    """The {names} of a format string; ValueError when the braces are unbalanced."""
    return {f.split(".")[0].split("[")[0] for _, f, _, _ in string.Formatter().parse(text) if f}


def _dynamic(items, names, where, errs):
    """`when` / `sizes` expressions and format strings, against the names that exist when they are evaluated."""
    for kind, text in items:
        if not isinstance(text, str):
            continue
        try:
            if kind == "expr":
                expression(text, names)
            else:
                unknown = sorted(_fields(text) - set(names))
                if unknown:
                    errs.append(f"{where}: {text!r} uses {', '.join('{' + u + '}' for u in unknown)}, unknown here; known: "
                                f"{', '.join(sorted(names))}")
        except (SpecError, ValueError) as e:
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
    "why": Str(), "why_not": Str(), "levels": _LEVELS, "sizes": List(Str(), min=1), "round_to": Int(min=1),
    "round_down": Bool(), "name": Str(), "change": CHANGE,
}
OPTION_PATCH = Obj(OPTION_FIELDS)   # a study's `options:` entry adds to or overrides the catalogue's option of that name
# An online prior (explore_plan.online_priors): what an upstream source says about an option, reviewed by a person
# before it goes into the engine's catalogue. It explains a plan and never decides one, so a study cannot add one.
PRIOR = Obj({"source": Str(pattern=r"https?://\S+"), "date": Date(), "claim": Str(), "hardware": Str(),
             "version": Str(), "when": Str(), "confidence": Enum("low", "medium", "high")},
            required=("source", "date", "claim", "confidence"))
OPTION = Obj({**OPTION_FIELDS, "prior": List(PRIOR, min=1)}, required=("does", "kind"),
             extra_check=lambda v, where, errs: ("sizes" in v and "change" not in v) and errs.append(
                 f"{where}: `sizes` needs `change` (the change of one size, with {{value}}, {{gib}} or {{k}} in it)"))
LEVEL_VARS = {"value", "gib", "k"}   # what a sized level's name and change can use (explore_plan.option_levels)

CATALOGUE = Obj({
    "survey": Obj({"gpu_overhead_mib": Int(min=0), "mmproj_compute_mib": Int(min=0), "fit_margin_mib": Int(min=0),
                   "spill_noise_mib": Int(min=0)}),
    "options": Map(OPTION, min=1),
}, required=("options",))

PROBE = Obj({"kl_positions": Int(min=0), "kl_top": Int(min=1), "kl_max": Num(min=0, min_open=True),
             "decode_tokens": Int(min=1), "long_tokens": Int(min=1), "reps": Int(min=1), "depths": List(Int(min=1)),
             "cold": Bool(), "reasoning_effort": Either(Null(), Str(), expected="text or empty"), "seed": Int(),
             "score_text": Str(pattern=r"[A-Za-z0-9][A-Za-z0-9._-]*"),   # a directory name under explore/text/
             "score_positions": Int(min=1), "loss_max": Num(min=0, min_open=True),
             # the turn probe of a study whose objective is `turn` (explore.TURN has the defaults)
             "turn": Obj({"depth": Int(min=1), "new_tokens": Int(min=1), "out_tokens": Int(min=1)})})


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
    if "turn" in v:
        if any(k in v for k in ("decode", "prefill")):
            errs.append(f"{where}: `turn` is the whole objective: it goes without `decode` and `prefill`")
    elif not any(k in v for k in ("decode", "prefill")):
        errs.append(f"{where}: needs at least one weight: `decode` and/or `prefill`, or `turn`")


# `turn`: seconds per agent turn (explore.merit), with the turn mix of the agent tasks' answers (`agent`,
# explore_plan.turn_mix) or the study's own: new (uncached) input and output tokens per turn.
TURN_MIX = Obj({"new_tokens": Num(min=0, min_open=True), "out_tokens": Num(min=0, min_open=True)},
               required=("new_tokens", "out_tokens"))
OBJECTIVE = Obj({"decode": Num(min=0, min_open=True), "prefill": DepthWeights(),
                 "turn": Either(Enum("agent"), TURN_MIX, expected="`agent` or {new_tokens, out_tokens}")},
                extra_check=_needs_a_weight)
AXES = Map(Map(Either(CHANGE, Null(), expected="a change"), min=1), min=1)
STUDY = Obj({
    "name": Str(), "description": Str(), "rounds": Int(min=1), "race": Bool(), "probe": PROBE,
    "groups": Map(Obj({"base": Str(), "change": CHANGE, "axes": AXES}, required=("base",)), min=1),
    "objective": OBJECTIVE, "anchor": Str(), "min_context": Int(min=1), "ram_budget_gib": Num(min=0, min_open=True),
    "ignore_ram": Bool(),
    # a grid study
    "axes": AXES, "reference": Map(Str()), "exclude": List(Map(Str(), min=1)),
    # a planned study
    "consider": Either(Enum("all"), List(Str(), min=1), expected="`all` or a list of option names"),
    "options": Map(OPTION_PATCH),
}, required=("description", "groups"))
GRID_ONLY, PLANNED_ONLY = ("axes", "reference", "exclude"), ("options",)


def levels_of(opt) -> int:
    """Upper bound of the levels one option can have: its listed levels and its sizes."""
    return len(opt.get("levels") or {}) + len(opt.get("sizes") or [])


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
    _dynamic([("expr", opt.get("when")), *(("expr", s) for s in opt.get("sizes") or []),
              *(("text", opt.get(k)) for k in ("why", "why_not", "trades"))], names, where, errs)
    for i, p in enumerate(opt.get("prior") or []):
        _dynamic([("expr", p.get("when"))], names, f"{where}.prior[{i}]", errs)
    _dynamic([("text", opt.get("name")), *(("text", t) for t in _strings(opt.get("change")))], LEVEL_VARS, where, errs)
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
    if planned and "axes" in study:
        errs.append(f"{where}: a study lists `axes` (a grid) or `consider` (planned), not both")
    if not planned and "axes" not in study and not any(isinstance(g, dict) and "axes" in g
                                                         for g in study["groups"].values()):
        return errs + [f"{where}: needs `axes` (a grid, in the study or in its groups) or `consider` (planned)"]
    for k in (PLANNED_ONLY if not planned else GRID_ONLY):
        if k in study:
            errs.append(f"{where}: `{k}` is for {'planned' if k in PLANNED_ONLY else 'grid'} studies only")
    if planned:
        errs += _check_planned(study, names, catalogue, where)
    else:
        errs += _check_grid(study, where)
    errs += _check_objective_anchor(study, where)
    for g, grp in study["groups"].items():
        if planned and "axes" in grp:
            errs.append(f"{where}.groups.{g}: `axes` is for grid studies only")
        if configs is not None:
            base = (configs or {}).get(grp.get("base"))
            if base is None:
                errs.append(f"{where}.groups.{g}: base config {grp.get('base')!r} does not exist")
            elif not engines.of(base).studies:
                errs.append(f"{where}.groups.{g}: studies cannot change the setup of base config {grp['base']}"
                            f" (engine {base['engine']})")
            else:
                errs += _check_changes(study, grp, base, f"{where}.groups.{g}")
    if configs is not None:
        errs += _check_one_variant(study, configs, where)
    return errs


def _check_one_variant(study, cfgs, where) -> list[str]:
    """A study covers one model variant (configs.display_name: model, quant, mode): its groups are engines or base
    setups of the same weights. Sizes are never raced: a smaller quant trades accuracy for speed, which a pick by
    speed and RAM cannot weigh."""
    from . import explore
    variants = explore.variants(study, cfgs)
    if len(variants) < 2:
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
    changes.update({f"{a}.{lv}": ch for a, levels in (study.get("axes") or {}).items() for lv, ch in levels.items()})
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


def _check_grid(study, where) -> list[str]:
    """Axes are the study's, plus per group the group's own `axes` (merged for that group only, never under a name the
    study's axes use). `reference` and `exclude` may name any of them."""
    errs, axes, groups = [], study.get("axes") or {}, study["groups"]
    own = {g: grp.get("axes") or {} for g, grp in groups.items()}
    for ax in axes:
        if ax == "group":
            errs.append(f"{where}.axes: an axis cannot be called `group` (`exclude` uses that key for the group)")
    for g, gax in own.items():
        for ax in gax:
            if ax == "group":
                errs.append(f"{where}.groups.{g}.axes: an axis cannot be called `group` (`exclude` uses that key for the group)")
            elif ax in axes:
                errs.append(f"{where}.groups.{g}.axes: axis `{ax}` is also one of the study's `axes`; a group's axes must"
                            " have names of their own")

    def levels_in(group=None) -> dict:   # axis -> its levels, for one group, or for every group together
        out = {a: set(lv) for a, lv in axes.items()}
        for g in ([group] if group else own):
            for a, lv in own[g].items():
                out.setdefault(a, set()).update(lv)
        return out

    def check_level(a, lv, known, at):
        if a not in known:
            errs.append(f"{at}: unknown axis `{a}`; axes: {', '.join(known)}")
        elif lv not in known[a]:
            errs.append(f"{at}.{a}: unknown level {lv!r}; levels: {', '.join(known[a])}")

    for a, lv in (study.get("reference") or {}).items():
        check_level(a, lv, levels_in(), f"{where}.reference")
    for i, ex in enumerate(study.get("exclude") or []):
        group = ex.get("group")
        if group is not None and group not in groups:
            errs.append(f"{where}.exclude[{i}]: unknown group {group!r}; groups: {', '.join(groups)}")
            group = None
        known = levels_in(group)
        for a, lv in ex.items():
            if a != "group":
                check_level(a, lv, known, f"{where}.exclude[{i}]")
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
