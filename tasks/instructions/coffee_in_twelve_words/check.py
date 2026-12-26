"""Twelve words: a word has a letter or digit, so a loose dash is none, and a dash between two words parts them."""
import re


def check(t):
    return sum(any(c.isalnum() for c in w) for w in re.split(r"[\s\u2013\u2014]+|--+", t)) == 12
