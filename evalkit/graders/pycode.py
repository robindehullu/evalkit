"""python_tests grader: run the task's tests.py against the model's last ```python block.

Task options:
  tests: tests.py            # defines test_* functions; `from solution import ...`
  allow_imports: [...]       # extra modules beyond the default allow-list
  timeout_s: 20              # whole test run
  mem_mb: 2048

Safety: generated code is checked with an AST import/name allow-list before it runs, then runs in a temp dir
with a scrubbed environment and CPU/memory/file-size limits. Score = fraction of tests passed.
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
BLOCK = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.S)

HARNESS = r'''
import json, signal, sys
sys.path.insert(0, ".")
res = []
class T(Exception): pass
def _alarm(*_): raise T("test timed out")
signal.signal(signal.SIGALRM, _alarm)
try:
    import tests
except Exception as e:
    print(json.dumps({"import_error": f"{type(e).__name__}: {e}"})); sys.exit(0)
names = sorted(n for n in dir(tests) if n.startswith("test_") and callable(getattr(tests, n)))
for n in names:
    signal.alarm(PER_TEST)
    try:
        getattr(tests, n)(); res.append([n, True, None])
    except BaseException as e:
        res.append([n, False, f"{type(e).__name__}: {str(e)[:200]}"])
    finally:
        signal.alarm(0)
print(json.dumps({"results": res}))
'''


def check(code: str, extra_allow=()) -> str | None:
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return f"syntax error: {e}"
    allow = ALLOW | set(extra_allow)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            bad = [a.name for a in node.names if a.name.split(".")[0] not in allow]
        elif isinstance(node, ast.ImportFrom):
            bad = [node.module] if (node.module or "").split(".")[0] not in allow else []
        elif isinstance(node, ast.Name) and node.id in BANNED_NAMES:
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
        os.setsid()
    return f


def python_tests(sample, tv, gspec, golden):
    blocks = BLOCK.findall(sample["content"] or "")
    if not blocks:
        return 0.0, False, {"error": "no python code block"}
    code = blocks[-1]
    why = check(code, gspec.get("allow_imports", ()))
    if why:
        return 0.0, False, {"error": f"refused: {why}"}
    files = json.loads(tv["files"])
    tests_src = files.get(gspec.get("tests", "tests.py"))
    if tests_src is None:
        return None, None, {"error": "task has no tests file"}
    timeout = gspec.get("timeout_s", 20)
    with tempfile.TemporaryDirectory(prefix="evalkit-") as d:
        Path(d, "solution.py").write_text(code)
        Path(d, "tests.py").write_text(tests_src)
        Path(d, "harness.py").write_text(HARNESS.replace("PER_TEST", str(gspec.get("per_test_s", 5))))
        try:
            r = subprocess.run([sys.executable, "-I", "-S", "harness.py"], cwd=d, capture_output=True, text=True,
                               timeout=timeout, env={"PATH": "/usr/bin:/bin", "PYTHONHASHSEED": "0"},
                               preexec_fn=_limits(gspec.get("mem_mb", 2048), timeout))
        except subprocess.TimeoutExpired:
            return 0.0, False, {"error": "timeout"}
    try:
        out = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return 0.0, False, {"error": "harness crashed", "stderr": r.stderr[-500:]}
    if "import_error" in out:
        return 0.0, False, out
    res = out["results"]
    passed = sum(1 for _, ok, _ in res if ok)
    return (passed / len(res) if res else 0.0), passed == len(res) > 0, {"tests": res}
