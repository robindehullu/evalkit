import json
import re


def _lines(t): return [l for l in t.strip().splitlines() if l.strip()]


def i_twelve(t): return len(t.split())==12


check = i_twelve
