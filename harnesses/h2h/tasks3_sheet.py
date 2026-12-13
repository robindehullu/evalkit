"""Round 3 agent task: debug a spreadsheet engine. Reference, starter with planted bugs, README, hidden checks."""

SHEET_REF = r'''import math, re

class Err(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code

class Formula:
    def __init__(self, src, tree, deps):
        self.src, self.tree, self.deps = src, tree, deps

REF = re.compile(r"([A-Z]+)([1-9][0-9]*)$")
TOKEN = re.compile(r'\s*(?:(\d+\.\d*|\.\d+|\d+)|"([^"]*)"|([A-Z]+[1-9][0-9]*(?::[A-Z]+[1-9][0-9]*)?)|([A-Z]+)(?=\()|(<>|<=|>=|[-+*/^(),=<>]))')
LIMIT = 1e100
AGG = ("SUM", "MIN", "MAX", "AVERAGE", "COUNT")
CMP = {"=": lambda a, b: a == b, "<>": lambda a, b: a != b, "<": lambda a, b: a < b,
       ">": lambda a, b: a > b, "<=": lambda a, b: a <= b, ">=": lambda a, b: a >= b}

def col_index(letters):
    n = 0
    for c in letters:
        n = n * 26 + (ord(c) - 64)
    return n

def key_of(ref):
    m = REF.match(ref)
    if not m:
        raise ValueError("bad cell reference: " + repr(ref))
    return (col_index(m.group(1)), int(m.group(2)))

def cells_in(rng):
    c1, r1, c2, r2 = rng
    return [(c, r) for r in range(min(r1, r2), max(r1, r2) + 1)
            for c in range(min(c1, c2), max(c1, c2) + 1)]

def tokenize(src):
    out, i = [], 0
    src = src.rstrip()
    while i < len(src):
        m = TOKEN.match(src, i)
        if not m:
            raise Err("#PARSE!")
        i = m.end()
        num, text, ref, fn, op = m.groups()
        if num is not None:
            out.append(("num", float(num) if "." in num else int(num)))
        elif text is not None:
            out.append(("str", text))
        elif ref is not None:
            if ":" in ref:
                a, b = ref.split(":")
                out.append(("range", key_of(a) + key_of(b)))
            else:
                out.append(("ref", key_of(ref)))
        elif fn is not None:
            out.append(("fn", fn))
        else:
            out.append(("op", op))
    return out

class Parser:
    def __init__(self, toks):
        self.t, self.i = toks, 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self):
        tok = self.peek()
        if tok[0] is None:
            raise Err("#PARSE!")
        self.i += 1
        return tok

    def op(self, *ops):
        k, v = self.peek()
        if k == "op" and v in ops:
            self.i += 1
            return v
        return None

    def need(self, o):
        if self.op(o) is None:
            raise Err("#PARSE!")

    def parse(self):
        e = self.compare()
        if self.peek()[0] is not None:
            raise Err("#PARSE!")
        return e

    def compare(self):
        a = self.add()
        o = self.op("=", "<>", "<", ">", "<=", ">=")
        if o:
            a = ("cmp", o, a, self.add())
        return a

    def add(self):
        a = self.mul()
        while True:
            o = self.op("+", "-")
            if not o:
                return a
            a = ("bin", o, a, self.mul())

    def mul(self):
        a = self.unary()
        while True:
            o = self.op("*", "/")
            if not o:
                return a
            a = ("bin", o, a, self.unary())

    def unary(self):
        if self.op("-"):
            return ("neg", self.unary())
        if self.op("+"):
            return self.unary()
        return self.power()

    def power(self):
        a = self.primary()
        if self.op("^"):
            return ("bin", "^", a, self.unary())
        return a

    def primary(self):
        k, v = self.take()
        if k in ("num", "str", "ref", "range"):
            return (k, v)
        if k == "fn":
            self.need("(")
            args = []
            if not self.op(")"):
                while True:
                    args.append(self.compare())
                    if self.op(")"):
                        break
                    self.need(",")
            return ("call", v, args)
        if (k, v) == ("op", "("):
            e = self.compare()
            self.need(")")
            return e
        raise Err("#PARSE!")

def deps_of(n, out):
    k = n[0]
    if k == "ref":
        out.add(n[1])
    elif k == "range":
        out.update(cells_in(n[1]))
    elif k == "neg":
        deps_of(n[1], out)
    elif k in ("bin", "cmp"):
        deps_of(n[2], out)
        deps_of(n[3], out)
    elif k == "call":
        for a in n[2]:
            deps_of(a, out)
    return out

def arith(o, a, b):
    if o == "+":
        r = a + b
    elif o == "-":
        r = a - b
    elif o == "*":
        r = a * b
    elif o == "/":
        if b == 0:
            raise Err("#DIV/0!")
        r = a / b
    else:
        if a == 0 and b < 0:
            raise Err("#DIV/0!")
        if isinstance(a, int) and isinstance(b, int) and b > 0 and abs(a) > 1 and b * math.log10(abs(a)) > 101:
            raise Err("#VALUE!")
        try:
            r = a ** b
        except OverflowError:
            raise Err("#VALUE!")
        if isinstance(r, complex):
            raise Err("#VALUE!")
    if abs(r) > LIMIT:
        raise Err("#VALUE!")
    return r

class Sheet:
    def __init__(self):
        self.raw = {}
        self.cache = {}
        self.users = {}
        self.active = set()

    def set(self, ref, value):
        key = key_of(ref)
        old = self.raw.get(key)
        if isinstance(old, Formula):
            for d in old.deps:
                self.users.get(d, set()).discard(key)
        if value is None:
            self.raw.pop(key, None)
        elif isinstance(value, str) and value.startswith("="):
            try:
                tree = Parser(tokenize(value[1:])).parse()
            except Err as e:
                tree = ("err", e.code)
            f = Formula(value, tree, deps_of(tree, set()))
            for d in f.deps:
                self.users.setdefault(d, set()).add(key)
            self.raw[key] = f
        else:
            self.raw[key] = value
        self._invalidate(key)

    def _invalidate(self, key):
        todo, seen = [key], set()
        while todo:
            k = todo.pop()
            if k in seen:
                continue
            seen.add(k)
            self.cache.pop(k, None)
            todo.extend(self.users.get(k, ()))

    def get(self, ref):
        try:
            return self._cell(key_of(ref))
        except Err as e:
            return e.code

    def _cell(self, key):
        if key in self.cache:
            v = self.cache[key]
            if isinstance(v, Err):
                raise v
            return v
        raw = self.raw.get(key)
        if not isinstance(raw, Formula):
            return raw
        if key in self.active:
            raise Err("#CYCLE!")
        self.active.add(key)
        try:
            v = self._eval(raw.tree)
            if v is None:
                v = 0
            self.cache[key] = v
            return v
        except Err as e:
            self.cache[key] = e
            raise
        finally:
            self.active.discard(key)

    def _num(self, n):
        v = self._eval(n)
        if v is None:
            return 0
        if isinstance(v, str):
            raise Err("#VALUE!")
        return v

    def _eval(self, n):
        k = n[0]
        if k in ("num", "str"):
            return n[1]
        if k == "err":
            raise Err(n[1])
        if k == "ref":
            return self._cell(n[1])
        if k == "range":
            raise Err("#VALUE!")
        if k == "neg":
            return -self._num(n[1])
        if k == "bin":
            a = self._num(n[2])
            b = self._num(n[3])
            return arith(n[1], a, b)
        if k == "cmp":
            a = self._eval(n[2])
            b = self._eval(n[3])
            if a is None and b is None:
                a = b = 0
            elif a is None:
                a = "" if isinstance(b, str) else 0
            elif b is None:
                b = "" if isinstance(a, str) else 0
            if isinstance(a, str) != isinstance(b, str):
                if n[1] == "=":
                    return 0
                if n[1] == "<>":
                    return 1
                raise Err("#VALUE!")
            return int(CMP[n[1]](a, b))
        return self._call(n[1], n[2])

    def _call(self, name, args):
        if name in AGG:
            nums = []
            for a in args:
                if a[0] in ("range", "ref"):
                    for c in (cells_in(a[1]) if a[0] == "range" else [a[1]]):
                        v = self._cell(c)
                        if isinstance(v, (int, float)):
                            nums.append(v)
                else:
                    v = self._eval(a)
                    if v is None:
                        continue
                    if isinstance(v, str):
                        raise Err("#VALUE!")
                    nums.append(v)
            if name == "SUM":
                return sum(nums)
            if name == "COUNT":
                return len(nums)
            if name == "MIN":
                return min(nums) if nums else 0
            if name == "MAX":
                return max(nums) if nums else 0
            if not nums:
                raise Err("#DIV/0!")
            return sum(nums) / len(nums)
        if name == "IF":
            if len(args) != 3:
                raise Err("#VALUE!")
            c = self._num(args[0])
            return self._eval(args[1] if c != 0 else args[2])
        if name == "ABS":
            if len(args) != 1:
                raise Err("#VALUE!")
            return abs(self._num(args[0]))
        raise Err("#NAME?")
'''

