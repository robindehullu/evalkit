"""The value grader: a fact found is right however it is written, and a different fact is wrong."""
import json

import pytest

from evalkit import graders
from evalkit.graders import explain, value


def sample(text, stop="finish", ended_by="model"):
    return {"content": text, "ended_by": ended_by, "extra": json.dumps({"harness_record": {"stop": stop}})}


def grade(text, expected, *ending, **gspec):
    return value.value(sample(text, *ending), None, {"type": "value", **gspec}, expected)[1]


@pytest.mark.parametrize("text", ["1299", "€ 1.299,00", "1,299.00", "1 299", "1.299", "EUR 1299", "**1299**", "1299 euro", "1299.00.",
                                  "The total is €1,299.", "$1299", "1'299", "ANSWER: 1299"])
def test_a_number_counts_however_it_is_written(text):
    assert grade(text, 1299, kind="number")


@pytest.mark.parametrize("text", ["", "—", "1298", "12990", "129", "1299 or 1399", "between 1200 and 1299", "-1299", "none", "€", "1299.5"])
def test_another_number_or_two_is_wrong(text):
    assert not grade(text, 1299, kind="number")


@pytest.mark.parametrize("text, right", [("571.35", True), ("571,35", True), ("€571.35", True), ("571.4", False), ("571", False), ("57135", False)])
def test_cents_count(text, right):
    assert grade(text, 571.35, kind="number") is right


def test_several_values_can_be_accepted():
    assert grade("0.2", [0.2, 20], kind="number") and grade("20%", [0.2, 20], kind="number")


@pytest.mark.parametrize("text", ["2027-01-04", "4 January 2027", "January 4, 2027", "04/01/2027", "4.1.2027", "Monday 4th of January 2027",
                                  "maandag 4 januari 2027", "**2027-01-04**", "Jan 4th, 2027", "4 JAN 2027"])
def test_a_date_counts_in_any_form(text):
    assert grade(text, "2027-01-04", kind="date")


@pytest.mark.parametrize("text", ["", "2027-01-01", "January 2027", "2027-01-04 or 2027-01-05", "4 Foo 2027", "2027-13-44"])
def test_another_date_is_wrong(text):
    assert not grade(text, "2027-01-04", kind="date")


@pytest.mark.parametrize("text", ["Aldra Tind 2", "aldra tind 2", "The Aldra Tind 2.", "**Aldra Tind 2** (€ 324.95)", "“Aldra-Tind 2”"])
def test_a_name_counts_however_it_is_written(text):
    assert grade(text, "Aldra Tind 2", kind="text")


@pytest.mark.parametrize("text", ["", "***", "Aldra Tind", "Aldra Tind 22", "Aldra Tind 2 or Eskerby Mosa 2", "word " * 30 + "Aldra Tind 2"])
def test_another_name_or_two_is_wrong(text):
    assert not grade(text, "Aldra Tind 2", kind="text", **{"not": ["Eskerby Mosa 2"]})


@pytest.mark.parametrize("text, right", [("5.8.7", True), ("v5.8.7", True), ("version 5.8.7", True), ("5.8", False), ("15.8.7", False), ("5.8.70", False),
                                         ("6.1.3", False), ("5.8.7 and 6.1.3", False)])
def test_a_version_is_one_word(text, right):
    assert grade(text, ["5.8.7", "v5.8.7"], kind="text", **{"not": ["6.1.3"]}) is right


def test_accents_do_not_matter():
    assert grade("Solen", "Sølen", kind="text") and grade("São Paulo", "Sao Paulo", kind="text")


MESSAGE = "stopped without finish"


@pytest.mark.parametrize("text, expected, kind", [
    ("47.89 in 2026 and 48.76 in 2024.\n\n48.76 - 47.89 = 0.87 seconds.\n\nFinish: 87", 87, "number"),
    ("1. 200 m freestyle: 1:38.61, 1:39.39\n2. 100 m butterfly: 47.71, 47.80\n\nThat's 9 events. The answer is 9.", 9, "number"),
    ("€554.85 + €16.50\n\nfinish\n<parameter=answer>\n571.35\n</parameter>\n</function>\n</tool_call>\n", 571.35, "number"),
    ("- Bekk Mat: 500 g\n- Lysa Mat: 540 g\n\n" + "word " * 30 + "\n\nfinish\n**Bekk Mat**\n***", "Bekk Mat", "text"),
    ("Published on 2026-12-01, moved from 2027-01-01.\nNew date: 4 January 2027", "2027-01-04", "date")])
def test_a_message_instead_of_finish_is_read_by_its_closing_line(text, expected, kind):
    spec = {"kind": kind, "not": ["Lysa Mat"]}
    assert grade(text, expected, MESSAGE, **spec)
    assert not grade(text, expected, **spec)                            # finish takes the answer alone
    assert not grade(text, expected, MESSAGE, "token_cap", **spec)      # a reply that was cut has no closing line


@pytest.mark.parametrize("text", ["The answer is 87.\nOr is it 78?", "It is 87 or 78.", "87\nI could not check this in 2 articles", "The answer is 87.\n\n7 or 87", "<b></b>\n", ""])
def test_a_closing_line_with_another_value_is_wrong(text):
    assert not grade(text, 87, MESSAGE, kind="number")


def test_a_message_that_is_right_as_a_whole_stays_right():
    assert grade("87", 87, MESSAGE, kind="number") and grade("87\nThat is all I found.", 87, MESSAGE, kind="number")


def test_the_closing_line_that_was_read_is_in_the_details():
    d = value.value(sample("3 and 4\nSo 7", MESSAGE), None, {"kind": "number"}, 7)[2]
    assert explain.explain("value", d)["facts"][0] == ["read from the answer", "So 7"]


def test_it_is_registered_with_its_version_and_its_explanation():
    con_tv = {"expected": json.dumps(5), "spec": "{}"}
    assert graders.task_inputs(con_tv, "value") == {"expected": 5}
    assert graders.KIND["value"] == "automatic" and graders.PASS_RULE["value"] == "full_score"
    assert graders.version.code(value.value)   # every helper and constant can be followed
    details = value.value(sample("6"), None, {"kind": "number"}, 5)[2]
    assert explain.explain("value", details)["facts"] == [["read from the answer", "6"], ["expected", 5]]
