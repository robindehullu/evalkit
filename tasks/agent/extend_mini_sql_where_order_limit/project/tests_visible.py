from executor import run
T = {"t": [{"a": 1, "b": "x"}, {"a": 2, "b": "y"}, {"a": 3, "b": "x"}]}
assert run("SELECT a FROM t WHERE b = 'x'", T) == [{"a": 1}, {"a": 3}]
assert run("SELECT * FROM t WHERE a > 2", T) == [{"a": 3, "b": "x"}]
assert run("SELECT a FROM t ORDER BY a DESC LIMIT 1", T) == [{"a": 3}]
print("visible tests passed")
