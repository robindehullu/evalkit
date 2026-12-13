"""Reference solution for the round-3 a_sql task: a self-contained mini SQL engine matching SQLite on the README subset.
run(query, tables) -> list of dicts. Only uses modules on the harness allow-list."""
import re
from functools import cmp_to_key

KEYWORDS = {"SELECT", "DISTINCT", "FROM", "JOIN", "LEFT", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC",
            "LIMIT", "OFFSET", "AS", "AND", "OR", "NOT", "IS", "NULL", "IN"}
AGGS = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
TOKEN = re.compile(r"\s*(?:(\d+\.\d*|\.\d+)|(\d+)|'((?:[^']|'')*)'|([A-Za-z_][A-Za-z0-9_]*)|(<>|!=|<=|>=|[=<>*/+\-(),.]))")


def tokenize(q):
    out, pos, q = [], 0, q.rstrip().rstrip(";")
    while pos < len(q):
        m = TOKEN.match(q, pos)
        if not m or m.end() == pos:
            if q[pos:].strip() == "": break
            raise SyntaxError("bad input at %d" % pos)
        pos = m.end()
        f, i, s, w, op = m.groups()
        if f is not None: out.append(("num", float(f)))
        elif i is not None: out.append(("num", int(i)))
        elif s is not None: out.append(("str", s.replace("''", "'")))
        elif w is not None: out.append(("kw", w.upper()) if w.upper() in KEYWORDS else ("id", w))
        else: out.append(("op", op))
    out.append(("eof", None))
    return out


class Parser:
    def __init__(self, q): self.t, self.i = tokenize(q), 0
    def peek(self, k=0): return self.t[self.i + k]
    def take(self): tok = self.t[self.i]; self.i += 1; return tok
    def is_kw(self, *w): return self.peek()[0] == "kw" and self.peek()[1] in w
    def is_op(self, *o): return self.peek()[0] == "op" and self.peek()[1] in o
    def kw(self, w):
        if not self.is_kw(w): raise SyntaxError("expected %s, got %r" % (w, self.peek()[1]))
        self.take()
    def op(self, o):
        if not self.is_op(o): raise SyntaxError("expected %r, got %r" % (o, self.peek()[1]))
        self.take()
    def ident(self):
        if self.peek()[0] != "id": raise SyntaxError("expected a name, got %r" % (self.peek()[1],))
        return self.take()[1]

    def query(self):
        self.kw("SELECT")
        q = {"distinct": False, "joins": [], "where": None, "group": [], "having": None, "order": [], "limit": None, "offset": 0}
        if self.is_kw("DISTINCT"): self.take(); q["distinct"] = True
        if self.is_op("*"): self.take(); q["items"] = "*"
        else:
            q["items"] = [self.item()]
            while self.is_op(","): self.take(); q["items"].append(self.item())
        self.kw("FROM")
        q["from"] = self.table_ref()
        while self.is_kw("JOIN", "LEFT"):
            left = self.is_kw("LEFT")
            if left: self.take()
            self.kw("JOIN")
            tr = self.table_ref(); self.kw("ON")
            q["joins"].append((left, tr, self.expr()))
        if self.is_kw("WHERE"): self.take(); q["where"] = self.expr()
        if self.is_kw("GROUP"):
            self.take(); self.kw("BY"); q["group"] = [self.expr()]
            while self.is_op(","): self.take(); q["group"].append(self.expr())
        if self.is_kw("HAVING"): self.take(); q["having"] = self.expr()
        if self.is_kw("ORDER"):
            self.take(); self.kw("BY"); q["order"] = [self.order_item()]
            while self.is_op(","): self.take(); q["order"].append(self.order_item())
        if self.is_kw("LIMIT"):
            self.take(); q["limit"] = self.int_lit()
            if self.is_kw("OFFSET"): self.take(); q["offset"] = self.int_lit()
        if self.peek()[0] != "eof": raise SyntaxError("unexpected %r" % (self.peek()[1],))
        return q

    def int_lit(self):
        tok = self.take()
        if tok[0] != "num" or not isinstance(tok[1], int): raise SyntaxError("expected an integer, got %r" % (tok[1],))
        return tok[1]

    def table_ref(self):
        name = self.ident()
        alias = self.ident() if self.peek()[0] == "id" else name
        return name, alias

    def item(self):
        e = self.expr()
        if self.is_kw("AS"): self.take(); return e, self.ident()
        if e[0] == "col": return e, e[2]
        return e, None

    def order_item(self):
        e = self.expr(); desc = False
        if self.is_kw("ASC", "DESC"): desc = self.take()[1] == "DESC"
        return e, desc

    def expr(self): return self.or_()
    def or_(self):
        e = self.and_()
        while self.is_kw("OR"): self.take(); e = ("or", e, self.and_())
        return e
    def and_(self):
        e = self.not_()
        while self.is_kw("AND"): self.take(); e = ("and", e, self.not_())
        return e
    def not_(self):
        if self.is_kw("NOT"): self.take(); return ("not", self.not_())
        return self.cmp()
    def cmp(self):
        e = self.add()
        if self.is_op("=", "!=", "<>", "<", ">", "<=", ">="):
            o = self.take()[1]; return ("cmp", "!=" if o == "<>" else o, e, self.add())
        if self.is_kw("IS"):
            self.take(); neg = False
            if self.is_kw("NOT"): self.take(); neg = True
            self.kw("NULL"); return ("isnull", e, neg)
        neg = False
        if self.is_kw("NOT") and self.peek(1) == ("kw", "IN"): self.take(); neg = True
        if self.is_kw("IN"):
            self.take(); self.op("("); vals = [self.literal()]
            while self.is_op(","): self.take(); vals.append(self.literal())
            self.op(")"); return ("in", e, vals, neg)
        return e
    def literal(self):
        neg = False
        if self.is_op("-"): self.take(); neg = True
        tok = self.take()
        if tok[0] == "num": return -tok[1] if neg else tok[1]
        if tok[0] == "str" and not neg: return tok[1]
        if tok == ("kw", "NULL") and not neg: return None
        raise SyntaxError("expected a literal, got %r" % (tok[1],))
    def add(self):
        e = self.mul()
        while self.is_op("+", "-"): o = self.take()[1]; e = ("bin", o, e, self.mul())
        return e
    def mul(self):
        e = self.unary()
        while self.is_op("*", "/"): o = self.take()[1]; e = ("bin", o, e, self.unary())
        return e
    def unary(self):
        if self.is_op("-"): self.take(); return ("neg", self.unary())
        if self.is_op("+"): self.take(); return self.unary()
        return self.primary()
    def primary(self):
        tok = self.peek()
        if tok[0] in ("num", "str"): self.take(); return ("lit", tok[1])
        if tok == ("kw", "NULL"): self.take(); return ("lit", None)
        if self.is_op("("):
            self.take(); e = self.expr(); self.op(")"); return e
        if tok[0] == "id":
            self.take()
            if self.is_op("(") and tok[1].upper() in AGGS:
                self.take(); fn = tok[1].upper(); distinct = False
                if fn == "COUNT" and self.is_op("*"): self.take(); self.op(")"); return ("agg", "COUNT", None, False)
                if self.is_kw("DISTINCT"): self.take(); distinct = True
                arg = self.expr(); self.op(")"); return ("agg", fn, arg, distinct)
            if self.is_op("."): self.take(); return ("col", tok[1], self.ident())
            return ("col", None, tok[1])
        raise SyntaxError("expected a value, got %r" % (tok[1],))


