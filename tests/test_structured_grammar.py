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


# ---------- llama.cpp holds the thinking to the grammar as well ----------

@pytest.mark.parametrize("end", ["</think>", "<channel|>"])
def test_the_answer_may_follow_the_thinking_on_the_same_line(end):
    """llama.cpp gives the grammar every token, the thinking too. `Done.</think>ANSWER: 20` as one line of free text
    left no way to end: Dory wrote `</think>ANSWER: 20` again and again."""
    assert takes(ONE, f"So 20.\nDone.{end}ANSWER: 20")
    assert takes(ONE, f"Done.{end}\n\nIt is 20.\nANSWER: 20\n")
    assert takes(ONE, f"ANSWER: 20{end}ANSWER: 20")
    assert takes(FOUR, f"Done.{end}ANSWER1: 617\nANSWER2: 88\nANSWER3: Orsk\nANSWER4: Quorn")


@pytest.mark.parametrize("end", ["</think>", "<channel|>"])
def test_an_answer_after_the_thinking_is_held_to_its_form(end):
    assert not takes(ONE, f"Done.{end}")
    assert not takes(ONE, f"Done.{end}ANSWER: 20 units")
    assert not takes(ONE, f"Done.{end}ANSWER: 20 units\nANSWER: 20")   # not even as free text: it could not end there
    assert not takes(ONE, f"<<{end}ANSWER: 20 units\nANSWER: 20")


@pytest.mark.parametrize("line", ["a < b", "<", "<<", "</", "</</thin", "</thin>k>", "<b>x</b>", "<chan|>", "x</thinking>",
                                  "A<", "AN</th", "</ANSWER: 5 units"])
def test_free_text_may_hold_anything_that_only_looks_like_the_end_of_thinking(line):
    assert takes(ONE, line + "\nANSWER: 4")


# ---------- bold answer lines ----------

@pytest.mark.parametrize("reply", ["**ANSWER: 4**", "So:\n\n**ANSWER: 4**\n", "Done.</think>**ANSWER: 4**",
                                   "**ANSWER: 5**\nNo, wait.\n**ANSWER: 4**", "**ANSWER: 4**\nANSWER: 4",
                                   "**Answer** below, **ANSWERS** vary.\n**bold** and *\nANSWER: 4"])
def test_a_bold_answer_line_ends_a_reply(reply):
    """Prelude wrote `**ANSWER: 4001**`: as free text it left no way to end, and the reply repeated it to the limit."""
    assert takes(ONE, reply)


def test_a_bold_value_is_held_to_its_form_too():
    assert not takes(ONE, "**ANSWER: 4** \u2705\nANSWER: 4")   # not even as free text: it could not end there
    assert not takes(ONE, "**ANSWER:** 4\nANSWER: 4")
    assert not takes(ONE, "**ANSWER: 4\nANSWER: 4")


def test_answers_may_be_bold_one_by_one():
    assert takes(FOUR, "**ANSWER1: 617**\n**ANSWER2: 88**\n\n**ANSWER3: Orsk**\nANSWER4: Quorn")