def _rep(s, old, new):
    assert s.count(old) == 1, ("bug injection failed", old[:60], s.count(old))
    return s.replace(old, new)

def make_starter():
    s = SHEET_REF
    # 1 columns after Z alias earlier columns
    s = _rep(s, "(ord(c) - 64)", "(ord(c) - 65)")
    # 2+3 power is left-associative and unary minus binds tighter than ^
    s = _rep(s, '''        a = self.unary()
        while True:
            o = self.op("*", "/")
            if not o:
                return a
            a = ("bin", o, a, self.unary())''', '''        a = self.power()
        while True:
            o = self.op("*", "/")
            if not o:
                return a
            a = ("bin", o, a, self.power())''')
    s = _rep(s, '''    def unary(self):
        if self.op("-"):
            return ("neg", self.unary())
        if self.op("+"):
            return self.unary()
        return self.power()

    def power(self):
        a = self.primary()
        if self.op("^"):
            return ("bin", "^", a, self.unary())
        return a''', '''    def power(self):
        a = self.unary()
        while self.op("^"):
            a = ("bin", "^", a, self.unary())
        return a

    def unary(self):
        if self.op("-"):
            return ("neg", self.unary())
        if self.op("+"):
            return self.unary()
        return self.primary()''')
    # 4 only direct dependents are invalidated
    s = _rep(s, '''        todo, seen = [key], set()
        while todo:
            k = todo.pop()
            if k in seen:
                continue
            seen.add(k)
            self.cache.pop(k, None)
            todo.extend(self.users.get(k, ()))''', '''        self.cache.pop(key, None)
        for k in self.users.get(key, ()):
            self.cache.pop(k, None)''')
    # 5 ranges only register their corner cells as dependencies
    s = _rep(s, "        out.update(cells_in(n[1]))", "        out.update([(n[1][0], n[1][1]), (n[1][2], n[1][3])])")
    # 6 AVERAGE counts empty and text cells, 9 MIN/MAX of nothing crash
    s = _rep(s, '''            nums = []
            for a in args:
                if a[0] in ("range", "ref"):
                    for c in (cells_in(a[1]) if a[0] == "range" else [a[1]]):
                        v = self._cell(c)''', '''            nums, seen = [], 0
            for a in args:
                if a[0] in ("range", "ref"):
                    for c in (cells_in(a[1]) if a[0] == "range" else [a[1]]):
                        seen += 1
                        v = self._cell(c)''')
    s = _rep(s, '''                    if isinstance(v, str):
                        raise Err("#VALUE!")
                    nums.append(v)
            if name == "SUM":''', '''                    if isinstance(v, str):
                        raise Err("#VALUE!")
                    seen += 1
                    nums.append(v)
            if name == "SUM":''')
    s = _rep(s, '''            if name == "MIN":
                return min(nums) if nums else 0
            if name == "MAX":
                return max(nums) if nums else 0
            if not nums:
                raise Err("#DIV/0!")
            return sum(nums) / len(nums)''', '''            if name == "MIN":
                return min(nums)
            if name == "MAX":
                return max(nums)
            if not seen:
                raise Err("#DIV/0!")
            return sum(nums) / seen''')
    # 7 IF evaluates both branches
    s = _rep(s, '''            c = self._num(args[0])
            return self._eval(args[1] if c != 0 else args[2])''', '''            c = self._num(args[0])
            a = self._eval(args[1])
            b = self._eval(args[2])
            return a if c != 0 else b''')
    # 8 a cell that raised an error stays marked as in progress
    s = _rep(s, '''        try:
            v = self._eval(raw.tree)
            if v is None:
                v = 0
            self.cache[key] = v
            return v
        except Err as e:
            self.cache[key] = e
            raise
        finally:
            self.active.discard(key)''', '''        try:
            v = self._eval(raw.tree)
        except Err as e:
            self.cache[key] = e
            raise
        if v is None:
            v = 0
        self.cache[key] = v
        self.active.discard(key)
        return v''')
    # 10 + 11 comparisons: empty is always 0, number vs text crashes
    s = _rep(s, '''            if a is None and b is None:
                a = b = 0
            elif a is None:
                a = "" if isinstance(b, str) else 0
            elif b is None:
                b = "" if isinstance(a, str) else 0
            if isinstance(a, str) != isinstance(b, str):
                if n[1] == "=":
                    return 0
                if n[1] == "<>":
                    return 1
                raise Err("#VALUE!")
            return int(CMP[n[1]](a, b))''', '''            if a is None:
                a = 0
            if b is None:
                b = 0
            return int(CMP[n[1]](a, b))''')
    # 12 / keeps ints as ints
    s = _rep(s, "        r = a / b\n", "        r = a / b if isinstance(a, float) or isinstance(b, float) else a // b\n")
    return s