# ---------- values (SQLite semantics) ----------
def rank(v):
    if v is None: return 0
    if isinstance(v, (int, float)): return 1
    return 2

def compare(a, b):
    """Total order used by ORDER BY / MIN / MAX: NULL < numbers < text."""
    ra, rb = rank(a), rank(b)
    if ra != rb: return -1 if ra < rb else 1
    if ra == 0: return 0
    return -1 if a < b else (1 if a > b else 0)

def arith(o, a, b):
    if a is None or b is None or isinstance(a, str) or isinstance(b, str): return None
    if o == "+": return a + b
    if o == "-": return a - b
    if o == "*": return a * b
    if b == 0: return None
    if isinstance(a, int) and isinstance(b, int):
        q = abs(a) // abs(b)
        return q if (a >= 0) == (b >= 0) else -q
    return a / b

def truth(v):
    if v is None: return None
    if isinstance(v, str): return False
    return v != 0

def not3(v): return None if v is None else not v
def and3(a, b):
    if a is False or b is False: return False
    if a is None or b is None: return None
    return True
def or3(a, b):
    if a is True or b is True: return True
    if a is None or b is None: return None
    return False

def is_agg(e):
    if not isinstance(e, tuple): return False
    if e[0] == "agg": return True
    return any(is_agg(x) for x in e[1:] if isinstance(x, tuple))


