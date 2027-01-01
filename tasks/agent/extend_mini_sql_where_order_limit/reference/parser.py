from tokenizer import tokenize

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
    a = {"cols": cols, "table": table, "where": where, "order": [], "limit": None}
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
        raise SyntaxError(f"unexpected {p.peek()[1]}")
    return a

def parse_where(p):
    left = parse_and(p)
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

def parse_cmp(p):
    col = p.expect("ID")
    op = p.expect("OP")
    k, v = p.next()
    if k not in ("NUM", "STR"):
        raise SyntaxError("expected a value")
    return ("CMP", col, op, v)
