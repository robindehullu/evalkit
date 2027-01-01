"""The hidden tests: CASES holds (name, code), and PRE runs before the code of each. The reference's answers are right."""
import random
from pathlib import Path

CASE_TIME = 20   # seconds
REFERENCE = (Path(__file__).parent / "reference" / "sheet.py").read_text()
PRE = ("from sheet import Sheet\nimport math, random\n_R = {}\nexec(%r, _R)\n" % REFERENCE) + r'''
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

CASES = [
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
CASES += [(f"random workload {k}", f"rnd({1000 + k})") for k in range(8)]
