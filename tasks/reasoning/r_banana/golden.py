import itertools
print(sum(1 for p in set(itertools.permutations("BANANA")) if "AA" not in "".join(p)))
