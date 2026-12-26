#!/usr/bin/env python3
"""Round 2, harder head-to-head. Modes: selftest | smoke MODEL | run [models] | report [start]
Agent tasks use real tools in a scratch workspace; hidden tests give partial credit.
Model-written code must pass an allow-list and runs with time and memory limits (no OS sandbox available)."""
import ast, json, os, random, re, resource, shutil, subprocess, sys, tempfile, time, urllib.request

HOME = os.path.expanduser("~/bench/llm-eval")
RES = f"{HOME}/round2.jsonl"
URL = "http://localhost:8080/v1/chat/completions"
MODELS = ["gemma-4-26b", "nemotron-3.5-bolt", "qwen3.8-27b"]
REPS = 2
MAX_TOKENS = 32768          # per model reply
AGENT_TOKENS = 120000       # per agent run, across all turns
AGENT_TURNS = 40
AGENT_WALL = 1800           # seconds per agent run
ALLOWED = {"heapq","collections","re","typing","functools","itertools","math","dataclasses","string","bisect","operator","enum","__future__","abc","decimal","datetime","json","difflib","copy","html","fractions","textwrap","numbers","types","contextlib","unicodedata","sys"}
BANNED_NAMES = {"open","eval","exec","compile","__import__","globals","locals","vars","getattr","setattr","delattr","input","breakpoint","memoryview","__builtins__"}
BANNED_ATTRS = {"__class__","__subclasses__","__globals__","__builtins__","__bases__","__mro__","__code__","__getattribute__","__import__","__loader__","__spec__"}

# What the prompts say about the two rules above
MODULES = ", ".join(sorted(ALLOWED - {"__future__"}))
REFUSED = "other modules (such as os and subprocess), files, or any of these names: " + ", ".join(sorted(BANNED_NAMES | BANNED_ATTRS))

def guard(code, local=(), extra_ban=()):
    try: tree = ast.parse(code)
    except SyntaxError as e: return f"syntax error: {e}"
    ok = (ALLOWED - set(extra_ban)) | set(local)
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for x in n.names:
                if x.name.split(".")[0] not in ok: return f"import {x.name} is not allowed"
        elif isinstance(n, ast.ImportFrom):
            if n.level == 0 and (n.module or "").split(".")[0] not in ok: return f"import from {n.module} is not allowed"
        elif isinstance(n, ast.Name) and n.id in BANNED_NAMES: return f"{n.id} is not allowed"
        elif isinstance(n, ast.Attribute) and n.attr in BANNED_ATTRS: return f"{n.attr} is not allowed"
    return None

def limits(cpu):
    def f():
        resource.setrlimit(resource.RLIMIT_AS, (3 << 30, 3 << 30))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        resource.setrlimit(resource.RLIMIT_FSIZE, (1 << 20, 1 << 20))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    return f

def py(script, cwd, timeout=100):
    try:
        r = subprocess.run(["/usr/bin/python3", script], capture_output=True, text=True, errors="replace", timeout=timeout, cwd=cwd, env={"PATH": "/usr/bin", "PYTHONDONTWRITEBYTECODE": "1"}, preexec_fn=limits(timeout), stdin=subprocess.DEVNULL)
        return r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return "", "timed out"

def imported(code):
    """The top-level names of the modules `code` imports; none when it does not parse (guard says so)."""
    try: tree = ast.parse(code)
    except SyntaxError: return set()
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import): out |= {x.name.split(".")[0] for x in n.names}
        elif isinstance(n, ast.ImportFrom) and n.level == 0: out.add((n.module or "").split(".")[0])
    return out

def own_files(d):
    return [f for f in os.listdir(d) if f.endswith(".py") and not f.startswith("_hidden")]

def loaded(d, roots):
    """The project's files that Python loads for the modules `roots`: they and what they import."""
    have, todo, seen = {f[:-3] for f in own_files(d)}, set(roots), set()
    while todo & have - seen:
        m = (todo & have - seen).pop(); seen.add(m)
        with open(os.path.join(d, m + ".py")) as f: todo |= imported(f.read())
    return {m + ".py" for m in seen}

def keep_graded(d, task):
    """Delete the Python files the hidden tests never load (the model's own tests and scratch files), so they can't
    get a solution refused."""
    code = [task.get("pre", "")] + [c for _, c in task["cases"]]
    keep = loaded(d, set().union(*map(imported, code)))
    for f in own_files(d):
        if f not in keep: os.remove(os.path.join(d, f))

def guard_all(d, extra_ban=(), files=None):
    """Why the code in `d` may not run (None: it may). files: only these, when nothing else will be loaded."""
    local = {f[:-3] for f in own_files(d)}
    for f in sorted(own_files(d) if files is None else files):
        with open(os.path.join(d, f)) as fh:
            g = guard(fh.read(), local, extra_ban)
        if g: return f"{f}: {g}"
    return None

# Runs the cases from START on, each with CASE_TIME seconds of its own, and writes each result down as it comes. A case
# Python can't interrupt (one long call in C) uses up its processor time, which ends the process: hidden() goes on after it.
HARNESS = r'''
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

def hidden(d, task):
    """[name, passed, message] of every hidden test. A test that hangs or kills the process fails; the others count."""
    cases, t, out = task["cases"], task.get("case_time", 10), []
    results = os.path.join(d, "_results.jsonl")
    while len(out) < len(cases):
        if os.path.exists(results): os.remove(results)
        with open(os.path.join(d, "_hidden.py"), "w") as f:
            f.write(HARNESS % (repr(cases), repr(task.get("pre", "")), t, len(out)))
        _, se = py("_hidden.py", d, timeout=(t + 3) * (len(cases) - len(out)) + 15)
        if os.path.exists(results):
            with open(results) as f: out += [json.loads(l) for l in f]
        if len(out) < len(cases):
            why = (se.strip().splitlines() or ["it took too long or crashed"])[-1]
            out.append([cases[len(out)][0], False, "the process ended during this case: " + why[:120]])
    return out


# ================= agent tasks ==================
INV = {
"pricing.py": '''from decimal import Decimal, ROUND_HALF_UP, ROUND_DOWN

def line_total(unit_price, qty, discount_pct=0):
    """Price for one order line, rounded half up to cents. The discount applies before rounding."""
    gross = unit_price * qty
    rounded = gross.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return rounded * (1 - Decimal(discount_pct) / 100)

def tax(amount, rate_pct):
    """Tax on an amount, rounded half up to cents."""
    return (amount * Decimal(rate_pct) / 100).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
''',
"stock.py": '''class OutOfStock(Exception):
    pass

class Stock:
    def __init__(self, levels):
        self.levels = dict(levels)
        self.reserved = {}

    def available(self, sku):
        return self.levels.get(sku, 0) - self.reserved.get(sku, 0)

    def reserve(self, sku, qty):
        if qty <= 0:
            raise ValueError("qty must be positive")
        if self.available(sku) < qty:
            raise OutOfStock(sku)
        self.reserved[sku] = self.reserved.get(sku, 0) + qty

    def release(self, sku, qty):
        self.reserved[sku] -= qty

    def commit(self, sku, qty):
        """Ship reserved goods: they leave both the reservation and the stock level."""
        self.levels[sku] -= qty
''',
"orders.py": '''from dataclasses import dataclass
from decimal import Decimal
from pricing import line_total, tax
from stock import OutOfStock

@dataclass
class Order:
    lines: list
    subtotal: Decimal
    tax: Decimal
    total: Decimal

def place_order(stock, lines, tax_rate):
    """lines: list of (sku, unit_price, qty, discount_pct). Reserves everything or nothing."""
    for sku, price, qty, disc in lines:
        stock.reserve(sku, qty)
    subtotal = sum((line_total(p, q, d) for _, p, q, d in lines), Decimal("0"))
    t = tax(subtotal, tax_rate)
    return Order(lines, subtotal, t, subtotal + t)

def fulfil(stock, order):
    for sku, _, qty, _ in order.lines:
        stock.commit(sku, qty)

def cancel(stock, order):
    for sku, _, qty, _ in order.lines:
        stock.commit(sku, qty)
