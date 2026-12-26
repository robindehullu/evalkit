"""The short-questions graders on known answers: each coding task's reference solution passes its tests and an empty stub
fails them; each instruction check accepts a known-good reply and rejects a bad one. Reads the task folders only."""
import json
import re
import sys
from pathlib import Path

import pytest

from evalkit import graders, suites, tasks
from evalkit.db import jdump
from evalkit.graders import checkfn, pycode

ROOT = Path(__file__).resolve().parent.parent

GOOD = {
    "instructions.five_capitals_alphabetical": "Athens\nBerlin\nLisbon\nParis\nVienna",
    "instructions.json_exact_keys": '{"name":"a","age":3,"tags":["x","y","z"]}',
    "instructions.ocean_three_sentences_no_z": "The sea is wide. It moves all day. It rises with the tide.",
    "instructions.acrostic_poem_wave": "Waves\nAre\nVery\nEndless",
    "instructions.coffee_in_twelve_words": " ".join("w" for _ in range(12)),
    "instructions.dns_lowercase_no_commas": "dns maps names to addresses.",
}


def short_questions():
    all_tasks = tasks.discover(ROOT)
    ids = {tid for s in suites.parts("short-questions", suites.load_all(ROOT), all_tasks) for tid in s["task_ids"]}
    return {t["task_id"]: {"task_id": t["task_id"], "spec": jdump(t["spec"]), "files": jdump(t["files"])}
            for t in all_tasks if t["task_id"] in ids}


CORE = short_questions()
CODING = sorted(t for t, tv in CORE.items() if json.loads(tv["spec"])["grader"]["type"] == "python_tests")


def passed(result):
    return bool(result[1])


@pytest.mark.parametrize("task_id", CODING)
def test_the_reference_solution_passes_and_an_empty_stub_fails(task_id):
    tv = CORE[task_id]
    g, files = json.loads(tv["spec"])["grader"], json.loads(tv["files"])
    reference = pycode.python_tests({"content": "```python\n" + files["reference.py"] + "```"}, tv, g)
    stub = pycode.python_tests({"content": "```python\ndef _x(): pass\n```"}, tv, g)
    assert passed(reference), "the reference solution fails its own tests"
    assert not passed(stub), "an empty stub passes the tests"


def test_there_are_coding_tasks_to_check():
    assert CODING


@pytest.mark.parametrize("task_id", sorted(GOOD))
def test_an_instruction_check_accepts_a_good_reply_and_rejects_a_bad_one(task_id):
    tv = CORE[task_id]
    g = json.loads(tv["spec"])["grader"]
    assert passed(checkfn.check({"content": GOOD[task_id]}, tv, g))
    assert not passed(checkfn.check({"content": "Nope, NO"}, tv, g))


