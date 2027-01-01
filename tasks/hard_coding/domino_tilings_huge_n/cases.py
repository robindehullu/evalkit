"""The hidden tests: CASES holds (name, code), and PRE runs before the code of each."""
from pathlib import Path

PRE = "from solution import *\n"
CASE_TIME = 25   # seconds
SIZES = [(2, 10), (3, 1), (3, 2), (4, 4), (6, 6), (2, 10**18), (3, 10**18), (4, 10**18), (4, 123456789012345), (5, 10**15), (5, 10**15 + 1), (6, 1000), (1, 10**18), (1, 10**18 + 1)]
KNOWN = {(2, 10): 89, (3, 1): 0, (3, 2): 3, (4, 4): 36, (6, 6): 6728}   # checked by hand

ns = {}
exec((Path(__file__).parent / "reference.py").read_text(), ns)
COUNTS = {size: ns["count_tilings"](*size) for size in SIZES}
assert all(COUNTS[size] == n for size, n in KNOWN.items())
CASES = [(f"tilings {m}x{n}", f"assert count_tilings({m},{n})=={v}") for (m, n), v in COUNTS.items()]
