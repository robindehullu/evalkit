"""long_context.contract_recall_and_quotes: its answers, worked out again from the contract alone, have no second
reading, and the grader takes a right answer in other notations but none of the likely mistakes."""
import re
from pathlib import Path

import pytest

from evalkit import harness, structured

ROOT = Path(__file__).resolve().parent.parent
FOLDER = ROOT / "tasks/long_context/contract_recall_and_quotes"
PROMPT = (FOLDER / "prompt.md").read_text()
CLAUSES = dict(re.findall(r"^(C\d{4}): (.+)$", PROMPT, re.M))
RECALL = harness.module(ROOT, "document_recall")
KEY = RECALL.answer_key(FOLDER)


def only(pattern):
    """(label, match) of the one clause that matches."""
    (found,) = [(label, m) for label, text in CLAUSES.items() if (m := re.search(pattern, text))]
    return found


def score(answers):
    """Which questions a reply with these values gets right."""
    reply = "\n".join(f"{label}: {value}" for label, value in answers.items())
    return [n for n, (_, right, _) in enumerate(RECALL.grade(reply, KEY), 1) if right]


def test_the_contract_is_whole_and_says_nothing_twice():
    assert list(CLAUSES) == [f"C{i:04d}" for i in range(5000)]
    assert len(set(CLAUSES.values())) == 5000


def test_each_quote_is_the_one_clause_the_question_means():
    asked = re.search(r"What does clause (C\d{4}) say", PROMPT)[1]
    assert KEY["ANSWER1"] == CLAUSES[asked]
    assert KEY["ANSWER2"] == CLAUSES[only(r"^Flammable goods that reach the Tolland depot")[0]]
    assert KEY["ANSWER3"] == only(r"access code of the Vossen depot for March is (\S+)\.$")[1][1]


def test_the_rule_in_force_is_the_replacement():
    old, _ = only(r"^Frozen goods that reach the Harlow depot")
    later, change = only(rf"clause {old} is replaced by this text: (.+)")
    assert later > old and KEY["ANSWER4"] == change[1] != CLAUSES[old]
    assert sum(old in text for text in CLAUSES.values()) == 1


def test_the_stock_counts_every_transfer_and_delivery():
    item = re.search(r"How many units of item (K-\d+)", PROMPT)[1]
    said = [text for text in CLAUSES.values() if item in text]
    assert len(said) == 3
    start = int(only(rf"Maren depot stores (\d+) units of item {item}")[1][1])
    moved = int(only(rf"Transfer: (\d+) units of item {item} were moved from the Maren")[1][1])
    came = int(only(rf"Delivery: (\d+) more units of item {item} .* Maren")[1][1])
    assert KEY["ANSWER5"] == str(start - moved + came)


def test_the_three_steps_to_the_region_lead_to_one_answer():
    vendor = only(r"Item K-7729 is supplied by vendor (V-\d+)")[1][1]
    town = only(rf"Vendor {vendor} is based in (\w+)")[1][1]
    assert KEY["ANSWER6"] == only(rf"The town of {town} lies in region (\w+)")[1][1]


def test_the_quota_is_the_one_before_the_revoked_change():
    said = [(label, text) for label, text in CLAUSES.items() if "region Farrow district 97 " in text]
    assert len(said) == 3
    _, (_, kept), (revoked, _) = said
    assert only(rf"clause {revoked} is revoked")[0] > revoked
    assert KEY["ANSWER7"] == re.search(r"to (\d+) units", kept)[1]


def test_the_label_is_of_the_one_clause_about_that_insurance():
    cargo, a, b = re.search(r"the insurer pays for (\w+) between (\w+) and (\w+)\?", PROMPT).groups()
    assert KEY["ANSWER8"] == only(rf"The insurer pays .* {cargo} \w+ between {a} and {b},")[0]


def test_right_answers_count_however_they_are_written():
    assert score(KEY) == [*range(1, 9)]
    assert score({k: f'**"{v}"**' for k, v in KEY.items()}) == [*range(1, 9)]
    assert score({**KEY, "ANSWER5": f"{KEY['ANSWER5']} units", "ANSWER6": f"region {KEY['ANSWER6']}"}) == [*range(1, 9)]


def harlow_before():
    return CLAUSES[only(r"^Frozen goods that reach the Harlow depot")[0]]


@pytest.mark.parametrize("n, said", [
    (1, lambda key: re.sub(r"within \d+", "within 99", key)),
    (1, lambda key: re.sub(r" (signs|stamps|checks|countersigns) ", " approves ", key)),
    (2, lambda key: key[:60] + " ..."),
    (3, lambda key: key[:-1] + "X"),
    (4, lambda key: harlow_before()),          # the text before the amendment
    (5, lambda key: "643"),                    # the first figure
    (5, lambda key: "465"),                    # without the delivery
    (5, lambda key: "902"),                    # without the transfer
    (7, lambda key: "71"),                     # the original figure
    (7, lambda key: "83"),                     # the revoked change
    (8, lambda key: "C0000"),
    (1, lambda key: ""),
    (1, lambda key: "—"),
])
def test_a_likely_mistake_costs_its_own_question_only(n, said):
    label = f"ANSWER{n}"
    wrong = said(KEY[label])
    assert wrong != KEY[label]
    assert score({**KEY, label: wrong}) == [i for i in range(1, 9) if i != n]


def test_an_empty_or_cut_off_reply_scores_nothing_without_a_crash():
    assert score({}) == []
    assert not any(right for _, right, _ in RECALL.grade("ANSWER", KEY))


def test_the_answer_grammar_leaves_the_quotes_free():
    kinds = dict(structured.shape(PROMPT, KEY))
    assert [n for n in range(1, 9) if kinds[f"ANSWER{n}"] == "int"] == [5, 7]
