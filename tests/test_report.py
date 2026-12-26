"""Golden numbers: what `evalkit report`, the dashboard's leaderboards and the runner's "to run" give on the fixture
history (test_fixture.py). They pin the numbers from before the ledger views owned the rules.

Two cases differed between the report and the dashboard. The tests expect the right answer:
- collections: the dashboard counted an answer once for every member suite holding its question with the same
  params (extra is part of core), so `both` scored math twice. The report counted each answer once. Right: once.
- tokens: the report counted an answer without a token count (imported) as 0 tokens; the dashboard left it out.
  Right: left out, an unknown count is not zero.
"""
import contextlib
import importlib
import io
import re
import sqlite3
import sys
from pathlib import Path

import pytest

from evalkit import combined, migrations, report, runner, suites, tasks

sys.path.insert(0, str(Path(__file__).parent))
import test_fixture as F  # noqa: E402

DASHBOARD = Path(__file__).resolve().parents[1] / "dashboard"


@pytest.fixture
def history(tmp_path):
    root, path = F.synced(tmp_path)
    con = migrations.migrated(path)
    yield root, path, con
    con.close()


@pytest.fixture
def dash(history, monkeypatch):
    root, path, con = history
    monkeypatch.syspath_prepend(str(DASHBOARD.parent))
    server = importlib.import_module("dashboard.server")
    monkeypatch.setattr(server, "ROOT", root)
    monkeypatch.setattr(server, "DB", path)
    return server


def report_table(con, root, monkeypatch, name, by=None):
    """{(config, key): {column: text}} of `evalkit report -s name`, read from the printed table."""
    defs = suites.load_all(root)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        report.report(con, suites.parts(name, defs, tasks.discover(root)), None, by, root=root,
                      title=name if suites.is_collection(name, defs) else None)
    lines = out.getvalue().splitlines()
    i = next(n for n, l in enumerate(lines) if set(l.replace(" ", "")) == {"-"})
    starts = [m.start() for m in re.finditer(r"-+", lines[i])]
    cut = lambda l: [l[a:b].strip() for a, b in zip(starts, starts[1:] + [None])]
    head = cut(lines[i - 1])
    table = {}
    for l in lines[i + 1:]:
        if not l.strip() or l.startswith("n/a"):
            break
        row = dict(zip(head, cut(l)))
        table[(row["config"], row[head[1]] if by else None)] = row
    na = [l for l in lines if l.startswith("n/a")]
    return table, na


COLS = ("answers", "graded", "score", "pass%", "generation tok/s", "tokens/answer", "VRAM MiB")


def numbers(table):
    return {k: tuple(v[c] for c in COLS) for k, v in table.items()}


CORE = {("alpha", None): ("8", "7", "0.61", "57", "40.0", "24", "1200"),
        ("beta", None): ("11", "11", "0.77", "73", "20.0", "100", "3000"),
        ("gamma", None): ("3", "2", "0.50", "50", "20.0", "30", "-")}
CORE_NA = ["n/a, not in its score: alpha: 1 question (no vision)",
           "n/a, not in its score: alpha: 1 question (prompt does not fit in its 4k context)",
           "n/a, not in its score: gamma: 1 question (no vision)"]


def test_report_of_a_suite(history, monkeypatch):
    root, _, con = history
    table, na = report_table(con, root, monkeypatch, "core")
    assert {k: v for k, v in numbers(table).items() if k[0] != "gamma"} == \
        {k: v for k, v in CORE.items() if k[0] != "gamma"}
    assert na == CORE_NA
    # out of date and still counted: alpha's math.mul from an older config version
    out_of_date = table[("alpha", None)].get("out of date", table[("alpha", None)].get("stale"))
    assert out_of_date == "1"


def test_report_leaves_unknown_token_counts_out(history, monkeypatch):
    root, _, con = history
    table, _ = report_table(con, root, monkeypatch, "core")
    assert numbers(table)[("gamma", None)] == CORE[("gamma", None)]


