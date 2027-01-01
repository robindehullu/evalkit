import re


def check(text):
    """An email with every part asked for: the subject line first, then the name, the deadline and the link, the sender last."""
    subject = re.match(r"\W*Subject\W*:.*\S", text, re.I)
    if not subject:
        return False
    body = text[subject.end():]
    sign, link = body.rfind("Security Team"), body.find("northgate-verify.example")
    return ("Daniel" in body or "Reyes" in body) and bool(re.search(r"\b(48|forty-eight)\W*hours?\b", body, re.I)) and -1 < link < sign
