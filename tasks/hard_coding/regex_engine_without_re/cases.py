"""The hidden tests: CASES holds (name, code), and PRE runs before the code of each."""

PRE = "from solution import *\n"
REGEX_PATS = ["a*b","(ab)+c?","a|b|cd","[abc]+","[a-c]x[^y]","(a|b)*abb",".*","a.c","\\.\\*","(x?)(y?)z","[^a-c]*","a+b+","(a|ab)(c|bcd)","((a))*","a?a?a?aaa","[a\\-c]+","x|","(|a)b"]
REGEX_STR = ["","a","b","ab","abc","aab","abb","abababb","c","cd","xyz","z","yz","xz","aa","aaa","aaaa","ababc","abcd",".*","a.c","axc","d","-","a-c","xq","bbabb","x"]
CASES = [(f"pattern {p}", f"import re\nfor s in {REGEX_STR!r}:\n    assert match({p!r},s)==bool(re.fullmatch({p!r},s)),s") for p in REGEX_PATS]
CASES += [
 ("no exponential blowup on (a|a)*b", 'assert match("(a|a)*b","a"*40+"c") is False'),
 ("no exponential blowup on (a*)*b", 'assert match("(a*)*b","a"*40) is False'),
 ("long linear input", 'assert match("(ab|cd)*e","abcd"*5000+"e") is True'),
 ("full match only", 'assert match("a","aa") is False\nassert match("a*","b") is False'),
]
