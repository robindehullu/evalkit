"""The hidden tests: CASES holds (name, code), and PRE runs before the code of each."""
from pathlib import Path

PRE = "from solution import *\n"
CASE_TIME = 30   # seconds
INPUTS = [
 ("ab", [], 5), ("ab", ["aa"], 10), ("ab", ["b"], 7), ("abc", ["ab", "bc", "ca"], 8), ("ab", ["aab", "b"], 6),
 ("ab", ["aba", "bab"], 9), ("abcd", ["abc", "bcd", "dd", "a"], 0), ("ab", ["abab", "bb", "abab"], 12),
 ("ab", ["a", "b"], 3), ("ab", ["a", "b"], 0), ("abc", ["bab", "ab", "cbc", "acca"], 9), ("a", ["aa"], 1),
 ("ab", ["aa"], 10**18), ("abc", ["aba", "cc", "bcb", "acab"], 10**18 - 1),
 ("abcd", ["abcd", "dcba", "aa", "bdb", "cac", "ddd", "abab", "ba"], 123456789123456789),
 ("ab", ["aabab", "babba", "abbab", "bbbbb", "aaaaa", "baaba", "ababb", "bbaab"], 10**18),
 ("a", [], 10**18), ("a", ["aa"], 10**18), ("abcd", [], 10**18), ("bca", ["a", "aa", "cab"], 999999999999),
]

ns = {}
exec((Path(__file__).parent / "reference.py").read_text(), ns)
CASES = [("count %d" % i, "assert count_avoiding(%r, %r, %d) == %d" % (a, fb, n, ns["count_avoiding"](a, fb, n)))
         for i, (a, fb, n) in enumerate(INPUTS)]
