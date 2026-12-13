import json
import re


def _lines(t): return [l for l in t.strip().splitlines() if l.strip()]


def i_cap(t):
    l=_lines(t); return len(l)==5 and l==sorted(l,key=str.lower) and all(re.fullmatch(r"[^\W\d_][^\W\d_ '\-]*(?:[ '\-][^\W\d_]+)*",x.strip()) for x in l)


check = i_cap
