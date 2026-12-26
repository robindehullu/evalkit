"""python_tests grader: run the task's tests.py against the model's last ```python block.

Task options:
  tests: tests.py            # defines test_* functions; `from solution import ...`
  allow_imports: [...]       # extra modules beyond the default allow-list
  allow_names: [...]         # names of BANNED_NAMES this task may use (open, for a task about files)
  per_test_s: 5              # each test's own time
  mem_mb: 2048

The model is told what is refused: `answer_format: python_block` ends the prompt with python_rules().

Safety: generated code is checked with an AST import/name allow-list before it runs, then runs in a temp dir
with a scrubbed environment and CPU/memory/file-size limits. Score = fraction of tests passed. A test that hangs or
kills the process fails; the others count.
"""
import ast
import json
import os
import re
import resource
import subprocess
import sys
import tempfile
from pathlib import Path

ALLOW = {"math", "cmath", "itertools", "functools", "collections", "re", "string", "heapq", "bisect", "fractions",
         "decimal", "datetime", "dataclasses", "typing", "json", "statistics", "random", "operator", "copy", "enum",
         "abc", "textwrap", "unicodedata", "array", "numbers", "__future__"}
BANNED_NAMES = {"eval", "exec", "compile", "open", "__import__", "input", "breakpoint", "globals", "vars",
                "getattr", "setattr", "delattr", "memoryview"}
PYTHON = "3.12"   # what sys.executable is, as the prompts say it
BLOCK = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.S)

# Runs the tests not in DONE and writes down each result as it comes. A test Python can't interrupt (one long call in C)
# uses up its processor time, which ends the process: python_tests goes on after it.
HARNESS = r'''
import json, resource, signal, sys
sys.path.insert(0, ".")
DONE, PER_TEST = json.loads(sys.argv[1])
class T(BaseException): pass   # not an Exception: a solution's own `except Exception` must not swallow it
def _alarm(*_): raise T("test timed out")
signal.signal(signal.SIGALRM, _alarm)
HARD = resource.getrlimit(resource.RLIMIT_CPU)[1]
def clock():
    u = resource.getrusage(resource.RUSAGE_SELF)
    resource.setrlimit(resource.RLIMIT_CPU, (min(HARD, int(u.ru_utime + u.ru_stime + PER_TEST) + 3), HARD))
    signal.setitimer(signal.ITIMER_REAL, PER_TEST)
def save(row):
    signal.setitimer(signal.ITIMER_REAL, 0)
    with open("results.jsonl", "a") as f: f.write(json.dumps(row) + "\n")
clock()
try:
    import tests
except BaseException as e:
    save({"import_error": f"{type(e).__name__}: {e}"}); sys.exit(0)
names = sorted(n for n in dir(tests) if n.startswith("test_") and callable(getattr(tests, n)))
save({"names": names})
for n in names:
    if n in DONE: continue
    clock()
    try:
        getattr(tests, n)(); row = [n, True, None]
    except BaseException as e:
        row = [n, False, f"{type(e).__name__}: {str(e)[:200]}"]
    save({"result": row})
'''