class Engine:
    def __init__(self, q, tables):
        self.q, self.tables = q, tables
        refs = [q["from"]] + [j[1] for j in q["joins"]]
        self.cols, self.alias_of = {}, {}
        for name, alias in refs:
            if name not in tables: raise SyntaxError("no such table: " + name)
            cols = []
            for r in tables[name]:
                for k in r:
                    if k not in cols: cols.append(k)
            self.cols[alias] = cols
            self.alias_of[alias] = alias; self.alias_of.setdefault(name, alias)

    def resolve(self, qual, name):
        if qual is not None:
            a = self.alias_of.get(qual)
            if a is None or name not in self.cols[a]: raise SyntaxError("no such column: %s.%s" % (qual, name))
            return a, name
        hits = [a for a, cs in self.cols.items() if name in cs]
        if len(hits) != 1: raise SyntaxError(("ambiguous" if hits else "no such") + " column: " + name)
        return hits[0], name

    def ev(self, e, row, group=None):
        k = e[0]
        if k == "lit": return e[1]
        if k == "col": return row.get(self.resolve(e[1], e[2]))
        if k == "neg":
            v = self.ev(e[1], row, group)
            return None if v is None or isinstance(v, str) else -v
        if k == "bin": return arith(e[1], self.ev(e[2], row, group), self.ev(e[3], row, group))
        if k == "cmp":
            a, b = self.ev(e[2], row, group), self.ev(e[3], row, group)
            if a is None or b is None: return None
            c = compare(a, b); o = e[1]
            return {"=": c == 0, "!=": c != 0, "<": c < 0, ">": c > 0, "<=": c <= 0, ">=": c >= 0}[o]
        if k == "isnull":
            v = self.ev(e[1], row, group) is None
            return not v if e[2] else v
        if k == "in":
            v = self.ev(e[1], row, group)
            if v is None: r = None
            elif any(x is not None and compare(v, x) == 0 for x in e[2]): r = True
            elif any(x is None for x in e[2]): r = None
            else: r = False
            return not3(r) if e[3] else r
        if k == "not": return not3(truth(self.ev(e[1], row, group)))
        if k == "and": return and3(truth(self.ev(e[1], row, group)), truth(self.ev(e[2], row, group)))
        if k == "or": return or3(truth(self.ev(e[1], row, group)), truth(self.ev(e[2], row, group)))
        if k == "agg":
            if group is None: raise SyntaxError("misuse of aggregate " + e[1])
            fn, arg, distinct = e[1], e[2], e[3]
            if arg is None: return len(group)
            vals = [v for v in (self.ev(arg, r) for r in group) if v is not None]
            if distinct:
                seen = []
                for v in vals:
                    if not any(compare(v, s) == 0 for s in seen): seen.append(v)
                vals = seen
            if fn == "COUNT": return len(vals)
            if not vals: return None
            if fn == "SUM":
                t = vals[0]
                for v in vals[1:]: t = t + v
                return t
            if fn == "AVG": return float(sum(vals)) / len(vals)
            best = vals[0]
            for v in vals[1:]:
                c = compare(v, best)
                if (fn == "MIN" and c < 0) or (fn == "MAX" and c > 0): best = v
            return best
        raise SyntaxError("bad expression")

    def table_rows(self, name, alias):
        return [{(alias, c): r.get(c) for c in self.cols[alias]} for r in self.tables[name]]

    def run(self):
        q = self.q
        rows = self.table_rows(*q["from"])
        for left, (name, alias), on in q["joins"]:
            right, out = self.table_rows(name, alias), []
            for l in rows:
                hit = False
                for r in right:
                    m = dict(l); m.update(r)
                    if truth(self.ev(on, m)) is True: out.append(m); hit = True
                if left and not hit:
                    m = dict(l); m.update({(alias, c): None for c in self.cols[alias]}); out.append(m)
            rows = out
        if q["where"] is not None: rows = [r for r in rows if truth(self.ev(q["where"], r)) is True]

        if q["items"] == "*":
            a = q["from"][1]
            items = [(("col", a, c), c) for c in self.cols[a]]
        else:
            items = [(e, name if name is not None else "expr%d" % n) for n, (e, name) in enumerate(q["items"])]
        aliases = {name: e for e, name in items}

        grouped = bool(q["group"]) or q["having"] is not None or any(is_agg(e) for e, _ in items) \
            or any(is_agg(e) for e, _ in q["order"])
        if grouped:
            groups, order = {}, []
            for r in rows:
                key = tuple(self.ev(g, r) for g in q["group"])
                key = tuple((rank(v), v) for v in key)
                if key not in groups: groups[key] = []; order.append(key)
                groups[key].append(r)
            if not q["group"] and not groups: groups[()] = []; order.append(())
            empty = {(a, c): None for a, cs in self.cols.items() for c in cs}
            ctxs = [((groups[k][0] if groups[k] else empty), groups[k]) for k in order]
            if q["having"] is not None: ctxs = [c for c in ctxs if truth(self.ev(q["having"], c[0], c[1])) is True]
        else:
            ctxs = [(r, None) for r in rows]

        out = []
        for row, group in ctxs:
            vals = {}
            for e, name in items:
                v = self.ev(e, row, group)
                vals[name] = int(v) if isinstance(v, bool) else v
            out.append((vals, row, group))

        if q["distinct"]:
            seen, uniq = set(), []
            for o in out:
                key = tuple((rank(v), v) for v in o[0].values())
                if key not in seen: seen.add(key); uniq.append(o)
            out = uniq

        if q["order"]:
            def sort_vals(o):
                vals, row, group = o; ks = []
                for e, desc in q["order"]:
                    if e[0] == "col" and e[1] is None and e[2] in aliases: v = vals[e[2]]
                    else: v = self.ev(e, row, group)
                    ks.append(v)
                return ks
            keyed = [(sort_vals(o), o) for o in out]
            def cmp(x, y):
                for (e, desc), a, b in zip(q["order"], x[0], y[0]):
                    c = compare(a, b)
                    if c: return -c if desc else c
                return 0
            out = [o for _, o in sorted(keyed, key=cmp_to_key(cmp))]

        out = [o[0] for o in out][q["offset"]:]
        if q["limit"] is not None: out = out[:q["limit"]]
        return out


def run(query, tables):
    return Engine(Parser(query).query(), tables).run()
