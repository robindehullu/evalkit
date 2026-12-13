import json
import re


def _lines(t): return [l for l in t.strip().splitlines() if l.strip()]


def i_json(t):
    try: d=json.loads(t.strip())
    except Exception: return False
    return isinstance(d,dict) and set(d)=={"name","age","tags"} and isinstance(d["tags"],list) and len(d["tags"])==3 and all(isinstance(x,str) and x==x.lower() for x in d["tags"]) and isinstance(d["age"],int)


check = i_json