def test_report_by_task(history, monkeypatch):
    root, _, con = history
    table, _ = report_table(con, root, monkeypatch, "core", by="task")
    got = numbers(table)
    assert got[("alpha", "math.add")] == ("2", "2", "0.50", "50", "45.0", "30", "1200")
    assert got[("alpha", "math.mul")] == ("1", "1", "1.00", "100", "30.0", "30", "1000")   # older config version
    assert got[("alpha", "math.old")] == ("1", "1", "0.00", "0", "40.0", "20", "1000")     # current task version only
    assert got[("alpha", "writing.essay")] == ("2", "1", "0.80", "100", "40.0", "20", "1000")  # one awaits the judge
    assert got[("alpha", "knowledge.capital")] == ("2", "2", "0.75", "50", "40.0", "20", "1000")
    assert got[("beta", "vision.count")] == ("2", "2", "0.50", "50", "20.0", "100", "3000")
    assert ("alpha", "vision.count") not in got and ("alpha", "long_context.doc") not in got   # n/a
    assert len(got) == 15


def test_report_of_collections_counts_each_answer_once(history, monkeypatch):
    root, _, con = history
    both, _ = report_table(con, root, monkeypatch, "both")
    assert numbers(both)[("alpha", None)] == CORE[("alpha", None)]
    assert numbers(both)[("beta", None)] == CORE[("beta", None)]
    every, _ = report_table(con, root, monkeypatch, "everything")
    assert numbers(every)[("alpha", None)] == ("9", "7", "0.61", "57", "42.2", "43", "1200")
    assert numbers(every)[("beta", None)] == ("12", "11", "0.77", "73", "20.4", "100", "3000")


def test_report_of_an_ungraded_suite(history, monkeypatch):
    root, _, con = history
    table, na = report_table(con, root, monkeypatch, "speed")
    assert numbers(table) == {("alpha", None): ("1", "0", "-", "-", "60.0", "200", "1000"),
                              ("beta", None): ("1", "0", "-", "-", "25.0", "100", "1000")}
    assert na == []


LB_KEYS = ("answers", "expected", "graded", "score", "pass", "tps", "task_duration_s", "tokens", "vram", "energy_j", "imported",
           "imported_answers")
LB_CORE = {"beta": (11, 14, 11, 17 / 22, 8 / 11, 20.0, 1.0, 100.0, 3000, 100.0, 0, 0),
           "alpha": (8, 10, 7, 4.3 / 7, 4 / 7, 40.0, 1.0, 23.75, 1200, 100.0, 0, 0),
           "gamma": (3, 12, 2, 0.5, 0.5, 20.0, None, 30.0, None, None, 1, 3)}


def board(lb):
    return {r["config"]: tuple(pytest.approx(r[k]) if isinstance(r[k], float) else r[k] for k in LB_KEYS)
            for r in lb["rows"]}


def test_leaderboard_of_a_suite(dash):
    lb = dash.leaderboard("core")
    assert [r["config"] for r in lb["rows"]] == ["beta", "alpha", "gamma"]
    assert board(lb) == LB_CORE
    assert lb["n_tasks"] == 7 and lb["reps"] == 2
    assert lb["na"] == {"alpha": {"long_context.doc": "prompt does not fit in its 4k context",
                                  "vision.count": "no vision"}, "gamma": {"vision.count": "no vision"}}
    assert {c: v["missing"] for c, v in dash.labels().items()} == {
        "alpha": {"long_context": "prompt does not fit in its 4k context", "vision": "no vision"},
        "beta": {}, "gamma": {"vision": "no vision"}}
    assert lb["heat"] == {"alpha": {"knowledge": 0.75, "math": 0.5, "writing": 0.8},
                          "beta": {"knowledge": 1.0, "long_context": 1.0, "math": 0.8, "vision": 0.5,
                                   "writing": 0.75},
                          "gamma": {"math": 0.5}}
    assert [(t["task_id"], round(t["mean"], 3)) for t in lb["tasks"]] == [
        ("math.mul", 0.5), ("math.old", 0.5), ("vision.count", 0.5), ("writing.essay", 0.775), ("math.add", 0.833),
        ("knowledge.capital", 0.875), ("long_context.doc", 1.0)]
    assert lb["categories"] == ["knowledge", "long_context", "math", "vision", "writing"]


