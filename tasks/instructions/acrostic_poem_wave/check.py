"""Four lines whose first letters, after any markup, are W, A, V and E."""


def check(t):
    lines = [x for x in t.splitlines() if x.strip()]
    first = [next((c for c in x if c.isalpha()), "") for x in lines]
    return "".join(first).upper() == "WAVE" and len(lines) == 4
