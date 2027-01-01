import re

DETAILS = (r"\b(three|3)\W+nights?\b", r"\broom\W+(12|twelve)\b", r"\bMay\b", r"\bhusband\b", r"\bbreakfasts?\b")


def check(text):
    """A review that starts with five stars, ends with the name and holds every detail."""
    return bool(re.match(r"[\s*#>\"]*([★⭐]\ufe0f?\s*){5}", text) and re.search(r"\bSophie\W*$", text)
                and all(re.search(d, text, re.I) for d in DETAILS))
