"""python_tests grader: run the task's tests.py against the model's last ```python block.

Task options:
  tests: tests.py            # defines test_* functions; `from solution import ...`
  allow_imports: [...]       # more modules than pyrules.ALLOW
  allow_names: [...]         # names of pyrules.BUILTINS this task may use (open, for a task about files)
  forbid_imports: [...]      # modules the question itself rules out
  per_test_s: 5              # each test's own time
  mem_mb: 2048

What is refused, and how the prompt says it: pyrules.py. `answer_format: python_block` ends the prompt with it.

Safety: generated code is checked before it runs (pyrules.check), then runs in a temp dir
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

from .pyrules import check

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
    why = check(code, gspec.get("allow_imports", ()), gspec.get("allow_names", ()), gspec.get("forbid_imports", ()))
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
                                     cwd=d, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=timeout,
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
