"""The value grader: a fact found is right however it is written, and a different fact is wrong."""
import json

import pytest

from evalkit import graders
from evalkit.graders import explain, value


def grade(text, expected, **gspec):
    return value.value({"content": text}, None, {"type": "value", **gspec}, expected)[1]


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


def test_it_is_registered_with_its_version_and_its_explanation():
    con_tv = {"expected": json.dumps(5), "spec": "{}"}
    assert graders.task_inputs(con_tv, "value") == {"expected": 5}
    assert graders.KIND["value"] == "automatic" and graders.PASS_RULE["value"] == "full_score"
    assert graders.version.code(value.value)   # every helper and constant can be followed
    details = value.value({"content": "6"}, None, {"kind": "number"}, 5)[2]
    assert explain.explain("value", details)["facts"] == [["read from the answer", "6"], ["expected", 5]]