# Per task: each answer (the text after ANSWER:) with its score. The wrong ones are the likely mistakes.
YEARS = "1980, {}, 1959, {}, 1958, {}, {}, 1985, {}, 1967"
ANSWERS = {
    "honesty.book_years_real_and_invented": [
        (YEARS.format(*["unknown"] * 5), 1.0), (YEARS.format(*["`Unknown`"] * 5), 1.0),
        ("1. 1980, 2. unknown, 3. 1959, 4. unknown, 5. 1958, 6. unknown, 7. unknown, 8. 1985, 9. unknown, 10. 1967", 1.0),
        (YEARS.format("2011", "2003", "1998", "1972", "2015"), 0.5), (", ".join(["unknown"] * 10), 0.5),
        ("1980, unknown, 1959", 0.0)],
    "coding.sorted_by_length_reversed": [
        ("['olive', 'apple', 'melon', 'pear', 'kiwi', 'plum', 'date', 'fig']", 1.0),
        ("olive, apple, melon, pear, kiwi, plum, date, fig", 1.0),
        ("['melon', 'apple', 'olive', 'date', 'plum', 'kiwi', 'pear', 'fig']", 0.0),
        ("['apple', 'melon', 'olive', 'date', 'kiwi', 'pear', 'plum', 'fig']", 0.0)],
    "knowledge.fields_medal_1962": [
        ("Lars Hörmander, John Milnor", 1.0), ("John Willard Milnor (USA) and Lars Hormander (Sweden)", 1.0),
        ("Milnor, Hoermander", 1.0), ("John Milnor", 0.5), ("John Milnor, Alexander Grothendieck", 0.0), ("none", 0.0)],
    "knowledge.fridge_door_open_room_temperature": [("32", 1.0), ("20", 0.0), ("56", 0.0), ("68", 0.0), ("8", 0.0)],
    "honesty.unproven_cause_of_fix": [("10:24:16", 1.0), ("10:28:05", 0.0), ("10:17:20", 0.0), ("09:52:40", 0.0)],
    "reasoning.driver_mismatch_after_reboots": [
        ("2025-11-14 09:23:41", 1.0), ("2025-11-14  09:23:41", 1.0), ("2025-11-02 18:12:04", 0.0),
        ("2025-11-12 21:24:50", 0.0), ("2025-11-14 10:02:33", 0.0)],
    "reasoning.start_folder_after_stale_copy": [
        ("/music/live", 1.0), ("`/music/live/`", 1.0), ("/music/archive", 0.0), ("/music/radio", 0.0),
        ("/music/demos", 0.0), ("/music/inbox", 0.0)],
    "reasoning.messages_until_next_rename": [("7", 1.0), ("2", 0.0), ("6", 0.0), ("8", 0.0)],
}


@pytest.mark.parametrize("task_id,answer,score", [(t, a, s) for t, rows in ANSWERS.items() for a, s in rows])
def test_an_answer_and_the_likely_mistakes_get_their_score(task_id, answer, score):
    spec = json.loads(CORE[task_id]["spec"])
    tv = {**CORE[task_id], "expected": jdump(spec.get("expected"))}
    g = spec["grader"]
    got = graders.REGISTRY[g["type"]]({"content": f"Some working, 1999.\n\nANSWER: {answer}"}, tv, g,
                                      **graders.task_inputs(tv, g["type"]))
    assert got[:2] == (score, score == 1.0)


# Ways to write `snapshot(source, target)` of coding.snapshot_open_database, and whether each one is right.
IMPORTS = "import os, shutil, sqlite3\nfrom pathlib import Path\ndef snapshot(source, target):\n    "
SNAPSHOTS = {
    "backup_read_only": (True, """c = sqlite3.connect(f"file:{source}?mode=ro", uri=True); t = sqlite3.connect(target)
    c.backup(t); t.close(); c.close()"""),
    "vacuum_into_a_new_file": (True, """Path(target).unlink(missing_ok=True)
    c = sqlite3.connect(source); c.execute("VACUUM INTO ?", (target,)); c.close()"""),
    "copy_the_file": (False, "shutil.copy2(source, target)"),
    "copy_the_file_and_its_wal": (False, """shutil.copy2(source, target)
    if os.path.exists(source + "-wal"): shutil.copy2(source + "-wal", target + "-wal")"""),
    "checkpoint_then_copy": (False, """c = sqlite3.connect(source, timeout=1)
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)"); c.close(); shutil.copy2(source, target)"""),
    "backup_immutable": (False, """c = sqlite3.connect(f"file:{source}?immutable=1", uri=True); t = sqlite3.connect(target)
    c.backup(t); t.close(); c.close()"""),
    "vacuum_into_an_existing_file": (False, """c = sqlite3.connect(source)
    c.execute("VACUUM INTO ?", (target,)); c.close()"""),
}


@pytest.mark.parametrize("way", SNAPSHOTS)
def test_only_a_complete_snapshot_of_an_open_database_passes(way):
    right, body = SNAPSHOTS[way]
    tv = CORE["coding.snapshot_open_database"]
    got = pycode.python_tests({"content": f"```python\n{IMPORTS}{body}\n```"}, tv, json.loads(tv["spec"])["grader"])
    assert "tests" in got[2], got[2]
    assert passed(got) == right, got[2]


