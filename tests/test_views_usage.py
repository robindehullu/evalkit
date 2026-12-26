"""The Usage page counts an answer the way fact_answer does: an answer that was replaced by a rerun or set aside is not
an answer any more (it still cost the machine its tokens and time)."""
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_dashboard_http import client, dash  # noqa: E402,F401  (fixtures)


def count(dash, sql):
    c = sqlite3.connect(dash.DB)
    try:
        return c.execute(sql).fetchone()[0]
    finally:
        c.close()


def test_the_answers_total_leaves_out_replaced_and_set_aside_answers(client, dash):
    """The fixture has 27 answers that count, and 3 that do not (2 replaced by a rerun, 1 set aside)."""
    valid = count(dash, "SELECT COUNT(*) FROM sample WHERE status = 'ok' AND superseded_by IS NULL"
                        " AND invalid_code IS NULL")
    every_reply = count(dash, "SELECT COUNT(*) FROM sample WHERE status = 'ok'")
    assert (valid, every_reply) == (27, 30)
    u = client.get("/api/usage")[1]
    assert u["total"]["answers"] == valid
    assert sum(d["answers"] for d in u["days"]) == valid
    assert u["total"]["imported"] == count(dash, "SELECT COUNT(*) FROM fact_answer WHERE valid AND imported") == 5
    assert sum(v["answers"] for v in u["variants"]) == valid


def test_tokens_and_time_still_count_every_reply_the_servers_gave(client, dash):
    u = client.get("/api/usage")[1]
    assert u["total"]["gen_tokens"] == count(dash, "SELECT SUM(gen_tokens) FROM sample")
    assert sum(v["gen_tokens"] for v in u["variants"]) == count(dash, "SELECT SUM(gen_tokens) FROM sample"
                                                                      " WHERE status = 'ok'")


def set_up_variants(dash, **status):
    """alpha and beta are one variant: they share the label `X` and take images; statuses as given, gamma keeps its own label."""
    c = sqlite3.connect(dash.DB)
    c.execute("UPDATE config SET label = 'X', vision = 1 WHERE name IN ('alpha', 'beta')")
    for name, st in status.items():
        c.execute("UPDATE config SET status = ? WHERE name = ?", (st, name))
    c.commit()
    c.close()


def test_a_variant_adds_up_its_configs(client, dash):
    set_up_variants(dash, alpha="active", beta="active")
    u = client.get("/api/usage")[1]
    v = {x["variant"]: x for x in u["variants"]}
    assert set(v) == {"X", "Textm Q2"}
    per = {r["config"]: r for r in dash.rows("SELECT * FROM usage_config")}
    assert v["X"]["answers"] == per["alpha"]["answers"] + per["beta"]["answers"] == 24
    assert v["X"]["gen_tokens"] == per["alpha"]["gen_tokens"] + per["beta"]["gen_tokens"]
    # the speed: the configs' mean speeds weighted by their replies
    want = ((per["alpha"]["tps"] * per["alpha"]["replies"] + per["beta"]["tps"] * per["beta"]["replies"])
            / (per["alpha"]["replies"] + per["beta"]["replies"]))
    assert v["X"]["tps"] == pytest.approx(want)


def test_variants_that_share_a_name_are_two_rows(client, dash):
    """alpha takes no images and beta does: one name, two variants, told apart by `vision`."""
    set_up_variants(dash)
    c = sqlite3.connect(dash.DB)
    c.execute("UPDATE config SET vision = 0 WHERE name = 'alpha'")
    c.commit()
    c.close()
    assert [(v["variant"], v["vision"]) for v in client.get("/api/usage")[1]["variants"] if v["variant"] == "X"] == [
        ("X", 1), ("X", 0)]


def test_an_archived_config_does_not_count_for_the_speed_of_its_variant(client, dash):
    set_up_variants(dash, alpha="archived", beta="preferred")
    v = {x["variant"]: x for x in client.get("/api/usage")[1]["variants"]}
    beta = {r["config"]: r for r in dash.rows("SELECT * FROM usage_config")}["beta"]
    assert v["X"]["tps"] == pytest.approx(beta["tps"])
    assert v["X"]["answers"] == 24   # its answers and tokens still add up