def strip_main(code: str) -> str:
    """Drop top-level `if __name__ == "__main__":` blocks: they never run when the tests import solution.py,
    so their imports (doctest, sys, ...) must not fail the allow-list."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code   # check() reports it
    def is_main(n):
        t = getattr(n, "test", None)
        return (isinstance(n, ast.If) and isinstance(t, ast.Compare) and isinstance(t.left, ast.Name)
                and t.left.id == "__name__" and len(t.comparators) == 1
                and isinstance(t.comparators[0], ast.Constant) and t.comparators[0].value == "__main__")
    if not any(is_main(n) for n in tree.body):
        return code
    lines = code.splitlines(keepends=True)
    for n in reversed([n for n in tree.body if is_main(n)]):
        del lines[n.lineno - 1:n.end_lineno]
    return "".join(lines)


def python_rules(gspec) -> str:
    """What check() refuses, in the words the model reads."""
    modules = ", ".join(sorted((ALLOW | set(gspec.get("allow_imports", ()))) - {"__future__"}))
    names = ", ".join(sorted(BANNED_NAMES - set(gspec.get("allow_names", ()))))
    return (f"Use only these modules of the Python {PYTHON} standard library if you need any, except those the question"
            f" forbids: {modules}. The code may not use any of these names: {names}, or attributes that start with two"
            " underscores. Code that breaks these rules is refused and scores nothing. Put the complete solution in one"
            " ```python code block. Do not include tests or example calls in that block.")


def check(code: str, extra_allow=(), extra_names=()) -> str | None:
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return f"syntax error: {e}"
    allow, banned = ALLOW | set(extra_allow), BANNED_NAMES - set(extra_names)
    # getattr(x, "name") with the name written out is x.name, so it is checked as that; any other getattr is refused
    spelled = {id(n.func): n.args[1].value for n in ast.walk(tree)
               if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "getattr"
               and len(n.args) in (2, 3) and not isinstance(n.args[0], ast.Starred)
               and isinstance(n.args[1], ast.Constant) and isinstance(n.args[1].value, str)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            bad = [a.name for a in node.names if a.name.split(".")[0] not in allow]
        elif isinstance(node, ast.ImportFrom):
            bad = [node.module] if (node.module or "").split(".")[0] not in allow else []
        elif id(node) in spelled:
            bad = [spelled[id(node)]] if spelled[id(node)].startswith("__") else []
        elif isinstance(node, ast.Name) and node.id in banned:
            bad = [node.id]
        elif isinstance(node, ast.Attribute) and node.attr.startswith("__") and node.attr not in ("__init__", "__name__"):
            bad = [node.attr]
        else:
            continue
        if bad:
            return f"not allowed: {', '.join(map(str, bad))}"
    return None


def _limits(mem_mb, cpu_s):
    def f():
        resource.setrlimit(resource.RLIMIT_AS, (mem_mb * 2**20, mem_mb * 2**20))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s))
        resource.setrlimit(resource.RLIMIT_FSIZE, (10 * 2**20, 10 * 2**20))
        resource.setrlimit(resource.RLIMIT_NPROC, (256, 256))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        os.setsid()
    return f


def python_tests(sample, tv, gspec):
    blocks = BLOCK.findall(sample["content"] or "")
    if not blocks:
        return 0.0, False, {"error": "no python code block"}
    code = blocks[-1]
    code = strip_main(code)
    why = check(code, gspec.get("allow_imports", ()), gspec.get("allow_names", ()))
    if why:
        return 0.0, False, {"error": f"refused: {why}"}
    files = json.loads(tv["files"])
    tests_src = files.get(gspec.get("tests", "tests.py"))
    if tests_src is None:
        return None, None, {"error": "task has no tests file"}
    per_test = gspec.get("per_test_s", 5)
    names, res = None, []
    with tempfile.TemporaryDirectory(prefix="evalkit-") as d:
        Path(d, "solution.py").write_text(code)
        Path(d, "tests.py").write_text(tests_src)
        Path(d, "harness.py").write_text(HARNESS)
        results = Path(d, "results.jsonl")
        while names is None or len(res) < len(names):
            results.unlink(missing_ok=True)
            timeout = int((per_test + 3) * (2 + len(names or re.findall(r"^def test_", tests_src, re.M)) - len(res))) + 5
            try:
                err = subprocess.run([sys.executable, "-I", "-S", "harness.py", json.dumps([[r[0] for r in res], per_test])],
                                     cwd=d, capture_output=True, text=True, errors="replace", timeout=timeout,
                                     env={"PATH": "/usr/bin:/bin", "PYTHONHASHSEED": "0"},
                                     preexec_fn=_limits(gspec.get("mem_mb", 2048), timeout)).stderr
            except subprocess.TimeoutExpired:
                err = ""
            why = (err.strip().splitlines() or ["it took too long or crashed"])[-1][:200]
            rows = [json.loads(x) for x in results.read_text().splitlines()] if results.exists() else []
            if not rows or "import_error" in rows[0]:
                if names is None:
                    return 0.0, False, rows[0] if rows else {"import_error": f"the process ended: {why}"}
                rows = []   # it could be imported before: this start counts as the next test's
            names = names if names is not None else rows[0]["names"]
            res += [r["result"] for r in rows[1:]]
            if len(res) < len(names):   # the tests run in this order, so the next one ended the process
                res.append([names[len(res)], False, f"the process ended during this test: {why}"])
    passed = sum(1 for _, ok, _ in res if ok)
    return (passed / len(res) if res else 0.0), passed == len(res) > 0, {"tests": res}
