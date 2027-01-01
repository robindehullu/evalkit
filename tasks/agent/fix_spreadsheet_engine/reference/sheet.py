import math, re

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