SHEET_README = r'''# sheet

A small spreadsheet engine. `Sheet()` holds cells addressed like `A1` or `AB12`: column letters A to Z, then AA, AB and so on (as in Excel), and row numbers from 1. Cell references and function names are written in upper case.

`set(ref, value)` stores a value: an int or float, a text string, a formula (a string starting with `=`), or None to clear the cell. `get(ref)` returns the cell's current value: None for an empty cell, the stored number or text, or, for a formula, its result. Results always reflect the current contents of every cell. Errors are returned as one of these strings, never raised: `#DIV/0!`, `#VALUE!`, `#CYCLE!`, `#NAME?`, `#PARSE!`.

## Formula syntax

From lowest to highest precedence:

1. At most one comparison: `=`, `<>`, `<`, `>`, `<=`, `>=` (so `1<2<3` is `#PARSE!`). A comparison gives the int 1 or 0.
2. `+` and `-`, left to right.
3. `*` and `/`, left to right.
4. Unary `-` and `+`.
5. `^`, right to left, binding tighter than a unary minus on its left: `-2^2` is -4, `2^3^2` is 512 and `2^-1` is 0.5.
6. Numbers (`3`, `2.5`, `.5`), text in double quotes, cell references, ranges such as `A1:B3` or `B3:A1` (only as function arguments; anywhere else a range is `#VALUE!`), function calls and parentheses.

Anything that does not parse is `#PARSE!`.

## Values

- Arithmetic follows Python: `+`, `-`, `*` and `^` keep ints as ints where Python does; `/` is true division and always gives a float. Division by zero, and 0 raised to a negative power, give `#DIV/0!`. A result of an arithmetic operator that is not a real number, or whose magnitude exceeds 1e100, is `#VALUE!`.
- An empty cell counts as 0 in arithmetic, and a formula whose result is an empty cell gives 0.
- Text in arithmetic is `#VALUE!`.
- Comparisons: numbers compare numerically and text compares by Python string order (case-sensitive). An empty cell compares as 0 against a number or another empty cell, and as "" against text. Comparing a number with text gives 0 for `=`, 1 for `<>` and `#VALUE!` for the others.
- Errors propagate: an operation or function whose inputs include an error gives the first error, reading left to right (ranges row by row, left to right within a row). Operands after the first error are not evaluated.

## Functions

Any other name is `#NAME?`; a wrong number of arguments is `#VALUE!`.

- `SUM`, `MIN`, `MAX`, `AVERAGE` and `COUNT` take any number of arguments: ranges, cell references and other expressions. Within ranges and references, numbers are used and empty and text cells are skipped. Any other argument must give a number: text is `#VALUE!` and an empty result is skipped. `SUM`, `MIN` and `MAX` of nothing are 0, `AVERAGE` of nothing is `#DIV/0!`, and `AVERAGE` is always a float. `COUNT` counts the numbers.
- `IF(cond, a, b)`: cond must be a number (empty counts as 0, text is `#VALUE!`); non-zero is true. Only the chosen branch is evaluated, so an error or a cycle in the other branch does not matter.
- `ABS(x)`.

## Cycles

A formula that needs its own value, directly or through other cells, is `#CYCLE!`, and so is any formula that needs a `#CYCLE!` cell. Once the cycle is broken, the cells compute normally again.
'''