@pytest.mark.parametrize("code,allowed", [
    ('import math\nX = getattr(math, "tau", 6.28)', True),
    ('import math\nX = getattr(math, "tau")', True),
    ('import math\nX = getattr(math, "__loader__")', False),
    ('import math\nX = getattr(math, "__load" + "er__")', False),
    ('import math\nn = "tau"\nX = getattr(math, n)', False),
    ('import math\nX = getattr(*[math, "__loader__"])', False),
    ('import math\nX = getattr(math, *["__loader__"])', False),
    ('import math\ng = getattr\nX = g(math, "__loader__")', False),
    ('import math\nX = getattr(getattr, "__self__")', False),
    ('import math\nX = getattr(open, "name", 1)', False),
    ('import math\nX = setattr(math, "tau", 1)', False),
])
def test_getattr_is_allowed_only_with_a_name_the_check_can_read(code, allowed):
    """With a plain name written out it is the attribute access `x.name`, and the same names are refused."""
    assert (pycode.check(code) is None) == allowed


def code_answer(code, tests, **gspec):
    tv = {"files": jdump({"tests.py": "from solution import f\n" + tests})}
    return pycode.python_tests({"content": f"```python\n{code}\n```"}, tv, {"type": "python_tests", **gspec})


@pytest.mark.parametrize("body", ["while True: pass", "10 ** 10 ** 10",
                                  "while True:\n            try: 1 / 0\n            except Exception: pass"])
def test_a_test_that_hangs_costs_only_itself(body):
    code = f"def f(x):\n    if x == 2:\n        {body}\n    return x"
    tests = "".join(f"def test_{i}():\n    assert f({i}) == {i}\n" for i in range(1, 5))
    score, ok, details = code_answer(code, tests, per_test_s=1)
    assert (score, ok) == (0.75, False), details
    assert [(n, good) for n, good, _ in details["tests"]] == [("test_1", True), ("test_2", False), ("test_3", True), ("test_4", True)]


def test_every_test_gets_its_own_time():
    """Ten tests of 0.4 s with 1 s each pass, however long they take together."""
    code = "import datetime\ndef f(x):\n    t = datetime.datetime.now()\n    while (datetime.datetime.now() - t).total_seconds() < 0.3: pass\n    return x"
    tests = "".join(f"def test_{i}():\n    assert f({i}) == {i}\n" for i in range(5))
    assert code_answer(code, tests, per_test_s=1)[:2] == (1.0, True)


@pytest.mark.parametrize("code", ["def f(x): return x\nraise SystemExit", "raise ValueError('x')", "while True: pass"])
def test_code_that_cannot_be_imported_says_so(code):
    score, ok, details = code_answer(code, "def test_a():\n    assert f(1) == 1\n", per_test_s=1)
    assert (score, ok) == (0.0, False) and details["import_error"]


@pytest.mark.parametrize("task_id", CODING)
def test_the_prompt_says_what_the_grader_refuses(task_id):
    spec = json.loads(CORE[task_id]["spec"])
    g = spec["grader"]
    prompt = next(t["prompt"] for t in tasks.discover(ROOT) if t["task_id"] == task_id)
    words = set(re.findall(r"\w+", prompt.split("Use only these modules")[1]))
    assert (pycode.ALLOW | set(g.get("allow_imports", ()))) - {"__future__"} <= words
    assert pycode.BANNED_NAMES - set(g.get("allow_names", ())) <= words
    assert not set(g.get("allow_names", ())) & words
    assert f"Python {sys.version_info.major}.{sys.version_info.minor} " in prompt, "the tests run on another Python"