''',
"tests_visible.py": '''from decimal import Decimal as D
from pricing import line_total, tax
assert line_total(D("9.99"), 3) == D("29.97")
assert line_total(D("10.00"), 1, 15) == D("8.50")
assert tax(D("10.05"), 10) == D("1.01")
print("visible tests passed")
''',
}
INV_FIX = {
"pricing.py": '''from decimal import Decimal, ROUND_HALF_UP
def line_total(unit_price, qty, discount_pct=0):
    return (unit_price * qty * (1 - Decimal(discount_pct) / 100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
def tax(amount, rate_pct):
    return (amount * Decimal(rate_pct) / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
''',
"stock.py": INV["stock.py"].replace('        self.levels[sku] -= qty\n', '        self.reserved[sku] -= qty\n        self.levels[sku] -= qty\n'),
"orders.py": INV["orders.py"].replace('''    for sku, price, qty, disc in lines:
        stock.reserve(sku, qty)
''','''    done = []
    try:
        for sku, price, qty, disc in lines:
            stock.reserve(sku, qty)
            done.append((sku, qty))
    except Exception:
        for sku, qty in done:
            stock.release(sku, qty)
        raise
''').replace('''def cancel(stock, order):
    for sku, _, qty, _ in order.lines:
        stock.commit(sku, qty)''','''def cancel(stock, order):
    for sku, _, qty, _ in order.lines:
        stock.release(sku, qty)'''),
}
INV_PRE = "from decimal import Decimal as D\nfrom pricing import line_total, tax\nfrom stock import Stock, OutOfStock\nfrom orders import place_order, fulfil, cancel\n"
INV_CASES = [
 ("discount before rounding", 'assert line_total(D("0.99"), 1, 50) == D("0.50")'),
 ("result is cents", 'assert line_total(D("3.33"), 3, 10) == D("8.99")\nassert line_total(D("3.33"), 3, 10).as_tuple().exponent == -2'),
 ("tax half up", 'assert tax(D("10.05"), 10) == D("1.01")\nassert tax(D("0.05"), 10) == D("0.01")'),
 ("order totals", 's=Stock({"a":5,"b":5});o=place_order(s,[("a",D("0.99"),1,50),("b",D("10.00"),2,0)],10)\nassert o.subtotal==D("20.50");assert o.tax==D("2.05");assert o.total==D("22.55")'),
 ("rollback on failure", 's=Stock({"a":5,"b":1})\ntry:\n    place_order(s,[("a",D("1"),2,0),("b",D("1"),2,0)],0)\n    raise AssertionError("should raise")\nexcept OutOfStock: pass\nassert s.available("a")==5;assert s.available("b")==1'),
 ("rollback with several lines", 's=Stock({"a":5,"b":5,"c":0})\ntry:\n    place_order(s,[("a",D("1"),1,0),("b",D("1"),1,0),("c",D("1"),1,0)],0)\nexcept OutOfStock: pass\nassert s.available("a")==5;assert s.available("b")==5'),
 ("commit clears reservation", 's=Stock({"a":5});o=place_order(s,[("a",D("1"),2,0)],0);fulfil(s,o)\nassert s.levels["a"]==3;assert s.available("a")==3'),
 ("no drift after many orders", 's=Stock({"a":10})\nfor _ in range(5):\n    fulfil(s,place_order(s,[("a",D("1"),2,0)],0))\nassert s.available("a")==0'),
 ("cancel returns stock", 's=Stock({"a":5});o=place_order(s,[("a",D("1"),2,0)],0);cancel(s,o)\nassert s.available("a")==5;assert s.levels["a"]==5'),
 ("cannot oversell after commit", 's=Stock({"a":2});fulfil(s,place_order(s,[("a",D("1"),2,0)],0))\ntry:\n    s.reserve("a",1)\n    raise AssertionError("should raise")\nexcept OutOfStock: pass'),
]

QE = {
"tokenizer.py": '''import re
TOKEN = re.compile(r"\\s*(?:(\\d+)|'([^']*)'|([A-Za-z_][A-Za-z_0-9]*)|(>=|<=|!=|=|>|<|,|\\(|\\)|\\*))")
KEYWORDS = {"SELECT","FROM","WHERE","AND","OR","ORDER","BY","ASC","DESC","LIMIT","NOT"}

def tokenize(s):
    pos, out = 0, []
    s = s.rstrip()
    while pos < len(s):
        m = TOKEN.match(s, pos)
        if not m:
            raise SyntaxError(f"bad input at {pos}")
        pos = m.end()
        num, text, word, op = m.groups()
        if num is not None: out.append(("NUM", int(num)))
        elif text is not None: out.append(("STR", text))
        elif word is not None:
            if word.upper() in KEYWORDS: out.append(("KW", word.upper()))
            else: out.append(("ID", word))
        else: out.append(("OP", op))
    return out
''',
"parser.py": '''from tokenizer import tokenize

class P:
    def __init__(self, toks):
        self.t, self.i = toks, 0
    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)
    def next(self):
        tok = self.peek(); self.i += 1; return tok
    def expect(self, kind, val=None):
        k, v = self.next()
        if k != kind or (val is not None and v != val):
            raise SyntaxError(f"expected {val or kind}, got {v}")
        return v

def parse(s):
    p = P(tokenize(s))
    p.expect("KW", "SELECT")
    cols = []
    if p.peek() == ("OP", "*"):
        p.next(); cols = None
    else:
        cols.append(p.expect("ID"))
        while p.peek() == ("OP", ","):
            p.next(); cols.append(p.expect("ID"))
    p.expect("KW", "FROM")
    table = p.expect("ID")
    where = None
    if p.peek() == ("KW", "WHERE"):
        p.next(); where = parse_where(p)
    if p.peek()[0] is not None:
        raise SyntaxError(f"unexpected {p.peek()[1]}")
    return {"cols": cols, "table": table, "where": where}

def parse_where(p):
    # Conditions combined left to right.
    left = parse_cmp(p)
    while p.peek() in (("KW", "AND"), ("KW", "OR")):
        op = p.next()[1]
        left = (op, left, parse_cmp(p))
    return left

def parse_cmp(p):
    col = p.expect("ID")
    op = p.expect("OP")
    k, v = p.next()
    if k not in ("NUM", "STR"):
        raise SyntaxError("expected a value")
    return ("CMP", col, op, v)
''',
"executor.py": '''from parser import parse
OPS = {"=": lambda a, b: a == b, "!=": lambda a, b: a != b, ">": lambda a, b: a > b, "<": lambda a, b: a < b, ">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b}

def test(node, row):
    if node[0] == "AND": return test(node[1], row) and test(node[2], row)
    if node[0] == "OR": return test(node[1], row) or test(node[2], row)
    _, col, op, val = node
    return col in row and OPS[op](row[col], val)

def run(q, tables):
    """Run a query against tables, a dict of table name to list of row dicts. Returns a list of dicts."""
    a = parse(q)
    rows = [r for r in tables[a["table"]] if a["where"] is None or test(a["where"], r)]
    if a["cols"] is None:
        return [dict(r) for r in rows]
    return [{c: r.get(c) for c in a["cols"]} for r in rows]
''',
"tests_visible.py": '''from executor import run
T = {"t": [{"a": 1, "b": "x"}, {"a": 2, "b": "y"}, {"a": 3, "b": "x"}]}
assert run("SELECT a FROM t WHERE b = 'x'", T) == [{"a": 1}, {"a": 3}]
assert run("SELECT * FROM t WHERE a > 2", T) == [{"a": 3, "b": "x"}]
assert run("SELECT a FROM t ORDER BY a DESC LIMIT 1", T) == [{"a": 3}]
print("visible tests passed")
''',
}
QE_FIX = {
"parser.py": QE["parser.py"].replace('''    if p.peek()[0] is not None:
        raise SyntaxError''','''    a = {"cols": cols, "table": table, "where": where, "order": [], "limit": None}
    if p.peek() == ("KW", "ORDER"):
        p.next(); p.expect("KW", "BY")
        while True:
            c = p.expect("ID"); d = False
            if p.peek() in (("KW","ASC"),("KW","DESC")): d = p.next()[1] == "DESC"
            a["order"].append((c, d))
            if p.peek() == ("OP", ","): p.next()
            else: break
    if p.peek() == ("KW", "LIMIT"):
        p.next(); a["limit"] = p.expect("NUM")
    if p.peek()[0] is not None:
        raise SyntaxError''').replace('''    return {"cols": cols, "table": table, "where": where}
''','''    return a
''').replace('''    # Conditions combined left to right.
    left = parse_cmp(p)
    while p.peek() in (("KW", "AND"), ("KW", "OR")):
        op = p.next()[1]
        left = (op, left, parse_cmp(p))
    return left
''','''    left = parse_and(p)
    while p.peek() == ("KW", "OR"):
        p.next(); left = ("OR", left, parse_and(p))
    return left

def parse_and(p):
    left = parse_not(p)
    while p.peek() == ("KW", "AND"):
        p.next(); left = ("AND", left, parse_not(p))
    return left

def parse_not(p):
    if p.peek() == ("KW", "NOT"):
        p.next(); return ("NOT", parse_not(p))
    if p.peek() == ("OP", "("):
        p.next(); x = parse_where(p); p.expect("OP", ")"); return x
    return parse_cmp(p)
'''),
"executor.py": QE["executor.py"].replace('''    _, col, op, val = node
''','''    if node[0] == "NOT": return not test(node[1], row)
    _, col, op, val = node
''').replace('''    if a["cols"] is None:
''','''    for c, d in reversed(a["order"]):
        have = [r for r in rows if c in r]; miss = [r for r in rows if c not in r]
        have.sort(key=lambda r: r[c], reverse=d)
        rows = have + miss
    if a["limit"] is not None:
        rows = rows[:a["limit"]]
    if a["cols"] is None:
'''),
}
QE_PRE = 'from executor import run\nT = {"t":[{"a":1,"b":"x","c":5},{"a":2,"b":"y","c":5},{"a":3,"b":"x","c":1},{"a":4,"b":"z"}]}\ndef ids(r): return [x["a"] for x in r]\n'
QE_CASES = [
 ("basic still works", 'assert ids(run("SELECT a FROM t WHERE b = \'x\'",T))==[1,3]'),
 ("AND binds tighter than OR", 'assert ids(run("SELECT a FROM t WHERE b = \'z\' OR b = \'x\' AND a > 1",T))==[3,4]'),
 ("OR then AND chain", 'assert ids(run("SELECT a FROM t WHERE a = 1 AND b = \'x\' OR a = 2 AND b = \'q\' OR a = 4",T))==[1,4]'),
 ("parentheses", 'assert ids(run("SELECT a FROM t WHERE (b = \'z\' OR b = \'x\') AND a > 1",T))==[3,4]'),
 ("nested parentheses", 'assert ids(run("SELECT a FROM t WHERE ((a = 1) OR (a = 2 AND (b = \'y\'))) AND c = 5",T))==[1,2]'),
 ("NOT", 'assert ids(run("SELECT a FROM t WHERE NOT b = \'x\'",T))==[2,4]'),
 ("NOT with parentheses", 'assert ids(run("SELECT a FROM t WHERE NOT (b = \'x\' OR a = 2)",T))==[4]'),
 ("ORDER BY default ascending", 'assert ids(run("SELECT a FROM t WHERE c > 0 ORDER BY c",T))==[3,1,2]'),
 ("ORDER BY DESC", 'assert ids(run("SELECT a FROM t ORDER BY a DESC",T))==[4,3,2,1]'),
 ("ORDER BY several columns", 'assert ids(run("SELECT a FROM t WHERE c > 0 ORDER BY c DESC, a DESC",T))==[2,1,3]'),
 ("ORDER BY puts missing last", 'assert ids(run("SELECT a FROM t ORDER BY c",T))==[3,1,2,4]'),
 ("ORDER BY column not selected", 'assert run("SELECT b FROM t WHERE c > 0 ORDER BY a DESC",T)==[{"b":"x"},{"b":"y"},{"b":"x"}]'),
 ("LIMIT", 'assert ids(run("SELECT a FROM t LIMIT 2",T))==[1,2]'),
 ("LIMIT after ORDER", 'assert ids(run("SELECT a FROM t ORDER BY a DESC LIMIT 2",T))==[4,3]'),
 ("syntax error raised", 'try:\n    run("SELECT a FROM t ORDER a",T)\n    raise AssertionError("should raise")\nexcept SyntaxError: pass'),
]

CACHE = {
"cache.py": '''from collections import OrderedDict

class LRUCache:
    """Least recently used cache with hit and miss counters."""
    def __init__(self, capacity):
        self.capacity = capacity
        self.data = OrderedDict()
        self.hits = 0
        self.misses = 0

    def get(self, key, default=None):
        if key in self.data:
            self.data.move_to_end(key)
            self.hits += 1
            return self.data[key]
        self.misses += 1
        return default

    def put(self, key, value):
        if key in self.data:
            self.data.move_to_end(key)
        elif len(self.data) >= self.capacity:
            self.data.popitem(last=False)
        self.data[key] = value

    def __len__(self):
        return len(self.data)
''',
"tests_visible.py": '''from cache import LRUCache, LFUCache, TTLCache, memoize
c = LRUCache(2); c.put("a", 1); c.put("b", 2); c.get("a"); c.put("c", 3)
assert c.get("b") is None and c.get("a") == 1
assert c.stats() == {"hits": 2, "misses": 1, "evictions": 1, "size": 2}
f = LFUCache(2); f.put("a", 1); f.put("b", 2); f.get("a"); f.put("c", 3)
assert f.get("b") is None and f.get("a") == 1
print("visible tests passed")
''',
}
CACHE_FIX = {"cache.py": '''from collections import OrderedDict
class _Sentinel: pass
_M = _Sentinel()
class BaseCache:
    def __init__(self, capacity):
        if capacity <= 0: raise ValueError("capacity must be positive")
        self.capacity = capacity; self.hits = 0; self.misses = 0; self.evictions = 0
    def stats(self):
        return {"hits": self.hits, "misses": self.misses, "evictions": self.evictions, "size": len(self)}
class LRUCache(BaseCache):
    def __init__(self, capacity):
        super().__init__(capacity); self.data = OrderedDict()
    def get(self, key, default=None):
        if key in self.data:
            self.data.move_to_end(key); self.hits += 1; return self.data[key]
        self.misses += 1; return default
    def put(self, key, value):
        if key in self.data: self.data.move_to_end(key)
        elif len(self.data) >= self.capacity:
            self.data.popitem(last=False); self.evictions += 1
        self.data[key] = value
    def __len__(self): return len(self.data)
class LFUCache(BaseCache):
    def __init__(self, capacity):
        super().__init__(capacity); self.data = OrderedDict(); self.f = {}
    def get(self, key, default=None):
        if key in self.data:
            self.f[key] += 1; self.data.move_to_end(key); self.hits += 1; return self.data[key]
        self.misses += 1; return default
    def put(self, key, value):
        if key in self.data:
            self.f[key] += 1; self.data.move_to_end(key)
        else:
            if len(self.data) >= self.capacity:
                k = min(self.data, key=lambda x: self.f[x])
                del self.data[k]; del self.f[k]; self.evictions += 1
            self.f[key] = 1
        self.data[key] = value
    def __len__(self): return len(self.data)
class TTLCache(LRUCache):
    def __init__(self, capacity, ttl, clock):
        super().__init__(capacity); self.ttl = ttl; self.clock = clock
    def _purge(self):
        now = self.clock()
        for k in [k for k, (v, e) in self.data.items() if now >= e]: del self.data[k]
    def get(self, key, default=None):
        self._purge()
        r = super().get(key, _M)
        return default if r is _M else r[0]
    def put(self, key, value):
        self._purge(); super().put(key, (value, self.clock() + self.ttl))
    def __len__(self):
        self._purge(); return len(self.data)
def memoize(cache):
    def deco(fn):
        def w(*a, **k):
            key = (a, tuple(sorted(k.items())))
            r = cache.get(key, _M)
            if r is _M:
                r = fn(*a, **k); cache.put(key, r)
            return r
        w.__name__ = fn.__name__; w.cache = cache
        return w
    return deco
'''}
CACHE_PRE = "from cache import LRUCache, LFUCache, TTLCache, memoize\nclass Clk:\n    t=0\n    def __call__(self): return self.t\n"
CACHE_CASES = [
 ("LRU behaviour kept", 'c=LRUCache(2);c.put("a",1);c.put("b",2);c.get("a");c.put("c",3)\nassert c.get("b") is None;assert c.get("a")==1;assert len(c)==2'),
 ("LRU stats", 'c=LRUCache(1);c.put("a",1);c.put("b",2);c.get("b");c.get("a")\nassert c.stats()=={"hits":1,"misses":1,"evictions":1,"size":1}'),
 ("update is not an eviction", 'c=LRUCache(1);c.put("a",1);c.put("a",2)\nassert c.get("a")==2;assert c.stats()["evictions"]==0'),
 ("zero capacity rejected", 'for K in (LRUCache,LFUCache):\n    try:\n        K(0)\n        raise AssertionError("should raise")\n    except ValueError: pass'),
 ("LFU evicts least frequent", 'f=LFUCache(2);f.put("a",1);f.put("b",2);f.get("a");f.get("a");f.get("b");f.put("c",3)\nassert f.get("b") is None;assert f.get("a")==1;assert f.get("c")==3'),
 ("LFU tie evicts least recent", 'f=LFUCache(2);f.put("a",1);f.put("b",2);f.get("a");f.get("b");f.put("c",3)\nassert f.get("a") is None;assert f.get("b")==2'),
 ("LFU put counts as use", 'f=LFUCache(2);f.put("a",1);f.put("a",2);f.put("b",3);f.put("c",4)\nassert f.get("a")==2;assert f.get("b") is None'),
 ("LFU new key can be evicted next", 'f=LFUCache(2);f.put("a",1);f.get("a");f.put("b",2);f.put("c",3);f.put("d",4)\nassert f.get("a")==1;assert f.get("c") is None;assert f.get("d")==4'),
 ("LFU stats", 'f=LFUCache(1);f.put("a",1);f.put("b",2);f.get("a");f.get("b")\nassert f.stats()=={"hits":1,"misses":1,"evictions":1,"size":1}'),
 ("TTL expires at the boundary", 'k=Clk();c=TTLCache(2,10,k);c.put("a",1);k.t=9\nassert c.get("a")==1;k.t=10\nassert c.get("a") is None'),
 ("TTL get does not extend", 'k=Clk();c=TTLCache(2,10,k);c.put("a",1);k.t=9;c.get("a");k.t=11\nassert c.get("a") is None'),
 ("TTL expired not counted in size", 'k=Clk();c=TTLCache(2,5,k);c.put("a",1);k.t=3;c.put("b",2);k.t=6\nassert len(c)==1'),
 ("TTL expired miss is counted", 'k=Clk();c=TTLCache(2,5,k);c.put("a",1);k.t=6;c.get("a")\nassert c.stats()["misses"]==1;assert c.stats()["hits"]==0'),
 ("memoize caches", 'n=[]\n@memoize(LRUCache(4))\ndef f(x):\n    n.append(x);return x*2\nassert f(2)==4;assert f(2)==4;assert len(n)==1'),
 ("memoize kwargs and order", 'n=[]\n@memoize(LRUCache(4))\ndef f(a,b=0):\n    n.append(1);return a+b\nassert f(1,b=2)==3;assert f(1,b=2)==3;assert len(n)==1'),
 ("memoize caches None", 'n=[]\n@memoize(LRUCache(4))\ndef f():\n    n.append(1);return None\nf();f()\nassert len(n)==1'),
 ("memoize keeps name", '@memoize(LRUCache(1))\ndef hello(): return 1\nassert hello.__name__=="hello"'),
]

TPL = {
"template.py": '''import re
TOKEN = re.compile(r"(\\{\\{.*?\\}\\}|\\{%.*?%\\})")

def render(tpl, ctx):
    """Render a template. Supports {{ var }}, {% if x %}...{% endif %} and {% for x in items %}...{% endfor %}."""
    parts = TOKEN.split(tpl)
    out, _ = _block(parts, 0, ctx, None)
    return "".join(out)

def _block(parts, i, ctx, stop):
    out = []
    while i < len(parts):
        p = parts[i]
        if p.startswith("{{"):
            out.append(str(ctx.get(p[2:-2].strip(), "")))
            i += 1
        elif p.startswith("{%"):
            words = p[2:-2].split()
            if words[0] == stop:
                return out, i + 1
            if words[0] == "if":
                body, i = _block(parts, i + 1, ctx, "endif")
                if ctx.get(words[1]):
                    out += body
            elif words[0] == "for":
                start = i + 1
                _, i = _block(parts, start, ctx, "endfor")
                for item in ctx.get(words[3], []):
                    ctx[words[1]] = item
                    body, _ = _block(parts, start, ctx, "endfor")
                    out += body
            else:
                raise SyntaxError(p)
        else:
            out.append(p)
            i += 1
    return out, i
''',
"tests_visible.py": '''from template import render
assert render("Hi {{ name }}", {"name": "Bo"}) == "Hi Bo"
assert render("{% for x in xs %}{{ x }},{% endfor %}", {"xs": [1, 2]}) == "1,2,"
assert render("{% if a %}y{% else %}n{% endif %}", {"a": 0}) == "n"
assert render("{{ u.name|upper }}", {"u": {"name": "bo"}}) == "BO"
print("visible tests passed")
''',
}
TPL_FIX = {"template.py": '''import re, html
TOKEN = re.compile(r"(\\{\\{.*?\\}\\}|\\{%.*?%\\})")
def _look(path, ctx):
    cur = ctx
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur: cur = cur[part]
        else: return None
    return cur
def _expr(e, ctx):
    bits = re.findall(r'(?:[^|"]|"[^"]*")+', e)
    v = _look(bits[0].strip(), ctx); safe = False
    for f in bits[1:]:
        f = f.strip()
        if f == "upper": v = "" if v is None else str(v).upper()
        elif f == "lower": v = "" if v is None else str(v).lower()
        elif f == "safe": safe = True
        elif f.startswith("default:"):
            if v is None or v == "": v = f[8:].strip().strip('"')
        elif f == "length": v = 0 if v is None else len(v)
        else: raise SyntaxError("unknown filter " + f)
    v = "" if v is None else str(v)
    return v if safe else html.escape(v)
def _parse(parts, i, stops):
    nodes = []
    while i < len(parts):
        p = parts[i]
        if p.startswith("{{"): nodes.append(("v", p[2:-2].strip())); i += 1
        elif p.startswith("{%"):
            w = p[2:-2].split()
            if w[0] in stops: return nodes, i, w[0]
            if w[0] == "if":
                a, i, s = _parse(parts, i + 1, ("else", "endif")); b = []
                if s == "else": b, i, s = _parse(parts, i + 1, ("endif",))
                nodes.append(("if", w[1], a, b)); i += 1
            elif w[0] == "for":
                a, i, s = _parse(parts, i + 1, ("endfor",))
                nodes.append(("for", w[1], w[3], a)); i += 1
            else: raise SyntaxError(p)
        else: nodes.append(("t", p)); i += 1
    if stops: raise SyntaxError("unclosed block")
    return nodes, i, None
def _run(nodes, ctx, out):
    for n in nodes:
        if n[0] == "t": out.append(n[1])
        elif n[0] == "v": out.append(_expr(n[1], ctx))
        elif n[0] == "if": _run(n[2] if _look(n[1], ctx) else n[3], ctx, out)
        else:
            items = _look(n[2], ctx) or []
            for idx, item in enumerate(items):
                c = dict(ctx); c[n[1]] = item
                c["loop"] = {"index": idx, "first": idx == 0, "last": idx == len(items) - 1}
                _run(n[3], c, out)
def render(tpl, ctx):
    nodes, _, _ = _parse(TOKEN.split(tpl), 0, ())
    out = []; _run(nodes, ctx, out); return "".join(out)
'''}
TPL_PRE = "from template import render\n"
TPL_CASES = [
 ("basics kept", 'assert render("Hi {{ name }}",{"name":"Bo"})=="Hi Bo"'),
 ("missing renders empty", 'assert render("[{{ x }}]",{})=="[]"'),
 ("else branch", 'assert render("{% if a %}y{% else %}n{% endif %}",{"a":0})=="n"\nassert render("{% if a %}y{% else %}n{% endif %}",{"a":1})=="y"'),
 ("nested if with else", 'assert render("{% if a %}{% if b %}1{% else %}2{% endif %}{% else %}3{% endif %}",{"a":1,"b":0})=="2"'),
 ("false branch not evaluated", 'assert render("{% if a %}{{ x|upper }}{% endif %}z",{"a":0,"x":"q"})=="z"'),
 ("loop variable does not leak", 'c={"x":"outer","xs":[1,2]}\nassert render("{% for x in xs %}{{ x }}{% endfor %}{{ x }}",c)=="12outer"\nassert c["x"]=="outer"'),
 ("nested loops", 'assert render("{% for r in rows %}{% for c in r %}{{ c }}{% endfor %};{% endfor %}",{"rows":[[1,2],[3]]})=="12;3;"'),
 ("inner loop same name", 'assert render("{% for x in a %}{% for x in b %}{{ x }}{% endfor %}{{ x }}{% endfor %}",{"a":[1],"b":[2,3]})=="231"'),
 ("loop over empty with if", 'assert render("{% for x in xs %}{% if x %}{{ x }}{% endif %}{% endfor %}.",{"xs":[0,1]})=="1."'),
 ("dotted lookup", 'assert render("{{ u.a.b }}",{"u":{"a":{"b":7}}})=="7"\nassert render("[{{ u.z }}]",{"u":{}})=="[]"'),
 ("dotted in if and for", 'assert render("{% if u.ok %}{% for i in u.xs %}{{ i }}{% endfor %}{% endif %}",{"u":{"ok":1,"xs":[1,2]}})=="12"'),
 ("upper and lower", 'assert render("{{ a|upper }}{{ a|lower }}",{"a":"Xy"})=="XYxy"'),
 ("chained filters", 'assert render("{{ a|lower|upper }}",{"a":"x"})=="X"'),
 ("default filter", 'assert render("{{ a|default:\\"none\\" }}",{})=="none"\nassert render("{{ a|default:\\"none\\" }}",{"a":"v"})=="v"'),
 ("default then upper", 'assert render("{{ a|default:\\"n\\"|upper }}",{})=="N"'),
 ("default keeps zero", 'assert render("{{ a|default:\\"n\\" }}",{"a":0})=="0"'),
 ("html escaped by default", 'assert render("{{ a }}",{"a":"<b>"})=="&lt;b&gt;"'),
 ("safe disables escaping", 'assert render("{{ a|safe }}",{"a":"<b>"})=="<b>"'),
 ("length filter", 'assert render("{{ a|length }}",{"a":[1,2,3]})=="3"'),
 ("loop metadata", 'assert render("{% for x in xs %}{{ x }}{% if loop.last %}.{% else %},{% endif %}{% endfor %}",{"xs":[1,2,3]})=="1,2,3."'),
 ("unclosed block raises", 'try:\n    render("{% if a %}x",{"a":1})\n    raise AssertionError("should raise")\nexcept SyntaxError: pass'),
 ("unknown filter raises", 'try:\n    render("{{ a|nope }}",{"a":1})\n    raise AssertionError("should raise")\nexcept SyntaxError: pass'),
]

MERGE = {
"merge3.py": '''def merge3(base, ours, theirs):
    """Three-way merge of lists of lines. See README.md."""
    raise NotImplementedError
''',
"README.md": '''# merge3

merge3(base, ours, theirs) takes three lists of lines and returns (merged_lines, had_conflict).

- A region changed on one side only takes that side's version.
- A region changed identically on both sides takes that version once, with no conflict.
- A region changed differently on both sides is a conflict and is written as:

    <<<<<<< ours
    ...our lines...
    =======
    ...their lines...
    >>>>>>> theirs

Unchanged lines stay in place. Regions separated by at least one unchanged line merge independently.
''',
"tests_visible.py": '''from merge3 import merge3
assert merge3(["a"], ["a"], ["a"]) == (["a"], False)
assert merge3(["a", "b", "c"], ["A", "b", "c"], ["a", "b", "C"]) == (["A", "b", "C"], False)
print("visible tests passed")
''',
}
MERGE_FIX = {"merge3.py": '''import difflib
def _map(base, other):
    return [m for m in difflib.SequenceMatcher(None, base, other, autojunk=False).get_matching_blocks() if m.size]
def merge3(base, ours, theirs):
    def match(o):
        r = {}
        for m in _map(base, o):
            for k in range(m.size): r[m.a + k] = m.b + k
        return r
    ma, mb = match(ours), match(theirs)
    stable = [i for i in range(len(base)) if i in ma and i in mb]
    out = []; conflict = False; pa = pb = pi = 0
    for i in stable + [None]:
        ea = ma[i] if i is not None else len(ours)
        eb = mb[i] if i is not None else len(theirs)
        ei = i if i is not None else len(base)
        a, b, c = ours[pa:ea], theirs[pb:eb], base[pi:ei]
        if a == b: out += a
        elif a == c: out += b
        elif b == c: out += a
        else:
            conflict = True
            out += ["<<<<<<< ours"] + a + ["======="] + b + [">>>>>>> theirs"]
        if i is not None:
            out.append(base[i]); pa, pb, pi = ea + 1, eb + 1, ei + 1
    return out, conflict
'''}
MERGE_PRE = "from merge3 import merge3\n"
MERGE_CASES = [
 ("no changes", 'assert merge3(list("abc"),list("abc"),list("abc"))==(list("abc"),False)'),
 ("empty inputs", 'assert merge3([],[],[])==([],False)'),
 ("ours only", 'assert merge3(list("abc"),list("aXc"),list("abc"))==(list("aXc"),False)'),
 ("theirs only", 'assert merge3(list("abc"),list("abc"),list("aXc"))==(list("aXc"),False)'),
 ("two separate edits", 'assert merge3(list("abcde"),list("Abcde"),list("abcdE"))==(list("AbcdE"),False)'),
 ("identical edit once", 'assert merge3(list("abc"),list("aXc"),list("aXc"))==(list("aXc"),False)'),
 ("conflict markers", 'assert merge3(list("abc"),list("aXc"),list("aYc"))==(["a","<<<<<<< ours","X","=======","Y",">>>>>>> theirs","c"],True)'),
 ("insert one side", 'assert merge3(list("ab"),list("aXb"),list("ab"))==(list("aXb"),False)'),
 ("delete one side", 'assert merge3(list("abc"),list("ac"),list("abc"))==(list("ac"),False)'),
 ("delete vs edit conflicts", 'r,c=merge3(list("abc"),list("ac"),list("aXc"))\nassert c is True\nassert r==["a","<<<<<<< ours","=======","X",">>>>>>> theirs","c"]'),
 ("both insert at end differently", 'r,c=merge3(["a"],["a","x"],["a","y"])\nassert c is True\nassert r==["a","<<<<<<< ours","x","=======","y",">>>>>>> theirs"]'),
 ("edit at start and insert at end", 'assert merge3(list("abc"),list("Xbc"),list("abcY"))==(list("XbcY"),False)'),
 ("two conflicts with clean middle", 'r,c=merge3(list("abcde"),list("Xbcde"[:1])+list("bcQe"),list("Ybcde"[:1])+list("bcRe"))\nassert c is True\nassert r.count("<<<<<<< ours")==2\nassert r[r.index(">>>>>>> theirs")+1:r.index(">>>>>>> theirs")+3]==["b","c"]'),
 ("repeated lines", 'assert merge3(["a","a","a"],["a","a","a","b"],["c","a","a","a"])==(["c","a","a","a","b"],False)'),
 ("clean merge leaves no markers", 'r,c=merge3(list("abcdef"),list("aXcdef"),list("abcdeY"))\nassert not c;assert not any(x.startswith("<<<") for x in r)'),
]

AGENT_SYS = "You are a software engineer working in a small Python project. Use the tools to inspect files, edit them and run the tests. The tests in tests_visible.py are only a partial check: more thorough hidden tests will be run afterwards, so handle the requirements completely. Allowed imports are the project's own modules plus these modules of the Python 3.12 standard library: " + MODULES + ". Project code may not use " + REFUSED + ". Code that breaks these rules is refused and scores nothing. Call finish when you are done."
AGENT = [
 dict(id="a_inventory", files=INV, fix=INV_FIX, pre=INV_PRE, cases=INV_CASES,
      prompt="Customers report that order totals are sometimes off by a cent, that stock levels drift over time and that failed orders leave stock tied up. Cancelling an order also seems wrong. Find and fix all the bugs. Keep the existing function names and signatures."),
 dict(id="a_query", files=QE, fix=QE_FIX, pre=QE_PRE, cases=QE_CASES,
      prompt="This is a tiny SQL engine over lists of dicts. Fix WHERE so AND binds tighter than OR, and add parentheses, NOT, ORDER BY col [ASC|DESC] with several columns, and LIMIT n. ORDER BY may use columns that are not selected; rows missing the sort column sort last whichever direction is used. Trailing unexpected tokens must raise SyntaxError."),
 dict(id="a_cache", files=CACHE, fix=CACHE_FIX, pre=CACHE_PRE, cases=CACHE_CASES,
      prompt="Refactor cache.py so the shared parts live in a base class, keeping LRUCache working. All caches raise ValueError for capacity <= 0 and have stats() returning hits, misses, evictions and size (updating an existing key is not an eviction). Add LFUCache(capacity): evicts the least frequently used key, breaking ties by least recently used; get and put both count as a use. Add TTLCache(capacity, ttl, clock): LRU plus expiry, where clock() returns the current time, entries expire when now >= put time + ttl, get does not extend expiry, a get of an expired key counts as a miss, and expired entries do not count in len or size. Add memoize(cache), a decorator caching by positional and keyword arguments, which also caches None results and preserves the function's __name__."),
 dict(id="a_template", files=TPL, fix=TPL_FIX, pre=TPL_PRE, cases=TPL_CASES,
      prompt="Improve template.py. Fix for loops so loop variables are scoped to the loop and the caller's context is never modified, and nested loops work. Add {% else %}, dotted lookup such as {{ u.a.b }} (also in if and for; a missing value is empty and falsy), and filters written {{ a|upper|lower }}, default:\"text\" (used when the value is missing or an empty string, but not for 0), length and safe. All output from {{ }} is HTML-escaped unless the safe filter is used. Inside a for loop, loop.index (from 0), loop.first and loop.last are available. Skipped branches must not be evaluated. An unclosed block or an unknown filter raises SyntaxError."),
 dict(id="a_merge", files=MERGE, fix=MERGE_FIX, pre=MERGE_PRE, cases=MERGE_CASES,
      prompt="Implement merge3 in merge3.py as specified in README.md. It should behave like diff3. Lines are compared exactly, and repeated lines must be handled correctly."),
]
for t in AGENT: t["cat"] = "agent"


# ================= single-shot hard tasks ==================
REGEX_REF = r'''
def match(p, s):
    i = [0]
    n = [[]]
    eps = [[]]
    def new():
        n.append([]); eps.append([]); return len(n) - 1
    def peek(): return p[i[0]] if i[0] < len(p) else None
    def alt():
        a, b = seq()
        while peek() == "|":
            i[0] += 1
            c, d = seq(); x = new(); y = new()
            eps[x] += [a, c]; eps[b].append(y); eps[d].append(y); a, b = x, y
        return a, b
    def seq():
        a = b = new()
        while peek() not in (None, "|", ")"):
            c, d = rep(); eps[b].append(c); b = d
        return a, b
    def rep():
        a, b = atom()
        while peek() in ("*", "+", "?"):
            o = peek(); i[0] += 1; x = new(); y = new()
            eps[x].append(a); eps[b].append(y)
            if o in "*?": eps[x].append(y)
            if o in "*+": eps[b].append(a)
            a, b = x, y
        return a, b
    def atom():
        c = peek(); i[0] += 1
        if c == "(":
            r = alt(); i[0] += 1; return r
        if c == "[":
            neg = peek() == "^"
            if neg: i[0] += 1
            items = []
            while peek() != "]":
                x = peek(); i[0] += 1
                if x == "\\": x = peek(); i[0] += 1
                if peek() == "-" and i[0] + 1 < len(p) and p[i[0] + 1] != "]":
                    y = p[i[0] + 1]; i[0] += 2; items.append((x, y))
                else: items.append((x, x))
            i[0] += 1
            f = (lambda ch, it=items, ng=neg: any(a <= ch <= b for a, b in it) != ng)
        elif c == ".": f = lambda ch: ch != "\n"
        elif c == "\\":
            e = peek(); i[0] += 1; f = (lambda ch, e=e: ch == e)
        else: f = (lambda ch, c=c: ch == c)
        x = new(); y = new(); n[x].append((f, y)); return x, y
    start, end = alt()
    def close(st):
        st = set(st); w = list(st)
        while w:
            for t in eps[w.pop()]:
                if t not in st: st.add(t); w.append(t)
        return st
    cur = close([start])
    for ch in s:
        cur = close([t for q in cur for f, t in n[q] if f(ch)])
    return end in cur
'''
REGEX_PATS = ["a*b","(ab)+c?","a|b|cd","[abc]+","[a-c]x[^y]","(a|b)*abb",".*","a.c","\\.\\*","(x?)(y?)z","[^a-c]*","a+b+","(a|ab)(c|bcd)","((a))*","a?a?a?aaa","[a\\-c]+","x|","(|a)b"]
REGEX_STR = ["","a","b","ab","abc","aab","abb","abababb","c","cd","xyz","z","yz","xz","aa","aaa","aaaa","ababc","abcd",".*","a.c","axc","d","-","a-c","xq","bbabb","x"]
REGEX_CASES = [(f"pattern {p}", f"import re\nfor s in {REGEX_STR!r}:\n    assert match({p!r},s)==bool(re.fullmatch({p!r},s)),s") for p in REGEX_PATS]
REGEX_CASES += [
 ("no exponential blowup on (a|a)*b", 'assert match("(a|a)*b","a"*40+"c") is False'),
 ("no exponential blowup on (a*)*b", 'assert match("(a*)*b","a"*40) is False'),
 ("long linear input", 'assert match("(ab|cd)*e","abcd"*5000+"e") is True'),
 ("full match only", 'assert match("a","aa") is False\nassert match("a*","b") is False'),
]
JSON_REF = r'''
_E = {'"':'"',"\\":"\\","/":"/","b":"\b","f":"\f","n":"\n","r":"\r","t":"\t"}
def loads(s):
    i = [0]
    def ws():
        while i[0] < len(s) and s[i[0]] in " \t\r\n": i[0] += 1
    def err(): raise ValueError("bad json at %d" % i[0])
    def val():
        ws()
        if i[0] >= len(s): err()
        c = s[i[0]]
        if c == "{":
            i[0] += 1; o = {}; ws()
            if i[0] < len(s) and s[i[0]] == "}": i[0] += 1; return o
            while True:
                ws()
                if i[0] >= len(s) or s[i[0]] != '"': err()
                k = st(); ws()
                if i[0] >= len(s) or s[i[0]] != ":": err()
                i[0] += 1; o[k] = val(); ws()
                if i[0] >= len(s): err()
                if s[i[0]] == ",": i[0] += 1; continue
                if s[i[0]] == "}": i[0] += 1; return o
                err()
        if c == "[":
            i[0] += 1; a = []; ws()
            if i[0] < len(s) and s[i[0]] == "]": i[0] += 1; return a
            while True:
                a.append(val()); ws()
                if i[0] >= len(s): err()
                if s[i[0]] == ",": i[0] += 1; continue
                if s[i[0]] == "]": i[0] += 1; return a
                err()
        if c == '"': return st()
        for w, v in (("true", True), ("false", False), ("null", None)):
            if s.startswith(w, i[0]): i[0] += len(w); return v
        return num()
    def st():
        i[0] += 1; o = []
        while True:
            if i[0] >= len(s): err()
            c = s[i[0]]
            if c == '"': i[0] += 1; return "".join(o)
            if ord(c) < 0x20: err()
            if c == "\\":
                i[0] += 1
                if i[0] >= len(s): err()
                e = s[i[0]]
                if e == "u":
                    h = s[i[0]+1:i[0]+5]
                    if len(h) != 4 or any(x not in "0123456789abcdefABCDEF" for x in h): err()
                    v = int(h, 16); i[0] += 5
                    if 0xD800 <= v < 0xDC00 and s[i[0]:i[0]+2] == "\\u":
                        l = int(s[i[0]+2:i[0]+6], 16)
                        if 0xDC00 <= l < 0xE000:
                            v = 0x10000 + ((v - 0xD800) << 10) + (l - 0xDC00); i[0] += 6
                    o.append(chr(v)); continue
                if e not in _E: err()
                o.append(_E[e]); i[0] += 1; continue
            o.append(c); i[0] += 1
    def num():
        m = re.compile(r"-?(?:0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?").match(s, i[0])
        if not m: err()
        i[0] = m.end(); t = m.group(0)
        return float(t) if m.group(1) or m.group(2) else int(t)
    v = val(); ws()
    if i[0] != len(s): err()
    return v
import re
'''
JSON_OK = ['1','-0','0.5','1e3','1E-2','-1.5e+2','"a"','""','"\\n\\t\\"\\\\\\/"','"\\u00e9"','"\\ud83d\\ude00"','true','false','null','[]','{}','[1,2,[3,[4]]]','{"a":{"b":[1,{"c":null}]}}',' \n\t[ 1 , 2 ]\r\n','{"a":1,"a":2}','"é"','[true,false,null]','{"":0}','1.0']
JSON_BAD = ['','   ','01','1.','.5','+1','1e','-','tru','truex','nul','NaN','Infinity','[1,]','[,1]','[1 2]','{"a":1,}','{a:1}','{"a"}','{"a":}','"abc','"\\x"','"\\u12"','"a\nb"','"a\tb"',"'a'",'[1]]','{}{}','[','{"a":1']
JSON_CASES = [(f"valid {i}", f"import json\nv=loads({d!r});w=json.loads({d!r})\nassert v==w and type(v)==type(w),v") for i, d in enumerate(JSON_OK)]
JSON_CASES += [(f"invalid {i}", f"try:\n    r=loads({d!r})\nexcept ValueError:\n    pass\nelse:\n    raise AssertionError('accepted {i}')") for i, d in enumerate(JSON_BAD)]
TILE_REF = r'''
M = 10**9 + 7
def count_tilings(m, n):
    if m * n % 2: return 0
    size = 1 << m
    T = [[0] * size for _ in range(size)]
    def fill(pos, cur, nxt):
        if pos == m:
            T[cur][nxt] = (T[cur][nxt] + 1) % M; return
        if cur >> pos & 1:
            fill(pos + 1, cur, nxt)
        else:
            fill(pos + 1, cur, nxt | 1 << pos)
            if pos + 1 < m and not cur >> (pos + 1) & 1:
                fill(pos + 2, cur, nxt)
    for s in range(size):
        fill(0, s, 0)
    v = [0] * size; v[0] = 1
    def mul(A, B):
        C = [[0] * size for _ in range(size)]
        for i in range(size):
            Ai = A[i]; Ci = C[i]
            for k in range(size):
                a = Ai[k]
                if a:
                    Bk = B[k]
                    for j in range(size):
                        if Bk[j]: Ci[j] = (Ci[j] + a * Bk[j]) % M
        return C
    e = n
    while e:
        if e & 1:
            v = [sum(v[i] * T[i][j] for i in range(size)) % M for j in range(size)]
        T = mul(T, T); e >>= 1
    return v[0]
'''
def _tile():
    ns = {}
    exec(TILE_REF, ns)
    f = ns["count_tilings"]
    return {(m, n): f(m, n) for m, n in [(2, 10), (3, 1), (3, 2), (4, 4), (6, 6), (2, 10**18), (3, 10**18), (4, 10**18), (4, 123456789012345), (5, 10**15), (5, 10**15 + 1), (6, 1000), (1, 10**18), (1, 10**18 + 1)]}
TILE_KNOWN = {(2, 10): 89, (3, 1): 0, (3, 2): 3, (4, 4): 36, (6, 6): 6728}

CODE_SUF = "\n\nUse only these modules of the Python 3.12 standard library if you need any, except those the task forbids: " + MODULES + ". The code may not use " + REFUSED + ". Code that breaks these rules is refused and scores nothing. Put the complete solution in one ```python code block. Do not include tests or example calls in that block."
SINGLE = [
 dict(id="s_regex", ban=("re",), ref=REGEX_REF, cases=REGEX_CASES, pre="from solution import *\n",
      prompt="Write match(pattern, s), a regular expression engine returning True if the whole of s matches pattern. Support literals, ., *, +, ?, |, grouping with (), character classes [abc], ranges [a-z], negated classes [^abc] and backslash escapes. Dot does not match a newline. An empty alternative such as x| is allowed. It must run in time polynomial in the input, including on patterns like (a|a)*b that blow up with backtracking, and must handle 20000-character inputs without hitting recursion limits. Do not use the re module."),
 dict(id="s_json", ban=("json",), ref=JSON_REF, cases=JSON_CASES, pre="from solution import *\n",
      prompt="Write loads(s), a strict JSON parser following RFC 8259 that returns the same Python values as json.loads, including surrogate-pair escapes and int versus float number types. It must raise ValueError for anything not valid under RFC 8259, including NaN and Infinity, leading zeros, trailing commas, control characters in strings and trailing data. Do not use the json module."),
]
for t in SINGLE: t["cat"] = "single"; t["prompt"] += CODE_SUF


# ================= long document ==================
def long_doc():
    r = random.Random(42)
    a = ["Harlow","Brenna","Sallow","Kettering","Vossen","Maren","Tolland","Ibsley"]
    regions = ["Ardis","Belmar","Corvane","Dunmere","Ethel"]
    lines = []
    def kid(): return f"K-{r.randint(1000,4999)}"
    def vid(): return f"V-{r.randint(100,699)}"
    for _ in range(1000):
        k = r.randint(0, 3)
        if k == 0: lines.append(f"The {r.choice(a)} depot stores {r.randint(10,900)} units of item {kid()}.")
        elif k == 1: lines.append(f"Item {kid()} is supplied by vendor {vid()}.")
        elif k == 2: lines.append(f"Vendor {vid()} is based in {r.choice(a)}.")
        else: lines.append(f"The monthly quota for region {r.choice(regions)} district {r.randint(1,40)} is {r.randint(5,95)} units.")
    # planted facts, far apart
    lines[37] = "The Ibsley depot stores 617 units of item K-5050."
    lines[210] = "The monthly quota for region Tavi district 7 is 40 units."
    lines[903] = "Amendment: the monthly quota for region Tavi district 7 is changed to 88 units, replacing the earlier figure."
    lines[120] = "Item K-6060 is supplied by vendor V-777."
    lines[811] = "Vendor V-777 is based in Orsk."
    lines[455] = "Item K-7070 is supplied by vendor V-888."
    lines[60] = "Vendor V-888 is based in Pellam."
    lines[700] = "Amendment: item K-7070 is now supplied by vendor V-999, replacing the earlier vendor."
    lines[300] = "Vendor V-999 is based in Quorn."
    doc = "\n".join(f"Clause {i:04d}: {l}" for i, l in enumerate(lines))
    q = ("Read the contract below and answer from it alone.\n\n" + doc +
         "\n\nQuestions:\n1. How many units of item K-5050 does the Ibsley depot store?\n2. What is the current monthly quota for region Tavi district 7?\n3. In which place is the vendor of item K-6060 based?\n4. In which place is the current vendor of item K-7070 based?\n\nGive a number in digits only, without the unit, and a place by its name only. End your reply with exactly four lines:\nANSWER1: <value>\nANSWER2: <value>\nANSWER3: <value>\nANSWER4: <value>")
    return q
LONG_KEY = {"1": "617", "2": "88", "3": "Orsk", "4": "Quorn"}
def norm(x):
    """A value without what may stand around it: units and other words of the question, markdown, punctuation."""
    x = re.sub(r"\b(the|depot|units?|region|town|of|item|clauses?)\b", " ", x.lower())
    return re.sub(r"[^a-z0-9-]", "", x)
def grade_long(content, key=LONG_KEY):
    out = []
    for k, v in key.items():
        m = re.findall(rf"ANSWER{k}:\s*(.+)", content or "")
        got = m[-1].strip() if m else None
        out.append([f"question {k}", bool(got) and norm(got) == norm(v), str(got)[:60]])
    return out


# ================= model calls ==================
def post(body, timeout=1300):
    r = urllib.request.Request(URL, json.dumps(body).encode(), {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(r, timeout=timeout))

def stats_add(st, d):
    t = d.get("timings", {})
    st["tokens"] += t.get("predicted_n") or 0
    st["gen_s"] += (t.get("predicted_ms") or 0) / 1000
    st["prompt_tokens"] += t.get("prompt_n") or 0
    st["prompt_s"] += (t.get("prompt_ms") or 0) / 1000

TOOLS = [
 {"type":"function","function":{"name":"list_files","description":"List the files in the project.","parameters":{"type":"object","properties":{}}}},
 {"type":"function","function":{"name":"read_file","description":"Read a project file.","parameters":{"type":"object","properties":{"path":{"type":"string"}},"required":["path"]}}},
 {"type":"function","function":{"name":"write_file","description":"Create or replace a project file with the given full content.","parameters":{"type":"object","properties":{"path":{"type":"string"},"content":{"type":"string"}},"required":["path","content"]}}},
 {"type":"function","function":{"name":"run_tests","description":"Run tests_visible.py and return its output.","parameters":{"type":"object","properties":{}}}},
 {"type":"function","function":{"name":"finish","description":"Call when the work is complete.","parameters":{"type":"object","properties":{"summary":{"type":"string"}}}}},
]

def tool(d, name, args, st):
    if name == "list_files":
        return "\n".join(sorted(f for f in os.listdir(d) if not f.startswith((".", "_"))))
    if name in ("read_file", "write_file"):
        p = args.get("path", "")
        if not re.fullmatch(r"[A-Za-z0-9_]+\.(py|md|txt)", p):
            st["tool_errors"] += 1; return "error: path must be a plain file name in the project directory"
        fp = os.path.join(d, p)
        if name == "read_file":
            if not os.path.exists(fp):
                st["tool_errors"] += 1; return "error: no such file"
            with open(fp) as f: return f.read()[:20000]
        if "content" not in args or not isinstance(args["content"], str):
            st["tool_errors"] += 1; return "error: content is required"
        with open(fp, "w") as f: f.write(args["content"])
        st["writes"] += 1
        return f"wrote {len(args['content'])} characters to {p}"
    if name == "run_tests":
        st["test_runs"] += 1
        # only what this run loads: the tests, what they import, and any file Python would take for one of its own modules
        g = guard_all(d, files=loaded(d, {"tests_visible"} | sys.stdlib_module_names))
        if g: return "refused: " + g
        so, se = py("tests_visible.py", d, timeout=40)
        return (so + se)[-3000:] or "no output"
    st["tool_errors"] += 1
    return f"error: unknown tool {name}"

def agent_run(model, task, seed):
    d = tempfile.mkdtemp(prefix="h2h2")
    st = dict(tokens=0, gen_s=0.0, prompt_tokens=0, prompt_s=0.0, turns=0, tool_errors=0, writes=0, test_runs=0, stop="", refused="")
    t0 = time.time()
    try:
        for k, v in task["files"].items():
            with open(os.path.join(d, k), "w") as f: f.write(v)
        msgs = [{"role": "system", "content": AGENT_SYS}, {"role": "user", "content": task["prompt"]}]
        while True:
            if st["turns"] >= AGENT_TURNS: st["stop"] = "turn limit"; break
            if st["tokens"] >= AGENT_TOKENS: st["stop"] = "token limit"; break
            if time.time() - t0 > AGENT_WALL: st["stop"] = "time limit"; break
            try:
                r = post({"model": model, "messages": msgs, "tools": TOOLS, "max_tokens": MAX_TOKENS, "seed": seed + st["turns"], "cache_prompt": True})
            except urllib.error.HTTPError as e:
                st["stop"] = f"http {e.code}: {e.read()[:200].decode('utf8','replace')}"; break
            except Exception as e:
                st["stop"] = f"error: {e}"; break
            stats_add(st, r); st["turns"] += 1
            c = r["choices"][0]; m = c["message"]
            calls = m.get("tool_calls") or []
            if c.get("finish_reason") == "length":
                st["stop"] = "reply hit token limit"; break
            if not calls:
                st["stop"] = "stopped without finish"; break
            am = {"role": "assistant", "content": m.get("content") or "", "tool_calls": calls}
            msgs.append(am)
            done = False
            for call in calls:
                fn = call["function"]["name"]
                try:
                    args = json.loads(call["function"].get("arguments") or "{}")
                    if not isinstance(args, dict): raise ValueError
                except Exception:
                    st["tool_errors"] += 1; res = "error: arguments were not valid JSON"; args = None
                if args is not None:
                    if fn == "finish":
                        done = True; res = "ok"
                    else:
                        res = tool(d, fn, args, st)
                msgs.append({"role": "tool", "tool_call_id": call.get("id", ""), "content": res})
            if done: st["stop"] = "finish"; break
        files = {}
        for f in os.listdir(d):
            if not f.startswith("_") and f.endswith((".py", ".md")):
                with open(os.path.join(d, f)) as fh: files[f] = fh.read()
        keep_graded(d, task)
        g = guard_all(d)
        if g:
            st["refused"] = g; results = [[n, False, "refused"] for n, _ in task["cases"]]
        else:
            results = hidden(d, task)
        return dict(results=results, files=files, wall=round(time.time() - t0, 1), **st)
    finally:
        shutil.rmtree(d, ignore_errors=True)

def single_run(model, task, seed):
    st = dict(tokens=0, gen_s=0.0, prompt_tokens=0, prompt_s=0.0, turns=1, stop="", refused="")
    t0 = time.time()
    r = post({"model": model, "messages": [{"role": "user", "content": task["prompt"]}], "max_tokens": MAX_TOKENS, "seed": seed, "cache_prompt": False})
    stats_add(st, r)
    c = r["choices"][0]; t = c["message"].get("content") or ""
    st["stop"] = c.get("finish_reason")
    b = re.findall(r"```(?:python|py)?\s*\n(.*?)```", t, re.S)
    if not b:
        return dict(results=[[n, False, "no code block"] for n, _ in task["cases"]], content=t, wall=round(time.time() - t0, 1), **st)
    d = tempfile.mkdtemp(prefix="h2h2")
    try:
        with open(os.path.join(d, "solution.py"), "w") as f: f.write(b[-1])
        g = guard_all(d, task.get("ban", ()))
        if g:
            st["refused"] = g
            return dict(results=[[n, False, "refused"] for n, _ in task["cases"]], content=b[-1], wall=round(time.time() - t0, 1), **st)
        res = hidden(d, task)
        return dict(results=res, content=b[-1], wall=round(time.time() - t0, 1), **st)
    finally:
        shutil.rmtree(d, ignore_errors=True)

def long_run(model, seed):
    st = dict(tokens=0, gen_s=0.0, prompt_tokens=0, prompt_s=0.0, turns=1, stop="", refused="")
    t0 = time.time()
    r = post({"model": model, "messages": [{"role": "user", "content": long_doc()}], "max_tokens": MAX_TOKENS, "seed": seed, "cache_prompt": False})
    stats_add(st, r)
    c = r["choices"][0]; t = c["message"].get("content") or ""
    st["stop"] = c.get("finish_reason")
    return dict(results=grade_long(t), content=t, wall=round(time.time() - t0, 1), **st)

def tile_task():
    vals = _tile()
    for k, v in TILE_KNOWN.items(): assert vals[k] == v, (k, vals[k])
    cases = [(f"tilings {m}x{n}", f"assert count_tilings({m},{n})=={v}") for (m, n), v in vals.items()]
    return dict(id="s_tilings", cat="single", ref=TILE_REF, cases=cases, pre="from solution import *\n", case_time=25,
        prompt="Write count_tilings(m, n) returning the number of ways to tile an m by n grid with 1x2 dominoes, modulo 1000000007. 1 <= m <= 6 and 1 <= n <= 10**18. An odd area has zero tilings. Each call must finish within a few seconds in pure Python." + CODE_SUF)

def all_tasks():
    return AGENT + SINGLE + [tile_task()] + [dict(id="l_contract", cat="long")]


# ================= modes ==================
def selftest():
    bad = 0
    print("long prompt chars:", len(long_doc()))
    g = guard_all.__doc__
    for t in AGENT:
        d = tempfile.mkdtemp(prefix="h2h2")
        for k, v in t["files"].items():
            with open(os.path.join(d, k), "w") as f: f.write(v)
        broken = hidden(d, t)
        pb = sum(x[1] for x in broken)
        for k, v in t["fix"].items():
            with open(os.path.join(d, k), "w") as f: f.write(v)
        gg = guard_all(d)
        good = hidden(d, t)
        pg = sum(x[1] for x in good)
        vis, vse = py("tests_visible.py", d, 40)
        ok = pg == len(t["cases"]) and pb < len(t["cases"]) and not gg and "passed" in vis
        print(t["id"], f"starter {pb}/{len(t['cases'])}, reference {pg}/{len(t['cases'])}, visible {'ok' if 'passed' in vis else vse[-160:]}", "guard:", gg, "" if ok else "<<<< PROBLEM")
        if not ok:
            for x in good:
                if not x[1]: print("   ref failed:", x[0], x[2])
            bad += 1
        shutil.rmtree(d, ignore_errors=True)
    for t in SINGLE + [tile_task()]:
        d = tempfile.mkdtemp(prefix="h2h2")
        with open(os.path.join(d, "solution.py"), "w") as f: f.write(t["ref"])
        gg = guard_all(d, t.get("ban", ()))
        res = hidden(d, t)
        p = sum(x[1] for x in res)
        ok = p == len(t["cases"]) and not gg
        print(t["id"], f"reference {p}/{len(t['cases'])}", "guard:", gg, "" if ok else "<<<< PROBLEM")
        if not ok:
            for x in res:
                if not x[1]: print("   ref failed:", x[0], x[2])
            bad += 1
        shutil.rmtree(d, ignore_errors=True)
    g2 = grade_long("x\nANSWER1: 617 units\nANSWER2: **88**\nANSWER3: Orsk.\nANSWER4: Pellam")
    print("long grader:", [x[1] for x in g2]); bad += [x[1] for x in g2] != [True, True, True, False]
    for code in ["import os", "import subprocess", "open('x')", "eval('1')", "().__class__"]:
        if guard(code) is None: print("guard missed", code); bad += 1
    if guard("class A(B):\n    def __init__(self):\n        super().__init__()\nimport heapq") is not None: print("guard too strict"); bad += 1
    print("tasks", len(all_tasks()), "runs", len(all_tasks()) * REPS * len(MODELS))
    print("SELFTEST", "OK" if not bad else f"FAILED {bad}")

def do_task(m, t, seed):
    if t["cat"] == "agent": return agent_run(m, t, seed)
    if t["cat"] == "single": return single_run(m, t, seed)
    return long_run(m, seed)

def run(ms):
    done = set()
    if os.path.exists(RES):
        with open(RES) as f:
            for l in f:
                r = json.loads(l); done.add((r["model"], r["id"], r["rep"]))
    T = all_tasks()
    for m in ms:
        for rep in range(REPS):
            for t in T:
                if (m, t["id"], rep) in done: continue
                rec = dict(model=m, id=t["id"], cat=t["cat"], rep=rep)
                try:
                    rec.update(do_task(m, t, 2000 + rep * 100))
                except Exception as e:
                    rec.update(results=[], stop=f"error: {e}", wall=0, tokens=0)
                with open(RES, "a") as f: f.write(json.dumps(rec) + "\n")
                a = sum(x[1] for x in rec["results"]); n = len(rec["results"])
                print(time.strftime("%T"), m, t["id"], rep, f"{a}/{n}", rec.get("stop"), rec.get("wall"), rec.get("tokens"), flush=True)
    print("ALL DONE", flush=True)

def report(start=0):
    rs = [json.loads(l) for l in open(RES)]
    tot = len(all_tasks()) * REPS * len(MODELS)
    print(f"runs done {len(rs)}/{tot}")
    for r in rs[start:]:
        a = sum(x[1] for x in r["results"]); n = len(r["results"]) or 1
        tps = r["tokens"] / r["gen_s"] if r.get("gen_s") else 0
        print(f"{r['model'][:6]} rep{r['rep']} {r['id']:12} {a:>3}/{n:<3} {r.get('stop','')[:26]:26} {r['wall']:>7}s {r['tokens']:>7} tok {tps:>4.0f} t/s turns {r.get('turns','-')} toolerr {r.get('tool_errors','-')} tests {r.get('test_runs','-')} {('REFUSED '+r['refused'][:50]) if r.get('refused') else ''}")
        fails = [x[0] for x in r["results"] if not x[1]][:6]
        if fails: print("        missed:", "; ".join(fails))
    print("\nscore = average fraction of hidden checks passed, per task")
    for m in MODELS:
        x = [r for r in rs if r["model"] == m]
        if not x: continue
        def score(y):
            v = [sum(c[1] for c in r["results"]) / (len(r["results"]) or 1) for r in y]
            return (100 * sum(v) / len(v)) if v else float("nan")
        cats = {c: score([r for r in x if r["cat"] == c]) for c in ("agent", "single", "long")}
        print(f"{m:18} overall {score(x):5.1f}%  agent {cats['agent']:5.1f}%  single {cats['single']:5.1f}%  long {cats['long']:5.1f}%  time {sum(r['wall'] for r in x)/60:6.1f} min  tokens {sum(r['tokens'] for r in x):>8}  runs {len(x)}")

if __name__ == "__main__":
    a = sys.argv[1:] or ["selftest"]
    if a[0] == "selftest": selftest()
    elif a[0] == "smoke":
        r = agent_run(a[1], AGENT[0], 1); print(json.dumps({k: v for k, v in r.items() if k != "files"})[:1800])
    elif a[0] == "run": run(a[1:] or MODELS)
    elif a[0] == "report": report(int(a[1]) if len(a) > 1 else 0)
