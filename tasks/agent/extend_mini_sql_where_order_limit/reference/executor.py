from parser import parse
OPS = {"=": lambda a, b: a == b, "!=": lambda a, b: a != b, ">": lambda a, b: a > b, "<": lambda a, b: a < b, ">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b}

def test(node, row):
    if node[0] == "AND": return test(node[1], row) and test(node[2], row)
    if node[0] == "OR": return test(node[1], row) or test(node[2], row)
    if node[0] == "NOT": return not test(node[1], row)
    _, col, op, val = node
    return col in row and OPS[op](row[col], val)

def run(q, tables):
    """Run a query against tables, a dict of table name to list of row dicts. Returns a list of dicts."""
    a = parse(q)
    rows = [r for r in tables[a["table"]] if a["where"] is None or test(a["where"], r)]
    for c, d in reversed(a["order"]):
        have = [r for r in rows if c in r]; miss = [r for r in rows if c not in r]
        have.sort(key=lambda r: r[c], reverse=d)
        rows = have + miss
    if a["limit"] is not None:
        rows = rows[:a["limit"]]
    if a["cols"] is None:
        return [dict(r) for r in rows]
    return [{c: r.get(c) for c in a["cols"]} for r in rows]