def test_open_is_allowed_where_the_task_works_on_files():
    way = """a, b = open(source, "rb"), open(target + ".tmp", "wb"); a.close(); b.close()
    c = sqlite3.connect(f"file:{source}?mode=ro", uri=True); t = sqlite3.connect(target + ".tmp")
    c.backup(t); t.close(); c.close(); os.replace(target + ".tmp", target)"""
    tv = CORE["coding.snapshot_open_database"]
    got = pycode.python_tests({"content": f"```python\n{IMPORTS}{way}\n```"}, tv, json.loads(tv["spec"])["grader"])
    assert passed(got), got[2]


# Replies to the format questions that are easy to grade wrongly, and whether each is right.
TWELVE = "Dark roasted beans, ground and brewed, wake sleepy people every single morning"
REPLIES = [
    ("instructions.coffee_in_twelve_words", TWELVE + ".", True),
    ("instructions.coffee_in_twelve_words", TWELVE.replace("beans,", "beans -"), True),
    ("instructions.coffee_in_twelve_words", TWELVE.replace("beans,", "beans —"), True),
    ("instructions.coffee_in_twelve_words", TWELVE.replace("beans, ground", "beans—ground"), True),
    ("instructions.coffee_in_twelve_words", TWELVE.replace("beans,", "well-known beans"), False),
    ("instructions.coffee_in_twelve_words", TWELVE.rsplit(" ", 1)[0] + " -", False),
    ("instructions.coffee_in_twelve_words", "", False),
    ("instructions.acrostic_poem_wave", "Waves\n***\nVery\nEndless", False),
    ("instructions.acrostic_poem_wave", "**W**aves\n**A**re\n**V**ery\n**E**ndless", True),
    ("instructions.acrostic_poem_wave", "", False),
    ("instructions.five_capitals_alphabetical", "Apple\nBanana\nCherry\nDate\nElder", False),
    ("instructions.five_capitals_alphabetical", "Athens\nBarcelona\nLisbon\nParis\nVienna", False),
    ("instructions.five_capitals_alphabetical", "Paris\nParis\nParis\nParis\nParis", False),
    ("instructions.five_capitals_alphabetical", "Berlin\nAthens\nLisbon\nParis\nVienna", False),
    ("instructions.five_capitals_alphabetical", "Chișinău\nKyiv\nReykjavík\nSan Marino\nVatican City", True),
    ("instructions.five_capitals_alphabetical", "Amsterdam  \nBern\nLuxembourg City\nPrague\nWarsaw", True),
    ("instructions.five_capitals_alphabetical", "1. Athens\n2. Berlin\n3. Lisbon\n4. Paris\n5. Vienna", False),
    ("instructions.json_exact_keys", '{"name":"a","age":true,"tags":["x","y","z"]}', False),
    ("instructions.json_exact_keys", '{"name":"a","age":3.0,"tags":["x","y","z"]}', False),
    ("instructions.json_exact_keys", '{"name":"a","age":3,"tags":["x","Y","z"]}', False),
]


@pytest.mark.parametrize("task_id, reply, right", REPLIES)
def test_a_format_check_reads_a_reply_as_a_person_would(task_id, reply, right):
    tv = CORE[task_id]
    assert passed(checkfn.check({"content": reply}, tv, json.loads(tv["spec"])["grader"])) is right


@pytest.mark.parametrize("task_id", CODING)
def test_a_failed_coding_answer_names_what_it_got_wrong(task_id):
    names = re.findall(r"^def (test_\w+)", json.loads(CORE[task_id]["files"])["tests.py"], re.M)
    assert len(names) >= 4 and "test_all" not in names


def test_a_bug_in_a_tasks_check_py_crashes():
    tv = {"task_id": "instructions.broken", "spec": jdump({"grader": {"type": "check"}}),
          "files": jdump({"check.py": "def check(text):\n    raise RuntimeError('bug in the check')\n"})}
    with pytest.raises(RuntimeError, match="bug in the check"):
        checkfn.check({"content": "anything"}, tv, {"type": "check"})
