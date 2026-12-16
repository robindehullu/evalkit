"""What a grader's version hashes: its own code, found by following the names it uses.

`code(fn, ...)` is the source of each function given, plus every function and constant they reach by name inside
evalkit, followed recursively: a function adds its source, a constant (a string, number, collection or compiled
pattern at module level) adds its value. Python's own modules and other libraries are not followed. So a grader's
version changes when its own function, a helper it calls or a constant it reads changes, and not when anything else
in its module does (a comment outside these functions, another grader).

A grader reaches its helpers by name (`from .deterministic import answer_of`), never through a module
(`deterministic.answer_of`): a name read through a module cannot be followed, so `code` refuses it.
"""
import inspect
import re
import types

PACKAGE = "evalkit"
CONSTANT = (str, bytes, int, float, bool, type(None), tuple, list, dict, set, frozenset, re.Pattern)


class Unfollowable(TypeError):
    """A grader uses code of this package that its version cannot follow."""


def _ours(module_name: str, package: str) -> bool:
    return module_name == package or module_name.startswith(package + ".")


def _names(code: types.CodeType):
    yield from code.co_names
    for c in code.co_consts:
        if isinstance(c, types.CodeType):   # nested functions, lambdas, comprehensions
            yield from _names(c)


def _value(v):
    if isinstance(v, re.Pattern):
        return ["re", v.pattern, v.flags]
    if isinstance(v, (set, frozenset)):
        return ["set", sorted(map(repr, v))]
    return repr(v)


def code(*fns, package: str = PACKAGE) -> list:
    """[(qualified name, source or value)], sorted: fns and everything of `package` they reach by name."""
    seen: dict[str, object] = {}

    def visit(fn):
        key = f"{fn.__module__}.{fn.__qualname__}"
        if key in seen:
            return
        seen[key] = inspect.getsource(fn)
        g = fn.__globals__
        for name in sorted(set(_names(fn.__code__))):
            if name not in g or name.startswith("__"):   # a builtin, an attribute name, the module's own __name__
                continue
            v = g[name]
            if isinstance(v, types.ModuleType):
                if _ours(v.__name__, package):
                    raise Unfollowable(f"{key} uses module {v.__name__} as {name}: import the names it uses from it,"
                                       " so the grader's version follows them")
            elif isinstance(v, types.FunctionType):
                if _ours(v.__module__, package):
                    visit(v)
            elif isinstance(v, type):
                if _ours(v.__module__, package):
                    raise Unfollowable(f"{key} uses class {name}: a grader's version follows functions and constants")
            elif isinstance(v, CONSTANT) and _ours(fn.__module__, package):
                seen.setdefault(f"{fn.__module__}.{name}", _value(v))

    for f in fns:
        visit(f)
    return sorted(seen.items())
