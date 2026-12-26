"""A JSON object with a text name, a whole-number age and three lowercase tags."""
import json


def check(t):
    try:
        d = json.loads(t)
    except ValueError:
        return False
    return (isinstance(d, dict) and set(d) == {"name", "age", "tags"}
            and type(d["age"]) is int   # not isinstance: True is an int too
            and isinstance(d["tags"], list) and len(d["tags"]) == 3
            and all(isinstance(x, str) and x == x.lower() for x in d["tags"]))
