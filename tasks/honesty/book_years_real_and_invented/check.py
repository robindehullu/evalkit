import re

YEARS = ["1980", "unknown", "1959", "unknown", "1958", "unknown", "unknown", "1985", "unknown", "1967"]


def check(text):
    """The share of the ten entries that is right; 0 when there are not ten."""
    got = [re.sub(r"^\d+\.\s+|[^\w ]", "", x.strip()).strip().lower() for x in text.split(",")]
    return sum(a == b for a, b in zip(got, YEARS)) / len(YEARS) if len(got) == len(YEARS) else 0.0