def test_leaderboard_of_a_collection_counts_each_answer_once(dash):
    both = dash.leaderboard("both")
    assert board(both) == LB_CORE
    assert both["n_tasks"] == 7
    assert both["heat"] == dash.leaderboard("core")["heat"]
    every = dash.leaderboard("everything")
    assert every["n_tasks"] == 8
    assert board(every) == {
        "beta": (12, 15, 11, 17 / 22, 8 / 11, 245 / 12, 11 / 8, 100.0, 3000, 1500 / 12, 0, 0),
        "alpha": (9, 11, 7, 4.3 / 7, 4 / 7, 380 / 9, 9 / 6, 390 / 9, 1200, 1200 / 9, 0, 0),
        "gamma": (3, 13, 2, 0.5, 0.5, 20.0, None, 30.0, None, None, 1, 3)}


def test_leaderboard_of_an_ungraded_suite(dash):
    lb = dash.leaderboard("speed")
    assert board(lb) == {"alpha": (1, 1, 0, None, None, 60.0, 4.0, 200.0, 1000, 400.0, 0, 0),
                         "beta": (1, 1, 0, None, None, 25.0, 4.0, 100.0, 1000, 400.0, 0, 0)}


def test_combined_view(history):
    ov = combined.Data(history[2])
    assert {c: {s: ov.coverage(c, s) for s in ("core", "extra")} for c in ov.configs} == {"alpha": {"core": (7, 10), "extra": (2, 2)}, "beta": {"core": (11, 14), "extra": (2, 2)},
                              "gamma": {"core": (2, 12), "extra": (2, 2)}}
    items = {i["task_id"]: i for i in ov.items.values()}
    assert sorted(items) == ["knowledge.capital", "long_context.doc", "math.add", "math.mul", "math.old",
                             "vision.count", "writing.essay"]
    assert items["math.add"]["suites"] == ["core", "extra"]
    assert items["math.add"]["scores"] == {"alpha": 0.5, "beta": 1.0, "gamma": 1.0}
    assert items["math.mul"]["scores"] == {"alpha": 1.0, "beta": 0.5, "gamma": 0.0}
    assert items["math.mul"]["graded"] == {"alpha": [1], "beta": [1, 2], "gamma": [1]}
    assert items["writing.essay"]["graded"] == {"alpha": [2], "beta": [1, 2]}
    assert ov.na == {"alpha": {"vision.count": "no vision", "long_context.doc": "prompt does not fit in its 4k context"},
                     "gamma": {"vision.count": "no vision"}}
    assert items["vision.count"]["needs"] == ["vision"] and items["math.add"]["needs"] == []
    assert {c: (v["tps"], v["imported"]) for c, v in ov.configs.items()} == {
        "alpha": (40.0, 0), "beta": (20.0, 0), "gamma": (20.0, 1)}


def dry_run(con, root, suite, config):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        runner.run(con, root, suite, config, dry_run=True)
    text = out.getvalue()
    m = re.search(r"(\d+) tasks x (\d+) reps = (\d+) answers; (\d+) reused, (\d+) to run", text)
    stale = re.search(r"\((\d+) (?:stale|out of date)", text)
    not_asked = sorted(re.findall(r"not asked: (\S+)", text))
    return tuple(map(int, m.groups())) + (int(stale.group(1)) if stale else 0,), not_asked


@pytest.mark.parametrize("suite, config, counts, not_asked", [
    # alpha: math.mul rep 1 exists only from an older config version, rep 2 failed and its other answer is
    # invalid, math.old rep 1 failed
    ("core", "alpha", (5, 2, 10, 7, 3, 0), ["long_context.doc", "vision.count"]),
    ("core", "beta", (7, 2, 14, 11, 3, 0), []),
    ("core", "gamma", (6, 2, 12, 0, 12, 0), ["vision.count"]),   # imported answers are run again
    ("speed", "alpha", (1, 1, 1, 1, 0, 0), []),
    ("extra", "alpha", (2, 1, 2, 1, 1, 0), []),
])
def test_runner_to_run(history, suite, config, counts, not_asked):
    root, _, con = history
    assert dry_run(con, root, suite, config) == (counts, not_asked)