SHEET_VISIBLE = '''from sheet import Sheet
s = Sheet()
s.set("A1", 2); s.set("A2", 3); s.set("B1", "=A1*A2+1")
assert s.get("B1") == 7
s.set("B2", "=SUM(A1:A2)")
assert s.get("B2") == 5
s.set("A1", 10)
assert s.get("B1") == 31
s.set("C1", "=IF(A1>5, 1, 2)")
assert s.get("C1") == 1
s.set("C2", "hello")
assert s.get("C2") == "hello" and s.get("D9") is None
print("visible tests passed")
'''

SHEET_PRE = ("from sheet import Sheet\nimport math, random\n_R = {}\nexec(%r, _R)\n" % SHEET_REF) + r'''
def _same(a, b):
    if isinstance(a, float) and isinstance(b, float):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)
    return type(a) is type(b) and a == b

def play(ops):
    m = Sheet(); ref = _R["Sheet"]()
    for i, op in enumerate(ops):
        if op[0] == "set":
            m.set(op[1], op[2]); ref.set(op[1], op[2])
        else:
            for c in op[1]:
                got = m.get(c); want = ref.get(c)
                assert _same(got, want), "step %d, %s: got %r, want %r" % (i, c, got, want)

_COLS = ["A", "B", "C", "Y", "Z", "AA", "AB"]
def _rref(r): return r.choice(_COLS) + str(r.randint(1, 5))
def _rexpr(r, d):
    x = r.random()
    if d <= 0 or x < 0.25:
        y = r.random()
        if y < 0.45: return _rref(r)
        if y < 0.8: return str(r.randint(0, 9))
        if y < 0.9: return str(r.randint(0, 9)) + ".5"
        return '"' + r.choice("ab") + '"'
    if x < 0.55:
        return _rexpr(r, d - 1) + r.choice(["+", "-", "*", "/", "+", "-", "*"]) + _rexpr(r, d - 1)
    if x < 0.6:
        return "(" + _rexpr(r, d - 1) + ")^" + str(r.randint(-1, 3))
    if x < 0.64:
        return str(r.randint(1, 3)) + "^" + str(r.randint(0, 2)) + "^" + str(r.randint(0, 2))
    if x < 0.68:
        return "-" + _rexpr(r, d - 1)
    if x < 0.82:
        args = [_rref(r) + ":" + _rref(r)]
        if r.random() < 0.4: args.append(_rexpr(r, d - 1))
        return r.choice(["SUM", "MIN", "MAX", "AVERAGE", "COUNT"]) + "(" + ", ".join(args) + ")"
    if x < 0.93:
        return "IF(" + _rexpr(r, d - 1) + r.choice(["<", ">", "=", "<>"]) + _rexpr(r, d - 1) + ", " + _rexpr(r, d - 1) + ", " + _rexpr(r, d - 1) + ")"
    return "ABS(" + _rexpr(r, d - 1) + ")"

def rnd(seed, n=50):
    r = random.Random(seed)
    cells = [c + str(i) for c in _COLS for i in range(1, 6)]
    ops = []
    for _ in range(n):
        x = r.random(); c = r.choice(cells)
        if x < 0.68: v = "=" + _rexpr(r, 3)
        elif x < 0.88: v = r.choice([r.randint(-20, 20), r.randint(0, 9) + 0.5])
        elif x < 0.94: v = r.choice(["a", "b", "x"])
        else: v = None
        ops.append(("set", c, v)); ops.append(("get", cells))
    play(ops)
'''

