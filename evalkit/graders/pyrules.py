"""The rules for Python code a model writes, for the python_tests grader and the harnesses of the hard tasks (harnesses/shared/python_cases.py): what is
refused before the code runs (check) and the sentence that tells the model so (rules).

The sentence is short on purpose. A list of every module and name costs the model thinking, so nothing may be refused that
the sentence does not cover: a harmless module belongs in ALLOW, and a name counts only where it means Python's own.
The check stops code that reaches for files, the network or the system by accident. It is no sandbox against an attacker.

This file is part of every hard task's version (tasks.load_folder): a change makes new versions of them.
"""
import ast
import symtable

PYTHON = "3.12"   # what runs the code, as the prompts say it
_WITHOUT = "and without eval, exec or compile"
LIMITS = f"the Python {PYTHON} standard library, without access to files, the network or the operating system, {_WITHOUT}"
LIMITS_WITH_FILES = f"the Python {PYTHON} standard library, without access to the network or other processes, {_WITHOUT}"
ONE_BLOCK = "Put the complete solution in one ```python code block. Do not include tests or example calls in that block."

# The standard library without the modules for files, the network, processes and the system
ALLOW = {"__future__", "abc", "argparse", "array", "ast", "base64", "binascii", "bisect", "calendar", "cmath", "codecs",
         "collections", "colorsys", "contextlib", "contextvars", "copy", "copyreg", "csv", "dataclasses", "datetime", "decimal",
         "difflib", "dis", "doctest", "enum", "errno", "fractions", "functools", "gc", "graphlib", "hashlib", "heapq", "hmac",
         "html", "inspect", "io", "ipaddress", "itertools", "json", "keyword", "locale", "logging", "math", "numbers",
         "opcode", "operator", "pickle", "pprint", "queue", "random", "re", "reprlib", "sched", "secrets", "shlex", "stat",
         "statistics", "string", "stringprep", "struct", "symtable", "sys", "textwrap", "threading", "time", "timeit", "token",
         "tokenize", "traceback", "types", "typing", "unicodedata", "unittest", "urllib.parse", "uuid", "warnings", "weakref",
         "zlib", "zoneinfo"}
BUILTINS = {"open", "eval", "exec", "compile", "__import__", "__builtins__", "breakpoint"}
OPENERS = {"io", "codecs", "tokenize"}   # allowed modules with an open() of their own
ATTRIBUTES = {"__subclasses__", "__globals__", "__builtins__", "__import__", "__loader__", "__spec__"}   # ways round the rules


def rules(files: bool = False) -> str:
    """The rules in the words the model reads. files: the task is about files, so it may use them."""
    return f"Use only {LIMITS_WITH_FILES if files else LIMITS}."


def python_names(code: str) -> set:
    """The names in `code` that mean what Python itself gives them: read somewhere, and not the code's own there."""
    top = symtable.symtable(code, "solution.py", "exec")
    own = {s.get_name() for s in top.get_symbols() if s.is_assigned() or s.is_imported()}
    read, todo = set(), [top]
    while todo:
        t = todo.pop()
        todo += t.get_children()
        read |= {s.get_name() for s in t.get_symbols() if s.is_referenced() and s.is_global()}
        own |= {s.get_name() for s in t.get_symbols() if s.is_declared_global() and s.is_assigned()}
    return read - own


def check(code: str, allow=(), allow_names=(), forbid=()) -> str | None:
    """Why `code` may not run (None: it may). allow: more modules; allow_names: names of BUILTINS it may use; forbid: modules the
    question itself rules out."""
    try:
        tree, used = ast.parse(code), python_names(code)
    except (SyntaxError, ValueError) as e:   # ValueError: a null byte
        return f"syntax error: {e}"
    allowed, banned = ALLOW | set(allow), BUILTINS - set(allow_names)

    def module(name):
        top = name.split(".")[0]
        return top not in forbid and (top in allowed or name in allowed)

    bad = sorted(used & banned)
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            bad += [a.name for a in n.names if not module(a.name)]
        elif isinstance(n, ast.ImportFrom) and n.level == 0:
            bad += [n.module] if not module(n.module) else [a.name for a in n.names if n.module in OPENERS and a.name in banned]
        elif isinstance(n, ast.Attribute):
            own_open = n.attr in banned and isinstance(n.value, ast.Name) and n.value.id in OPENERS
            bad += [n.attr] if n.attr in ATTRIBUTES or own_open else []
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in ATTRIBUTES:   # for getattr
            bad.append(n.value)
    return f"not allowed: {', '.join(dict.fromkeys(bad))}" if bad else None
