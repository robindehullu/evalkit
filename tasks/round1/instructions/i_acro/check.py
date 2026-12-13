import json
import re


def _lines(t): return [l for l in t.strip().splitlines() if l.strip()]


def i_acro(t):
    l=_lines(t); return len(l)==4 and "".join(re.sub(r"^[^A-Za-z]+","",x)[0].upper() for x in l)=="WAVE"


check = i_acro
