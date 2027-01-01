"""Running code a model wrote, for the harnesses that grade it with hidden tests: the rules it must pass
(evalkit/graders/pyrules.py), limits on time and memory, and one result per test. There is no sandbox of the operating
system: the rules and the limits guard against accidents."""
import ast
import json
import os
import resource
import runpy
import subprocess
from pathlib import Path

from evalkit.graders.pyrules import check


def load(folder: Path) -> dict:
    """The hidden tests of a task folder (cases.py): cases [(name, code)], pre (code before each), case_time (s)."""
    made = runpy.run_path(str(folder / "cases.py"))
    return {"cases": made["CASES"], "pre": made["PRE"], "case_time": made.get("CASE_TIME", 10)}


def _limits(cpu):
    def f():
        resource.setrlimit(resource.RLIMIT_AS, (3 << 30, 3 << 30))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        resource.setrlimit(resource.RLIMIT_FSIZE, (1 << 20, 1 << 20))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    return f


def python(script, cwd, timeout=100) -> tuple[str, str]:
    """(stdout, stderr) of a script run in the folder `cwd`."""
    try:
        r = subprocess.run(["/usr/bin/python3", script], capture_output=True, text=True, errors="replace",
                           timeout=timeout, cwd=cwd, env={"PATH": "/usr/bin", "PYTHONDONTWRITEBYTECODE": "1"},
                           preexec_fn=_limits(timeout), stdin=subprocess.DEVNULL)
        return r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return "", "timed out"


def imported(code) -> set[str]:
    """The top-level names of the modules `code` imports; none when it does not parse (check says so)."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return set()
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out |= {x.name.split(".")[0] for x in n.names}
        elif isinstance(n, ast.ImportFrom) and n.level == 0:
            out.add((n.module or "").split(".")[0])
    return out


def own_files(d) -> list[str]:
    return [f for f in os.listdir(d) if f.endswith(".py") and not f.startswith("_hidden")]


def loaded(d, roots) -> set[str]:
    """The project's files that Python loads for the modules `roots`: they and what they import."""
    have, todo, seen = {f[:-3] for f in own_files(d)}, set(roots), set()
    while todo & have - seen:
        m = (todo & have - seen).pop()
        seen.add(m)
        todo |= imported(Path(d, m + ".py").read_text())
    return {m + ".py" for m in seen}


def keep_graded(d, tests: dict):
    """Delete the Python files the hidden tests never load (the model's own tests and scratch files), so they can't
    get a solution refused."""
    code = [tests["pre"]] + [c for _, c in tests["cases"]]
    keep = loaded(d, set().union(*map(imported, code)))
    for f in own_files(d):
        if f not in keep:
            os.remove(os.path.join(d, f))


def refused(d, forbid=(), files=None) -> str | None:
    """Why the code in `d` may not run (None: it may). files: only these, when nothing else will be loaded."""
    local = {f[:-3] for f in own_files(d)}
    for f in sorted(own_files(d) if files is None else files):
        why = check(Path(d, f).read_text(), allow=local, forbid=forbid)
        if why:
            return f"{f}: {why}"
    return None


# Runs the cases from START on, each with CASE_TIME seconds of its own, and writes each result down as it comes. A case
# Python can't interrupt (one long call in C) uses up its processor time, which ends the process: run() goes on after it.
SCRIPT = r'''
import json, resource, signal
class _T(BaseException): pass   # not an Exception: a solution's own `except Exception` must not swallow it
def _a(*_): raise _T("case timed out")
signal.signal(signal.SIGALRM, _a)
CASES = %s
PRE = %s
CASE_TIME = %d
START = %d
_HARD = resource.getrlimit(resource.RLIMIT_CPU)[1]
for name, code in CASES[START:]:
    _u = resource.getrusage(resource.RUSAGE_SELF)
    resource.setrlimit(resource.RLIMIT_CPU, (min(_HARD, int(_u.ru_utime + _u.ru_stime) + CASE_TIME + 3), _HARD))
    signal.alarm(CASE_TIME)
    try:
        ns = {}
        exec(PRE + "\n" + code, ns)
        row = [name, True, ""]
    except BaseException as e:
        row = [name, False, type(e).__name__ + ": " + str(e)[:120]]
    finally:
        signal.alarm(0)
    with open("_results.jsonl", "a") as f: f.write(json.dumps(row) + "\n")
'''


def run(d, tests: dict) -> list:
    """[name, passed, message] of every hidden test. A test that hangs or kills the process fails; the others count."""
    cases, t, out = tests["cases"], tests["case_time"], []
    results = Path(d, "_results.jsonl")
    while len(out) < len(cases):
        results.unlink(missing_ok=True)
        Path(d, "_hidden.py").write_text(SCRIPT % (repr(cases), repr(tests["pre"]), t, len(out)))
        _, err = python("_hidden.py", d, timeout=(t + 3) * (len(cases) - len(out)) + 15)
        if results.exists():
            out += [json.loads(line) for line in results.read_text().splitlines()]
        if len(out) < len(cases):
            why = (err.strip().splitlines() or ["it took too long or crashed"])[-1]
            out.append([cases[len(out)][0], False, "the process ended during this case: " + why[:120]])
    return out


def grade(d, tests: dict, forbid=()) -> tuple[list, str]:
    """(results, why it was refused or "") of the code in `d`."""
    why = refused(d, forbid)
    if why:
        return [[name, False, "refused"] for name, _ in tests["cases"]], why
    return run(d, tests), ""
