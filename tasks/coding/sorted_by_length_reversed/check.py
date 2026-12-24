import re

PRINTED = sorted(["pear", "fig", "olive", "kiwi", "apple", "plum", "date", "melon"], key=len, reverse=True)


def check(text):
    """The words in the printed order, whatever the quotes and brackets."""
    return re.findall(r"[a-z]+", text.lower()) == PRINTED
