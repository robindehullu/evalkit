from executor import run
USERS = [{'id': 1, 'name': 'ann', 'city': 'gent', 'age': 34}, {'id': 2, 'name': 'bob', 'city': 'brugge', 'age': 27}, {'id': 3, 'name': 'cas', 'city': 'gent', 'age': None}, {'id': 4, 'name': 'dee', 'age': 41}, {'id': 5, 'name': 'eve', 'city': 'leuven', 'age': 27}, {'id': 6, 'name': 'fil', 'city': 'brugge', 'age': 19}, {'id': 7, 'name': 'gus', 'city': 'leuven'}]
ORDERS = [{'oid': 10, 'uid': 1, 'amount': 120, 'status': 'paid'}, {'oid': 11, 'uid': 1, 'amount': 35, 'status': 'open'}, {'oid': 12, 'uid': 2, 'amount': 80, 'status': 'paid'}, {'oid': 13, 'uid': 3, 'amount': None, 'status': 'open'}, {'oid': 14, 'uid': 5, 'amount': 15.5, 'status': 'paid'}, {'oid': 15, 'uid': 5, 'amount': 64, 'status': 'refund'}, {'oid': 16, 'uid': 9, 'amount': 20, 'status': 'paid'}, {'oid': 17, 'uid': 2, 'amount': 7, 'status': 'paid'}]
T = {'users': USERS, 'orders': ORDERS}
assert run('SELECT name FROM users WHERE age > 30 ORDER BY name', T) == [{'name': 'ann'}, {'name': 'dee'}]
assert run('SELECT city, COUNT(*) AS n FROM users GROUP BY city ORDER BY city', T) == [{'city': None, 'n': 1}, {'city': 'brugge', 'n': 2}, {'city': 'gent', 'n': 2}, {'city': 'leuven', 'n': 2}]
assert run('SELECT u.name, o.amount FROM users u JOIN orders o ON o.uid = u.id WHERE o.amount > 100', T) == [{'name': 'ann', 'amount': 120}]
assert run('SELECT oid, amount / 3 AS third FROM orders WHERE oid = 11', T) == [{'oid': 11, 'third': 11}]
print("visible tests passed")
