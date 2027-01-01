"""The hidden tests: CASES holds (name, code), and PRE runs before the code of each. What SQLite answers is right."""

CASE_TIME = 15   # seconds
USERS = [
 {"id": 1, "name": "ann", "city": "gent", "age": 34},
 {"id": 2, "name": "bob", "city": "brugge", "age": 27},
 {"id": 3, "name": "cas", "city": "gent", "age": None},
 {"id": 4, "name": "dee", "age": 41},
 {"id": 5, "name": "eve", "city": "leuven", "age": 27},
 {"id": 6, "name": "fil", "city": "brugge", "age": 19},
 {"id": 7, "name": "gus", "city": "leuven"},
]
ORDERS = [
 {"oid": 10, "uid": 1, "amount": 120, "status": "paid"},
 {"oid": 11, "uid": 1, "amount": 35, "status": "open"},
 {"oid": 12, "uid": 2, "amount": 80, "status": "paid"},
 {"oid": 13, "uid": 3, "amount": None, "status": "open"},
 {"oid": 14, "uid": 5, "amount": 15.5, "status": "paid"},
 {"oid": 15, "uid": 5, "amount": 64, "status": "refund"},
 {"oid": 16, "uid": 9, "amount": 20, "status": "paid"},
 {"oid": 17, "uid": 2, "amount": 7, "status": "paid"},
]
TABLES_SRC = "USERS = %r\nORDERS = %r\nT = {'users': USERS, 'orders': ORDERS}\n" % (USERS, ORDERS)
DB_SRC = r'''
import sqlite3
def _db(rev=False):
    con = sqlite3.connect(":memory:")
    for name, rows in T.items():
        cols = []
        for r in rows:
            for k in r:
                if k not in cols: cols.append(k)
        con.execute("CREATE TABLE %s (%s)" % (name, ", ".join(cols)))
        for r in (rows[::-1] if rev else rows):
            con.execute("INSERT INTO %s VALUES (%s)" % (name, ",".join("?" * len(cols))), [r.get(c) for c in cols])
    return con
def _sql(q, rev=False):
    cur = _db(rev).execute(q)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, row)) for row in cur.fetchall()]
'''
PRE = "from executor import run\n" + TABLES_SRC + DB_SRC + r'''
def _same(a, b):
    if type(a) is not type(b): return False
    if isinstance(a, dict): return list(a) == list(b) and all(_same(a[k], b[k]) for k in a)
    return a == b
def chk(q):
    want = _sql(q)
    got = run(q, T)
    assert isinstance(got, list), "result is not a list"
    if " ORDER BY " in q.upper():
        ok = len(got) == len(want) and all(_same(x, y) for x, y in zip(got, want))
    else:
        k = lambda r: repr(list(r.items()))
        ok = len(got) == len(want) and all(_same(x, y) for x, y in zip(sorted(got, key=k), sorted(want, key=k)))
    assert ok, "got %r, want %r" % (got[:5], want[:5])
def bad(q):
    try:
        run(q, T)
    except SyntaxError:
        return
    raise AssertionError("no SyntaxError for " + q)
'''
GROUPS = [
 ("NULL in WHERE", ["SELECT name FROM users WHERE age > 30", "SELECT name FROM users WHERE NOT age > 30"]),
 ("IS NULL and IS NOT NULL", ["SELECT name FROM users WHERE city IS NULL", "SELECT name FROM users WHERE city IS NOT NULL AND age < 30 ORDER BY name"]),
 ("three-valued OR", ["SELECT name FROM users WHERE age > 30 OR city = 'gent' ORDER BY id"]),
 ("three-valued NOT", ["SELECT name FROM users WHERE NOT (age > 30 OR city = 'gent') ORDER BY id"]),
 ("NULLs first ascending", ["SELECT name FROM users ORDER BY age, id"]),
 ("NULLs last descending", ["SELECT name FROM users ORDER BY city DESC, name"]),
 ("SELECT * fills NULL", ["SELECT * FROM users WHERE id = 4", "SELECT * FROM orders WHERE oid > 15 ORDER BY oid"]),
 ("arithmetic with alias", ["SELECT name, age * 2 + 1 AS x FROM users WHERE age IS NOT NULL ORDER BY x DESC, name"]),
 ("integer division truncates", ["SELECT oid, amount / 3 AS third, -amount / 3 AS neg FROM orders WHERE amount IS NOT NULL ORDER BY oid"]),
 ("division by zero is NULL", ["SELECT oid, amount / (uid - uid) AS z FROM orders ORDER BY oid"]),
 ("arithmetic precedence", ["SELECT oid, amount - 10 * 2 - 5 AS v, (amount - 10) * 2 AS w FROM orders WHERE oid < 13 ORDER BY oid"]),
 ("decimal literals", ["SELECT oid FROM orders WHERE amount > 15.25 AND amount < 64 ORDER BY oid", "SELECT oid, amount * 0.5 AS half FROM orders WHERE oid = 12"]),
 ("IN and NOT IN", ["SELECT oid FROM orders WHERE status IN ('open', 'refund') ORDER BY oid", "SELECT oid FROM orders WHERE uid NOT IN (1, 2) ORDER BY oid"]),
 ("not equal forms", ["SELECT oid FROM orders WHERE status != 'paid' ORDER BY oid", "SELECT oid FROM orders WHERE status <> 'paid' AND amount <> 64 ORDER BY oid"]),
 ("aggregates over a table", ["SELECT COUNT(*) AS n, COUNT(age) AS with_age, SUM(age) AS total, MIN(age) AS lo, MAX(age) AS hi, AVG(age) AS mean FROM users"]),
 ("aggregates over no rows", ["SELECT COUNT(*) AS n, SUM(amount) AS s, MAX(amount) AS m, AVG(amount) AS a FROM orders WHERE amount > 1000"]),
 ("GROUP BY", ["SELECT status, COUNT(*) AS n, SUM(amount) AS total FROM orders GROUP BY status ORDER BY status"]),
 ("GROUP BY with a NULL group", ["SELECT city, COUNT(*) AS n FROM users GROUP BY city ORDER BY city", "SELECT city, MAX(age) AS oldest FROM users GROUP BY city"]),
 ("HAVING", ["SELECT city, AVG(age) AS a FROM users GROUP BY city HAVING COUNT(*) >= 2 ORDER BY a DESC"]),
 ("ORDER BY an aggregate", ["SELECT uid, SUM(amount) AS s FROM orders GROUP BY uid ORDER BY SUM(amount) DESC LIMIT 3"]),
 ("COUNT DISTINCT", ["SELECT COUNT(DISTINCT city) AS c, COUNT(DISTINCT age) AS a FROM users"]),
 ("GROUP BY two columns", ["SELECT uid, status, COUNT(*) AS n FROM orders GROUP BY uid, status ORDER BY uid, status"]),
 ("expressions inside aggregates", ["SELECT SUM(amount * 2) AS d, MAX(amount - uid) AS m FROM orders"]),
 ("DISTINCT", ["SELECT DISTINCT city FROM users ORDER BY city", "SELECT DISTINCT status, uid FROM orders WHERE uid < 5"]),
 ("LIMIT and OFFSET", ["SELECT oid FROM orders ORDER BY amount DESC, oid LIMIT 3 OFFSET 2", "SELECT oid FROM orders ORDER BY oid LIMIT 2 OFFSET 7"]),
 ("inner join", ["SELECT u.name, o.amount FROM users u JOIN orders o ON o.uid = u.id WHERE o.status = 'paid' ORDER BY o.oid"]),
 ("left join", ["SELECT u.name, o.oid FROM users u LEFT JOIN orders o ON o.uid = u.id ORDER BY u.id, o.oid"]),
 ("left join anti-join", ["SELECT u.name FROM users u LEFT JOIN orders o ON o.uid = u.id WHERE o.oid IS NULL ORDER BY u.name"]),
 ("join with GROUP BY", ["SELECT u.city, COUNT(o.oid) AS n, SUM(o.amount) AS total FROM users u LEFT JOIN orders o ON o.uid = u.id GROUP BY u.city ORDER BY u.city"]),
 ("join without aliases", ["SELECT name, amount FROM users JOIN orders ON uid = id WHERE amount > 50 ORDER BY amount"]),
 ("left join with extra ON condition", ["SELECT u.name, o.oid FROM users u LEFT JOIN orders o ON o.uid = u.id AND o.status = 'paid' ORDER BY u.id, o.oid"]),
 ("output names", ["SELECT o.oid, u.name AS who FROM orders o JOIN users u ON u.id = o.uid WHERE o.amount < 30 ORDER BY o.oid"]),
 ("keywords are case-insensitive", ["select name from users where age is not null and city in ('gent', 'leuven') order by name desc"]),
]
CASES = [(name, "\n".join("chk(%r)" % q for q in qs)) for name, qs in GROUPS]
CASES.append(("syntax errors", "\n".join("bad(%r)" % q for q in [
    "SELECT FROM users", "SELECT name FROM users WHERE", "SELECT name FROM users ORDER BY",
    "SELECT name FROM users LIMIT x", "SELECT name FROM users GROUP name", "SELECT name users"])))
