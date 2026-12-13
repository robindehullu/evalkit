import json
import re


def _lines(t): return [l for l in t.strip().splitlines() if l.strip()]


def i_dns(t): return len(t.split())<30 and t==t.lower() and "," not in t


check = i_dns