def _p(*ops):
    return "play(%r)" % (list(ops),)

def S(c, v): return ("set", c, v)
def G(*c): return ("get", list(c))

SHEET_CASES = [
 ("basic arithmetic", _p(S("A1", 2), S("B1", "=A1*3+1"), S("B2", "=(A1+1)*2-10/4"), G("B1", "B2"))),
 ("columns past Z", _p(S("A1", 1), S("AA1", 5), S("AB1", "=AA1+A1"), S("Z1", 2), S("B1", "=SUM(Y1:AB1)"), G("A1", "AA1", "AB1", "B1"))),
 ("wide range", _p(S("A1", 1), S("Z1", 10), S("AA1", 100), S("AD1", 1000), S("B2", "=SUM(A1:AD1)"), S("C2", "=COUNT(Z1:AZ1)"), G("B2", "C2"))),
 ("power is right-associative", _p(S("A1", "=2^3^2"), S("A2", "=2^2^-1"), G("A1", "A2"))),
 ("unary minus and power", _p(S("B1", 3), S("A1", "=-2^2"), S("A2", "=2^-1"), S("A3", "=-B1^2"), S("A4", "=(-2)^2"), S("A5", "=2*-B1"), G("A1", "A2", "A3", "A4", "A5"))),
 ("true division", _p(S("A1", "=7/2"), S("B1", 6), S("B2", 3), S("A2", "=B1/B2"), S("A3", "=-7/2"), G("A1", "A2", "A3"))),
 ("division by zero", _p(S("A1", "=1/0"), S("A2", "=1/A9"), S("A3", "=0^-1"), G("A1", "A2", "A3"))),
 ("chain update", _p(S("A1", 1), S("B1", "=A1+1"), S("C1", "=B1+1"), S("D1", "=C1*2"), G("D1"), S("A1", 10), G("B1", "C1", "D1"))),
 ("chain update, read only the end", _p(S("A1", 1), S("B1", "=A1+1"), S("C1", "=B1+1"), G("C1"), S("A1", 5), G("C1"))),
 ("range update", _p(S("A1", 1), S("A2", 2), S("A3", 3), S("B1", "=SUM(A1:A3)"), G("B1"), S("A2", 20), G("B1"))),
 ("range update into an empty cell", _p(S("A1", 1), S("A4", 4), S("B1", "=SUM(A1:A4)"), S("B2", "=MAX(A1:A4)"), G("B1", "B2"), S("A3", 50), G("B1", "B2"))),
 ("average skips empty and text", _p(S("A1", 2), S("A3", "x"), S("A4", 4), S("B1", "=AVERAGE(A1:A4)"), S("B2", "=AVERAGE(A1, A3, 6)"), G("B1", "B2"))),
 ("average of nothing", _p(S("A1", "t"), S("B1", "=AVERAGE(C1:C3)"), S("B2", "=AVERAGE(A1)"), G("B1", "B2"))),
 ("min and max of nothing", _p(S("B1", "=MIN(C1:C3)"), S("B2", "=MAX(C1:C3)"), S("B3", "=MIN(C1:C3)+1"), G("B1", "B2", "B3"))),
 ("IF is lazy", _p(S("A1", "=IF(1, 5, 1/0)"), S("A2", "=IF(0, B9/0, 7)"), S("A3", "=IF(0, \"x\"+1, 2)"), G("A1", "A2", "A3"))),
 ("IF avoids a cycle in the other branch", _p(S("A1", 1), S("B2", "=IF(A1>0, 1, B2)"), G("B2"), S("A1", 0), G("B2"))),
 ("cycle detected", _p(S("A1", "=B1"), S("B1", "=A1"), S("C1", "=A1+1"), S("D1", "=5"), G("A1", "B1", "C1", "D1"))),
 ("self reference", _p(S("A1", "=A1+1"), S("A2", "=SUM(A1:A3)"), G("A1", "A2"))),
 ("recovers after an error", _p(S("B1", 0), S("A1", "=1/B1"), G("A1"), S("B1", 4), G("A1"))),
 ("recovers after a text error", _p(S("B1", "x"), S("A1", "=B1*2"), S("C1", "=A1+1"), G("C1"), S("B1", 3), G("A1", "C1"))),
 ("recovers when a cycle is broken", _p(S("A1", "=B1"), S("B1", "=A1"), G("A1", "B1"), S("B1", 3), G("A1", "B1"))),
 ("text comparisons", _p(S("A1", "abc"), S("B1", "=A1=\"abc\""), S("B2", "=A1<\"abd\""), S("B3", "=A1=5"), S("B4", "=A1<>5"), G("B1", "B2", "B3", "B4"))),
 ("number against text ordering", _p(S("A1", "abc"), S("B1", "=A1<5"), S("B2", "=5>=A1"), G("B1", "B2"))),
 ("empty cell semantics", _p(S("B1", "=A9+1"), S("B2", "=A9=0"), S("B3", "=A9=\"\""), S("B4", "=A9"), S("B5", "=A9=A8"), G("A9", "B1", "B2", "B3", "B4", "B5"))),
 ("text in arithmetic and functions", _p(S("A1", "x"), S("B1", "=A1+1"), S("B2", "=SUM(A1, 2)"), S("B3", "=SUM(\"x\", 2)"), S("B4", "=ABS(A1)"), G("B1", "B2", "B3", "B4"))),
 ("first error wins", _p(S("A1", "x"), S("B1", "=1/0+A1"), S("B2", "=A1+1/0"), S("C1", "=1/0"), S("C2", "=FOO()"), S("B3", "=SUM(C1:C2)"), S("B4", "=SUM(C2, C1)"), G("B1", "B2", "B3", "B4"))),
 ("parse and name errors", _p(S("A1", "=1+"), S("A2", "=FOO(1)"), S("A3", "=SUM(A1:B2"), S("A4", "=B1:B2"), S("A5", "=1<2<3"), S("A6", "=IF(1, 2)"), G("A1", "A2", "A3", "A4", "A5", "A6"))),
 ("magnitude limit", _p(S("A1", "=10^101"), S("A2", "=10^100"), S("A3", "=(0-8)^(1/3)"), S("A4", "=2^0.5"), G("A1", "A2", "A3", "A4"))),
 ("clearing a cell", _p(S("A1", 5), S("B1", "=A1*2"), G("B1"), S("A1", None), G("A1", "B1"))),
 ("replacing a formula", _p(S("B1", 1), S("A1", "=B1*2"), G("A1"), S("A1", "=C1"), S("C1", 7), G("A1"), S("B1", 100), G("A1"), S("C1", 8), G("A1"))),
 ("int and float results", _p(S("A1", "=2+3"), S("A2", "=2^3"), S("A3", "=2*1.5"), S("A4", "=SUM(1, 2)"), S("A5", "=COUNT(1, 2.5)"), S("A6", "=AVERAGE(2, 4)"), G("A1", "A2", "A3", "A4", "A5", "A6"))),
]
SHEET_CASES += [(f"random workload {k}", f"rnd({1000 + k})") for k in range(8)]

SHEET_PROMPT = ("Users of this spreadsheet engine report several problems: values in columns after Z are wrong, some formulas give results that "
    "differ from README.md, results sometimes stay stale after a cell is edited, cells sometimes show #CYCLE! when there is no cycle, "
    "AVERAGE gives odd results and some sheets crash instead of showing an error value. There may be more bugs than these reports cover. "
    "Make the engine follow README.md exactly, keeping the Sheet API (set and get) unchanged.")
