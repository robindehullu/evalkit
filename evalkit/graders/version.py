"""What a grader's version hashes: its own code, found by following the names it uses.

`code(fn, ...)` is the source of each function given, plus every function and constant they reach inside evalkit,
followed recursively: through the global names a function reads, its default arguments and its closure. A function
adds its source, a constant (plain data at module level: strings, numbers, None, compiled patterns, and lists,
tuples, dicts and sets of them) adds its value. Python's own modules and other libraries are not followed. So a
grader's version changes when its own function, a helper it calls or a constant it reads changes, and not when
anything else in its module does (a comment outside these functions, another grader).

Whatever it cannot follow, it refuses (Unfollowable) instead of skipping it or hashing its repr (a function's repr
holds its address, which changes every process): a helper reached through a module (`deterministic.answer_of`; import
the name itself), a function inside a constant, a wrapped or cached function (`functools.wraps`, `lru_cache`), a class
of evalkit, or any other object.
"""
import inspect
import json
import re
import types

PACKAGE = "evalkit"
SCALAR = (str, bytes, int, float, complex, bool, type(None))
LIBRARY_CALLABLE = (types.BuiltinFunctionType, types.MethodWrapperType, types.WrapperDescriptorType)


class Unfollowable(TypeError):
    """A grader uses something its version cannot follow."""


def _ours(module_name, package: str) -> bool:
    return bool(module_name) and (module_name == package or module_name.startswith(package + "."))


def _names(code: types.CodeType):
    yield from code.co_names
    for c in code.co_consts:
        if isinstance(c, types.CodeType):   # nested functions, lambdas, comprehensions
            yield from _names(c)


def _data(v, where: str):
    """A canonical, process-independent form of a plain-data value; Unfollowable for anything else."""
    if isinstance(v, re.Pattern):
        return ["re", v.pattern, v.flags]
    if isinstance(v, SCALAR):
        return [type(v).__name__, repr(v)]
    if isinstance(v, (list, tuple)):
        return [type(v).__name__, [_data(x, where) for x in v]]
    if isinstance(v, dict):
        return ["dict", [[_data(k, where), _data(x, where)] for k, x in v.items()]]
    if isinstance(v, (set, frozenset)):
        return ["set", sorted(json.dumps(_data(x, where)) for x in v)]
    raise Unfollowable(f"{where} holds a {type(v).__name__}, which a grader's version cannot follow: keep plain data in"
                       " constants and reach functions by name")


def code(*fns, package: str = PACKAGE) -> list:
    """[(qualified name, source or value)], sorted: fns and everything of `package` they reach."""
    seen: dict[str, object] = {}

    def use(v, name: str, owner: str, module: str):
        """What function `owner` (of module `module`) reaches as `name`: followed, hashed, passed over or refused."""
        if isinstance(v, types.ModuleType):
            if _ours(v.__name__, package):
                raise Unfollowable(f"{owner} uses module {v.__name__} as {name}: import the names it uses from it,"
                                   " so the grader's version follows them")
        elif hasattr(v, "__wrapped__"):
            if _ours(getattr(v, "__module__", None), package):
                raise Unfollowable(f"{owner} uses {name}, a wrapped or cached function: its version cannot see what"
                                   " the wrapper does")
        elif isinstance(v, types.FunctionType):
            if _ours(v.__module__, package):
                visit(v)
        elif isinstance(v, type):
            if _ours(v.__module__, package):
                raise Unfollowable(f"{owner} uses class {name}: a grader's version follows functions and constants")
        elif isinstance(v, LIBRARY_CALLABLE):
            pass   # a builtin or a C function of a library
        else:
            seen.setdefault(f"{module}.{name}", _data(v, f"{owner} -> {name}"))

    def visit(fn):
        key = f"{fn.__module__}.{fn.__qualname__}"
        if key in seen:
            return
        if hasattr(fn, "__wrapped__"):
            raise Unfollowable(f"{key} is wrapped: its version cannot see what the wrapper does")
        seen[key] = inspect.getsource(fn)
        g = fn.__globals__
        for name in sorted(set(_names(fn.__code__))):
            if name in g and not name.startswith("__"):   # else a builtin, an attribute name, the module's __name__
                use(g[name], name, key, fn.__module__)
        for i, d in enumerate([*(fn.__defaults__ or ()), *(fn.__kwdefaults__ or {}).values()]):
            use(d, f"{fn.__qualname__}.<default {i}>", key, fn.__module__)
        for name, cell in zip(fn.__code__.co_freevars, fn.__closure__ or ()):
            use(cell.cell_contents, f"{fn.__qualname__}.<closure {name}>", key, fn.__module__)

    for f in fns:
        visit(f)
    return sorted(seen.items())