def test_a_model_adds_up_its_variants(client, dash):
    """textm has two variants (alpha's and gamma's), visionm one: a model's row is the sum of its variants, its speed
    their speeds weighted by replies, and it goes by the name the variants are shown with."""
    u = client.get("/api/usage")[1]
    v = {x["variant"]: x for x in u["variants"]}
    assert {k: x["model"] for k, x in v.items()} == {"Textm Q4": "textm", "Textm Q2": "textm", "Visionm Q8": "visionm"}
    m = {x["model"]: x for x in u["models"]}
    assert {k: x["name"] for k, x in m.items()} == {"textm": "Textm", "visionm": "Visionm"}
    q4, q2 = v["Textm Q4"], v["Textm Q2"]
    for key in ("answers", "gen_tokens", "active_hours"):
        assert m["textm"][key] == pytest.approx(q4[key] + q2[key])
        assert m["visionm"][key] == pytest.approx(v["Visionm Q8"][key])
    want = ((q4["tps"] * q4["speed_replies"] + q2["tps"] * q2["speed_replies"])
            / (q4["speed_replies"] + q2["speed_replies"]))
    assert m["textm"]["tps"] == pytest.approx(want)


def test_an_archived_variant_does_not_count_for_the_speed_of_its_model(client, dash):
    c = sqlite3.connect(dash.DB)
    c.execute("UPDATE config SET status = 'archived' WHERE name = 'gamma'")
    c.commit()
    c.close()
    u = client.get("/api/usage")[1]
    v = {x["variant"]: x for x in u["variants"]}
    m = {x["model"]: x for x in u["models"]}
    assert v["Textm Q2"]["tps"] is None and v["Textm Q2"]["speed_replies"] == 0
    assert m["textm"]["tps"] == pytest.approx(v["Textm Q4"]["tps"])
    assert m["textm"]["answers"] == v["Textm Q4"]["answers"] + v["Textm Q2"]["answers"]


def test_graders_with_the_same_count_come_in_name_order(client):
    g = client.get("/api/usage")[1]["graders"]
    assert [x["grader"] for x in g] == ["exact", "judge", "original_grade", "regex"]


def test_the_judges_grades_are_one_judge_line(client, dash):
    """Grades of the judge spec type are stored as `judge` or `judge_cc` (graders.GRADES_AS): Usage shows
    one `judge` line with their sum; the other graders keep their own lines."""
    before = {x["grader"]: x["n"] for x in client.get("/api/usage")[1]["graders"]}
    c = sqlite3.connect(dash.DB)
    sid = c.execute("SELECT id FROM sample WHERE status = 'ok' ORDER BY id LIMIT 1").fetchone()[0]
    for name, n in (("judge", 2), ("judge_cc", 3)):
        for i in range(n):
            c.execute("INSERT INTO grade(sample_id, grader, grader_version, score, passed, created_at)"
                      " VALUES (?, ?, ?, 1, 1, 0)", (sid, name, f"{name}@{i}"))
    c.commit()
    c.close()
    after = {x["grader"]: x["n"] for x in client.get("/api/usage")[1]["graders"]}
    assert after == {**before, "judge": before["judge"] + 5}


def test_a_test_config_is_in_no_usage_number(client, dash):
    """A config with status `test` is evalkit's own pipeline test: marking gamma one takes its answers, failed
    requests, runs and grades out of every number on the page."""
    c = sqlite3.connect(dash.DB)
    c.execute("UPDATE config SET status = 'test' WHERE name = 'gamma'")
    c.commit()
    c.close()
    real = "config_version_id IN (SELECT v.id FROM config_version v JOIN config g ON g.id = v.config_id" \
           " WHERE g.name <> 'gamma')"
    graded = f"FROM grade WHERE sample_id IN (SELECT id FROM sample WHERE {real})"
    assert count(dash, f"SELECT COUNT(*) FROM sample WHERE NOT ({real})") > 0
    u = client.get("/api/usage")[1]
    t = u["total"]
    assert t["configs"] == count(dash, "SELECT COUNT(DISTINCT v.config_id) FROM sample JOIN config_version v"
                                       f" ON v.id = sample.config_version_id WHERE sample.{real}")
    assert t["tasks"] == count(dash, "SELECT COUNT(DISTINCT v.task_id) FROM sample JOIN task_version v"
                                     f" ON v.id = sample.task_version_id WHERE {real}")
    assert t["runs"] == count(dash, f"SELECT COUNT(*) FROM run WHERE {real}")
    assert t["grades"] == count(dash, f"SELECT COUNT(*) {graded}")
    assert sum(g["n"] for g in u["graders"]) == t["grades"]
    tokens = count(dash, f"SELECT SUM(gen_tokens) FROM sample WHERE {real}")
    assert t["gen_tokens"] == sum(d["gen_tokens"] or 0 for d in u["days"]) == tokens
    assert t["errors"] == sum(d["errors"] for d in u["days"]) \
        == count(dash, f"SELECT COUNT(*) FROM sample WHERE status = 'error' AND {real}")
    assert "gamma" not in {r["config"] for r in dash.rows("SELECT * FROM usage_config")}
    assert "Textm Q2" not in {v["variant"] for v in u["variants"]}
