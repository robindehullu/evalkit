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