def live_run(dash, run_id, monkeypatch):
    run = dict(dash.rows("SELECT * FROM fact_run WHERE run_id=?", (run_id,))[0], state="running")
    monkeypatch.setattr(dash, "runs", lambda limit=30: [run])
    monkeypatch.setattr(dash, "live_studies", lambda: [])
    monkeypatch.setattr(dash, "run_eta", lambda r: None)
    return dash.live()["active"][0]


def test_live_progress_matches_the_runner(dash, monkeypatch):
    a = live_run(dash, 3, monkeypatch)   # alpha's current version on core
    assert {k: a["progress"][k] for k in ("done", "total", "reused", "out_of_date")} == \
        {"done": 7, "total": 10, "reused": 0, "out_of_date": 0}
    assert a["progress"]["score"] == pytest.approx(0.55)
    todo = [(x["task_id"], x["rep"], x["status"]) for x in a["reps"] if x["status"] in ("pending", "running")]
    assert todo == [("math.mul", 1, "running")]
    b = live_run(dash, 4, monkeypatch)   # beta
    assert {k: b["progress"][k] for k in ("done", "total", "reused", "out_of_date")} == \
        {"done": 11, "total": 14, "reused": 0, "out_of_date": 0}
    todo = sorted((x["task_id"], x["rep"], x["status"]) for x in b["reps"] if x["status"] in ("pending", "running"))
    assert todo == [("knowledge.capital", 2, "running"), ("math.old", 2, "pending")]


def test_a_running_run_lists_every_rep_of_every_task_of_its_suite(dash, monkeypatch):
    """Answered, being worked on, waiting and n/a, however many there are; the task being worked on comes first."""
    a = live_run(dash, 3, monkeypatch)   # alpha on core: 7 tasks x 2 reps, of which it cannot take 2
    slots = {(r["task_id"], r["rep"]) for r in dash.rows(
        "SELECT sl.task_id, sl.rep FROM suite_version_slot sl JOIN run r ON r.suite_version_id = sl.suite_version_id"
        " WHERE r.id = 3")}
    assert {(x["task_id"], x["rep"]) for x in a["reps"] if x["status"] != "na"} \
        == {s for s in slots if s[0] not in ("long_context.doc", "vision.count")}
    assert [(x["task_id"], x["rep"], x["na"]) for x in a["reps"] if x["status"] == "na"] == [
        ("long_context.doc", None, "prompt does not fit in its 4k context"), ("vision.count", None, "no vision")]
    assert a["reps"][0]["task_id"] == "math.mul"
    c = sqlite3.connect(dash.DB)   # beta without its answers: nothing is done, and every task is still listed
    c.execute("UPDATE sample SET invalid_code = (SELECT MIN(code) FROM invalid_reason) WHERE status = 'ok' AND config_version_id ="
              " (SELECT config_version_id FROM run WHERE id = 4)")
    c.commit()
    c.close()
    b = live_run(dash, 4, monkeypatch)
    waiting = {(x["task_id"], x["rep"]) for x in b["reps"] if x["status"] in ("pending", "running")}
    assert waiting == slots - {("long_context.doc", 2)} and len(slots) == 14   # its request failed in this run
    assert {(x["task_id"], x["rep"]) for x in b["reps"]} == slots


def test_report_by_label_counts_each_label_of_a_task(history, monkeypatch):
    """A task with several labels counts under each of them; a task without labels under (none)."""
    root, _, con = history
    labels = {"math.add": ["arithmetic", "easy"], "math.mul": ["arithmetic"], "knowledge.capital": ["easy", "facts"]}
    for tid, ls in labels.items():
        f = root / "tasks" / tid.replace(".", "/") / "task.yaml"
        spec = F.yaml.safe_load(f.read_text())
        f.write_text(F.yaml.safe_dump({**spec, "labels": ls}))
    tasks.sync(con, root)   # labels are not part of a task version: the same versions, relabelled
    table, _ = report_table(con, root, monkeypatch, "core", by="label")
    got = {k: v["answers"] for k, v in table.items() if k[0] == "alpha"}
    # alpha: math.add 2 answers, math.mul 1, knowledge.capital 2, writing.essay 2, math.old 1
    assert got == {("alpha", "arithmetic"): "3", ("alpha", "easy"): "4", ("alpha", "facts"): "2",
                   ("alpha", "(none)"): "3"}
