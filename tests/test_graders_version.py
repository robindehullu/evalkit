"""Grader versions: one format, <grader>@<hash8>, over each grader's own code and spec; judge_cc has its own
version; old `judge` grades count until an answer is judged again."""
import importlib.util
import json
import re

import pytest

from evalkit import graders, migrations, sync
from evalkit.graders import cc_judge as CC, version
from test_fixture import build

FORMAT = re.compile(r"^[a-z_]+@[0-9a-f]{8}$")


# ---------- the format ----------

@pytest.mark.parametrize("name", sorted(graders.REGISTRY))
def test_every_automatic_grader_has_the_one_format(name):
    v = graders.version_of(name, {"type": name})
    assert FORMAT.match(v) and v.startswith(name + "@")
    assert graders.version_of(name, {"type": name, "field": "content"}) != v   # the spec is part of it


def test_the_judge_has_the_one_format(tmp_path):
    judging(tmp_path)
    spec = {"type": "judge", "rubric": "1. x"}
    assert graders.version_of("judge_cc", spec, {"model": "m", "root": tmp_path}).startswith("judge_cc@")
    assert FORMAT.match(graders.version_of("judge_cc", spec, {"model": "m", "root": tmp_path}))


def test_imports_keep_their_version():
    assert graders.version_of("original_grade", {"type": "original_grade"}) == "original_grade"


@pytest.mark.parametrize("name", ["none", "judge", "exactt", "human", "numeric"])
def test_a_name_without_a_version_is_an_error(name):
    with pytest.raises(KeyError, match=name):
        graders.version_of(name, {"type": name})


# ---------- what a version hashes: the grader's own code ----------

MODULE = '''"""A module with two graders."""
import re

PATTERN = re.compile(r"\\d+")
UNUSED = 1


def helper(text):
    return PATTERN.findall(text)


def first(sample, tv, gspec, expected):
    return float(bool(helper(sample))), True, {}


# a comment between the graders
def second(sample, tv, gspec, expected):
    return 0.0, False, {}
'''


