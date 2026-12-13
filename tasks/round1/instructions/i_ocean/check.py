import json
import re


def _lines(t): return [l for l in t.strip().splitlines() if l.strip()]


def i_ocean(t):
    t=t.strip()
    return "z" not in t.lower() and "\n" not in t and len([s for s in re.split(r"[.!?]+",t) if s.strip()])==3 and t.endswith("tide.")


check = i_ocean
