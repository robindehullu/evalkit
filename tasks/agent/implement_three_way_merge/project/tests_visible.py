from merge3 import merge3
assert merge3(["a"], ["a"], ["a"]) == (["a"], False)
assert merge3(["a", "b", "c"], ["A", "b", "c"], ["a", "b", "C"]) == (["A", "b", "C"], False)
print("visible tests passed")
