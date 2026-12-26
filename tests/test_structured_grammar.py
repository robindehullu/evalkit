"""The answer-line grammar (evalkit/structured.py): a reply may always end once it has given its answers, and a value is
held to its form from the moment its label is written, so no reply gets stuck in an ending the grammar does not take."""
import re

import pytest

from evalkit import structured

ONE, FOUR = [("ANSWER", "int")], [("ANSWER1", "int"), ("ANSWER2", "int"), ("ANSWER3", "line"), ("ANSWER4", "line")]
TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|(\[(?:[^\]\\]|\\.)*\])|([a-z]+)|([()|*+?])|\s+')


def as_regex(gbnf: str) -> re.Pattern:
    """The grammar as a Python regex: it has no recursion, so every rule can be written out where it is used."""
    rules = dict(re.split(r"\s*::=\s*", line, maxsplit=1) for line in gbnf.strip().splitlines())

    def expand(body):
        out = []
        for text, chars, rule, op in (m.groups() for m in TOKEN.finditer(body)):
            out.append(re.escape(text.replace("\\n", "\n")) if text is not None
                       else chars or op or (f"(?:{expand(rules[rule])})" if rule else ""))
        return "".join(out).replace("((", "(?:(").replace("(", "(?:").replace("(?:?:", "(?:")

    return re.compile(expand(rules["root"]))


def takes(lines, reply):
    return as_regex(structured.grammar(lines)).fullmatch(reply) is not None


@pytest.mark.parametrize("reply", [
    "ANSWER: 4", "ANSWER: -4\n", "Two and two.\n\nANSWER: 4", "A\nAN\nANSWER\nANSWERS vary: 5\nANSWER: 4",
    "The line ANSWER: x comes last.\nANSWER: 4", "ANSWER: 5\nNo, wait.\nANSWER: 4"])
def test_a_good_reply_is_taken(reply):
    assert takes(ONE, reply)


@pytest.mark.parametrize("reply", ["", "4", "ANSWER: four", "ANSWER: 4 units", "ANSWER: 4\nThat is all."])
def test_a_reply_that_does_not_end_with_its_answer_is_not(reply):
    assert not takes(ONE, reply)


def test_a_value_is_held_to_its_form_as_soon_as_its_label_is_written():
    """`ANSWER1: 617 units` as free text left no way to end but starting over: replies repeated themselves to the
    token limit."""
    rest = "\nANSWER1: 617\nANSWER2: 88\nANSWER3: Orsk\nANSWER4: Quorn"
    assert takes(FOUR, "Working." + rest)
    assert not takes(FOUR, "ANSWER1: 617 units" + rest)
    assert not takes(FOUR, "ANSWER1:617" + rest)


def test_blank_lines_between_the_answers_are_fine():
    assert takes(FOUR, "ANSWER1: 617\n\nANSWER2: 88\n\nANSWER3: Orsk\n\nANSWER4: Quorn\n")


def test_every_value_is_free_text_when_the_answers_are():
    assert takes([("ANSWER", "line")], "ANSWER: 617 units, or so")