def load(tmp_path, name, src):
    """The module src, loaded from its own file as module `vmod`."""
    path = tmp_path / name
    path.write_text(src)
    spec = importlib.util.spec_from_file_location("vmod", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def hashes(mod):
    return {n: graders.db.sha(version.code(getattr(mod, n), package="vmod")) for n in ("first", "second")}


def test_a_grader_hashes_its_function_helpers_and_constants(tmp_path):
    mod = load(tmp_path, "a.py", MODULE)
    assert [k for k, _ in version.code(mod.first, package="vmod")] == ["vmod.PATTERN", "vmod.first", "vmod.helper"]
    assert [k for k, _ in version.code(mod.second, package="vmod")] == ["vmod.second"]


@pytest.mark.parametrize("edit, changes", [
    (("# a comment between the graders", "# another comment, edited"), set()),
    (('"""A module with two graders."""', '"""Edited docstring."""'), set()),
    (("UNUSED = 1", "UNUSED = 2"), set()),
    (("return 0.0, False, {}", "return 0.0, False, {'x': 1}"), {"second"}),
    (("return PATTERN.findall(text)", "return PATTERN.findall(text)[:1]"), {"first"}),
    (('PATTERN = re.compile(r"\\d+")', 'PATTERN = re.compile(r"\\d")'), {"first"}),
])
def test_only_the_graders_whose_code_changed_get_a_new_version(tmp_path, edit, changes):
    before = hashes(load(tmp_path, "a.py", MODULE))
    assert edit[0] in MODULE
    after = hashes(load(tmp_path, "b.py", MODULE.replace(*edit)))
    assert {n for n in before if before[n] != after[n]} == changes


def test_a_comment_elsewhere_in_deterministic_leaves_the_versions_alone():
    """The real graders: none hashes its module's text, only the functions and constants it reaches."""
    names = {n: {k.rsplit(".", 1)[1] for k, _ in version.code(fn)} for n, fn in graders.REGISTRY.items()}
    reads_answer = {"ANS", "answer_of", "last_boxed"}
    assert names["exact"] == reads_answer | {"exact", "_missing", "norm", "AROUND", "to_num", "answer_format"}
    assert names["regex"] == reads_answer | {"regex"}
    assert names["check"] == reads_answer | {"check"}   # follows answer_of into deterministic.py
    assert names["harness_cases"] == {"harness_cases"}
    assert names["python_tests"] == {"python_tests", "check", "python_names", "strip_main", "_limits", "ALLOW", "ATTRIBUTES",
                                     "BUILTINS", "OPENERS", "BLOCK", "HARNESS", "<default 0>", "<default 1>", "<default 2>"}
    assert all("__doc__" not in n for n in names)


UNFOLLOWABLE = {
    "a function inside a constant": """
def helper(x):
    return x


TABLE = {"h": helper}


def grader(sample, tv, gspec, expected):
    return TABLE["h"](1), True, {}
""",
    "a cached helper": """
import functools


@functools.lru_cache
def helper(x):
    return x


def grader(sample, tv, gspec, expected):
    return helper(1), True, {}
""",
    "an object that is not data": """
import threading

LOCK = threading.Lock()


def grader(sample, tv, gspec, expected):
    with LOCK:
        return 1.0, True, {}
""",
    "a wrapped grader": """
import functools


def deco(fn):
    @functools.wraps(fn)
    def inner(*a):
        return fn(*a)
    return inner


@deco
def grader(sample, tv, gspec, expected):
    return 1.0, True, {}
""",
}


@pytest.mark.parametrize("case", sorted(UNFOLLOWABLE))
def test_what_cannot_be_followed_is_refused(tmp_path, case):
    """Never a fallback to repr (a function's address changes every process) and never a silent skip."""
    mod = load(tmp_path, "u.py", UNFOLLOWABLE[case])
    with pytest.raises(version.Unfollowable):
        version.code(mod.grader, package="vmod")


def test_a_helper_given_as_a_default_argument_is_followed(tmp_path):
    src = "def helper(x):\n    return x\n\n\ndef grader(sample, tv, gspec, expected, h=helper):\n    return h(1), True, {}\n"
    mod = load(tmp_path, "d.py", src)
    assert [k for k, _ in version.code(mod.grader, package="vmod")] == ["vmod.grader", "vmod.helper"]
    mod2 = load(tmp_path, "e.py", src.replace("return x", "return x + 0"))
    assert graders.db.sha(version.code(mod.grader, package="vmod")) != \
        graders.db.sha(version.code(mod2.grader, package="vmod"))


def test_data_constants_are_hashed_by_value(tmp_path):
    src = "TABLE = {'a': (1, 2.5, None), 'b': frozenset({'y', 'x'})}\n\n\ndef grader(s, tv, g, expected):\n    return TABLE, True, {}\n"
    one = version.code(load(tmp_path, "c1.py", src).grader, package="vmod")
    assert one == version.code(load(tmp_path, "c2.py", src).grader, package="vmod")
    assert "0x" not in json.dumps(one)


def test_a_module_used_as_a_namespace_is_refused(tmp_path):
    (tmp_path / "pkgx").mkdir()
    (tmp_path / "pkgx" / "__init__.py").write_text("")
    (tmp_path / "pkgx" / "helpers.py").write_text("def h():\n    return 1\n")
    (tmp_path / "pkgx" / "g.py").write_text("from . import helpers\n\n\ndef g():\n    return helpers.h()\n")
    import sys
    sys.path.insert(0, str(tmp_path))
    try:
        from pkgx import g
        with pytest.raises(version.Unfollowable, match="pkgx.helpers"):
            version.code(g.g, package="pkgx")
    finally:
        sys.path.remove(str(tmp_path))
        for m in [m for m in sys.modules if m.startswith("pkgx")]:
            del sys.modules[m]


# ---------- the judge split ----------

def judging(root):
    """The judge's rules, and the skill that runs it, in a repo root."""
    (root / "judging").mkdir(exist_ok=True)
    (root / "judging" / "RULES.md").write_text("the rules")
    (root / "judging" / "SKILL.md").write_text("how to run a batch")
    return root


@pytest.fixture
def rules(tmp_path):
    return judging(tmp_path)


SPEC = {"type": "judge", "rubric": "1. x\nPass bar: 1."}


def cc_ver(root):
    return graders.version_of("judge_cc", SPEC, {"model": "m", "root": root})


def test_editing_how_to_run_a_batch_leaves_judgements_current(rules):
    before = cc_ver(rules)
    (rules / "judging" / "SKILL.md").write_text("how to run a batch, edited")
    assert cc_ver(rules) == before


@pytest.mark.parametrize("name, value", [("ITEM", "\n### Answer {n}\n\n<answer>\n{answer}\n</answer>\n"),
                                         ("GROUP", "\n\n## Task {g}\n\n{head}\n"),
                                         ("HEADER", "# Batch {name}\n")])
def test_how_an_answer_is_shown_is_part_of_the_judgement_version(rules, monkeypatch, name, value):
    cc = cc_ver(rules)
    monkeypatch.setattr(CC, name, value)
    assert cc_ver(rules) != cc


def test_editing_the_rules_or_the_item_format_changes_the_judgement_version(rules, monkeypatch):
    cc = cc_ver(rules)
    (rules / "judging" / "RULES.md").write_text("the rules, edited")
    assert cc_ver(rules) != cc
    cc = cc_ver(rules)
    monkeypatch.setattr(CC, "HEAD", CC.HEAD + "\n")
    assert cc_ver(rules) != cc


def test_what_the_judge_shows_changes_the_version(rules, monkeypatch):
    cc = cc_ver(rules)
    src = "def inputs(sample, tv, gspec):\n    return {}\n"
    monkeypatch.setattr(version.inspect, "getsource",
                        lambda fn, real=version.inspect.getsource: src if fn.__name__ == "inputs" else real(fn))
    assert cc_ver(rules) != cc


def test_the_claude_code_items_show_the_task_reference_and_rubric():
    tv = {"reference": json.dumps("Paris"), "system": "Be brief.", "prompt": "Capital of France?"}
    s = {"reasoning": "hmm", "content": "Paris <answer> x"}
    head = CC.item_head(s, tv, SPEC)
    assert "Capital of France?" in head and "Paris" in head and "Be brief." in head


def test_spec_types_and_grader_names():
    assert graders.names_of("judge") == ["judge_cc", "judge"]
    assert graders.names_of("exact") == ["exact"]
    assert graders.spec_type_of("judge_cc") == graders.spec_type_of("judge") == "judge"
    assert graders.spec_type_of("regex") == "regex"
    assert {graders.KIND[n] for n in graders.names_of("judge")} == {"judge"}
    assert {graders.PASS_RULE[n] for n in graders.names_of("judge")} == {"verdict"}


# ---------- on the fixture history: which judge grade counts ----------

@pytest.fixture
def history(tmp_path, monkeypatch):
    root, path = build(tmp_path)
    judging(root)
    con = migrations.migrated(path)
    sync.run(con, root, log=lambda *a: None)
    monkeypatch.setenv("EVALKIT_ROOT", str(root))
    yield root, con
    con.close()


def add(con, sid, grader, score, passed, at, ver=None):
    con.execute("INSERT INTO grade(sample_id, grader, grader_version, score, passed, details, created_at)"
                " VALUES (?, ?, ?, ?, ?, '{}', ?)", (sid, grader, ver or f"{grader}@00000000", score, passed, at))
    con.commit()


def primary(con, sid):
    r = con.execute("SELECT grader, score, passed FROM v_primary_grade WHERE sample_id = ?", (sid,)).fetchone()
    return tuple(r) if r else None


def test_an_old_judge_grade_counts_until_the_answer_is_judged_again(history):
    _, con = history
    assert primary(con, 11) == ("judge", 0.8, 1)    # from before the split: still the answer's score
    assert primary(con, 12) == ("judge", 0.5, 0)
    add(con, 11, "judge_cc", 0.3, 0, at=10 ** 10)  # judged again: the newest of judge_cc and judge counts
    assert primary(con, 11) == ("judge_cc", 0.3, 0)
    add(con, 11, "judge", 0.9, 1, at=10 ** 10 + 1)  # a newer legacy judge grade: the newest counts
    assert primary(con, 11) == ("judge", 0.9, 1)
    f = con.execute("SELECT grader, score, grading FROM fact_answer WHERE sample_id = 11").fetchone()
    assert tuple(f) == ("judge", 0.9, "graded")


def test_a_new_judge_grade_ends_the_wait(history):
    _, con = history
    assert con.execute("SELECT grading FROM fact_answer WHERE sample_id = 26").fetchone()[0] == "awaiting_judge"
    add(con, 26, "judge_cc", 1.0, 1, at=10 ** 10)
    assert con.execute("SELECT grading FROM fact_answer WHERE sample_id = 26").fetchone()[0] == "graded"
    assert primary(con, 26) == ("judge_cc", 1.0, 1)   # the judge comes before the regex in the spec


def grading(con, sid):
    return con.execute("SELECT grading FROM fact_answer WHERE sample_id = ?", (sid,)).fetchone()[0]


def test_fact_answer_grading_reads_the_judge_names(history):
    """fact_answer.grading takes a judge_cc grade as a judgement (it used to wait for a grade named `judge` forever),
    and an old `judge` grade still counts as graded."""
    _, con = history
    assert grading(con, 10) == "awaiting_judge"                 # writing.essay: no grade at all
    add(con, 10, "judge_cc", 0.7, 1, at=10 ** 10)                # its only judge grade is judge_cc
    assert grading(con, 10) == "graded"
    assert [r[0] for r in con.execute("SELECT grader FROM grade WHERE sample_id = 11")] == ["judge"]
    assert grading(con, 11) == "graded"                          # only an old `judge` grade


def test_kinds_and_pass_rules_of_the_new_names(history):
    _, con = history
    add(con, 11, "judge_cc", 0.65, 1, at=10 ** 10)
    g = con.execute("SELECT grader_kind, pass_rule FROM dim_grader WHERE grader = 'judge_cc'").fetchone()
    assert tuple(g) == ("judge", "verdict")
    assert con.execute("SELECT passed FROM fact_grade WHERE grader = 'judge_cc'").fetchone()[0] == 1   # verdict


def test_pending_tells_new_from_out_of_date(history):
    root, con = history
    every = [r[0] for r in con.execute("SELECT id FROM sample")]
    opts = {"model": "m", "root": root}
    state = {sid: st for sid, _, _, st in graders.pending(con, every, "judge_cc", opts)}
    assert state == {11: "out_of_date", 12: "out_of_date", 24: "out_of_date", 25: "out_of_date", 26: "new",
                     13: "new", 42: "new", 10: "new"}
    ver = next(v for sid, _, v, _ in graders.pending(con, every, "judge_cc", opts) if sid == 11)
    add(con, 11, "judge_cc", 0.9, 1, at=10 ** 10, ver=ver)
    assert 11 not in {sid for sid, _, _, _ in graders.pending(con, every, "judge_cc", opts)}
