"""What the leaderboard pages used to decide themselves, now answered by the views and evalkit/combined.py: which
config heads a model variant, which configs are left out (test) or cannot take a suite, and the combined board."""
import contextlib
import itertools
import random
import sqlite3
import sys
from pathlib import Path

import pytest
import yaml

from evalkit import catalog, combined, db, migrations, sync

sys.path.insert(0, str(Path(__file__).parent))
from test_dashboard_http import client, dash  # noqa: E402,F401  (fixtures)


def set_config(dash, name, **cols):
    c = sqlite3.connect(dash.DB)
    c.execute(f"UPDATE config SET {', '.join(f'{k} = ?' for k in cols)} WHERE name = ?", (*cols.values(), name))
    c.commit()
    c.close()


@pytest.fixture(autouse=True)
def long_doc(dash):
    """long_context.doc as a long prompt (17k tokens): the short-context board drops it, so all three configs are on it."""
    long_prompt(dash)


def long_prompt(dash):
    with contextlib.closing(sqlite3.connect(dash.DB)) as con, con:
        con.execute("UPDATE task_version SET prompt = ? WHERE task_id = 'long_context.doc'", ("x " * 20000,))


def lb(client, suite="core", query="questions=all"):
    """A suite's board: with every question, unless the query picks capabilities (tests/test_capabilities.py)."""
    status, d = client.get(f"/api/leaderboard?suite={suite}&{query}")
    assert status == 200
    return d


# ---------- the model variant's headline config ----------

def scores(client):
    return {r["config"]: r["score"] for r in lb(client)["rows"]}


def heads(client):
    return {r["config"]: (r["variant_rank"], r["head"]) for r in lb(client)["rows"]}


def test_the_main_entry_heads_its_variant_whatever_is_preferred(client, dash):
    """margin.pick, as on the shared board: the highest score (or a faster one within a point of it)."""
    by = scores(client)
    best, worst = max(("alpha", "beta"), key=by.get), min(("alpha", "beta"), key=by.get)
    assert by[best] - by[worst] > 0.01
    set_config(dash, best, label="X", vision=1, status="active")
    set_config(dash, worst, label="X", vision=1, status="preferred")
    got = heads(client)
    assert got[best] == (1, best) and got[worst] == (2, best)


def test_a_config_that_is_not_archived_beats_an_archived_one(client, dash):
    by = scores(client)
    best, worst = max(("alpha", "beta"), key=by.get), min(("alpha", "beta"), key=by.get)
    set_config(dash, best, label="X", vision=1, status="archived")
    set_config(dash, worst, label="X", vision=1, status="active")
    got = heads(client)
    assert got[worst] == (1, worst) and got[best] == (2, worst)


def test_a_setup_that_takes_no_images_heads_its_own_variant_of_the_same_name(client, dash):
    """Both show as `X`: the preferred one does not hide the other, and the icon after its name tells them apart."""
    set_config(dash, "alpha", label="X", vision=0, status="active")
    set_config(dash, "beta", label="X", vision=1, status="preferred")
    rows = {r["config"]: (r["label"], r["variant_rank"], r["head"]) for r in lb(client)["rows"]}
    assert rows["alpha"] == ("X", 1, "alpha") and rows["beta"] == ("X", 1, "beta")
    assert {c["config"]: c["name"] for c in board(client)["configs"]} == {"alpha": "X", "beta": "X", "gamma": "Textm Q2"}
    missing = {c: v["missing"] for c, v in client.get("/api/labels")[1].items()}
    assert "vision" in missing["alpha"] and "vision" not in missing["beta"]


def test_thinking_off_and_the_further_efforts_are_one_variant_with_the_one_that_thinks(client, dash):
    set_config(dash, "alpha", label="X", vision=1, thinking=0, effort="off")
    set_config(dash, "beta", label="X", vision=1, thinking=1, effort=None)
    set_config(dash, "gamma", label="X · low", vision=1, thinking=1, effort="low", effort_of="beta")
    rows = lb(client)["rows"]
    assert len({r["head"] for r in rows}) == 1 and {r["label"] for r in rows} == {"X"}
    assert sorted(r["variant_rank"] for r in rows) == [1, 2, 3]
    labels = client.get("/api/labels")[1]
    assert {c: v["effort"] for c, v in labels.items()} == {"alpha": "off", "beta": "default", "gamma": "low"}
    assert not any("thinking" in v for v in labels.values())
    assert [v["variant"] for v in client.get("/api/usage")[1]["variants"]] == ["X"]


def test_the_shared_board_names_the_configs_of_a_variant_by_effort_and_says_which_variant(client, dash):
    set_config(dash, "alpha", label="X", vision=1, thinking=0, effort="off")
    set_config(dash, "beta", label="X", vision=1, thinking=1)
    rows = {c["config"]: (c["name"], c["variant"]) for c in board(client)["configs"]}
    assert rows["alpha"] == ("X · off", "X") and rows["beta"] == ("X · default", "X")
    assert rows["gamma"] == ("Textm Q2", "Textm Q2")


def test_a_config_without_a_label_is_its_own_variant(client, dash):
    assert {r["config"]: r["variant_rank"] for r in lb(client)["rows"]} == {"alpha": 1, "beta": 1, "gamma": 1}


# ---------- test configs and configs that cannot take a suite ----------

def test_test_configs_are_not_on_the_leaderboard(client, dash):
    set_config(dash, "gamma", status="test")
    d = lb(client)
    assert sorted(r["config"] for r in d["rows"]) == ["alpha", "beta"]
    assert "gamma" not in {r["config"] for r in d["cannot_take"]}


@pytest.fixture
def vision_suite(dash):
    """A suite of one question only beta (the config with vision) can take."""
    (dash.ROOT / "suites" / "seeing.yaml").write_text(yaml.safe_dump(
        {"description": "images only", "tasks": ["vision.count"], "params": {"max_tokens": 100}}))
    con = migrations.migrated(dash.DB)
    sync.run(con, dash.ROOT, log=lambda *a: None)
    con.close()
    return "seeing"


def test_configs_that_cannot_take_any_question_of_a_suite_are_listed_with_why(client, dash, vision_suite):
    d = lb(client, vision_suite)
    assert [r["config"] for r in d["rows"]] == ["beta"]   # it shares core's settings, so beta's answers are its answers
    assert [(c["config"], c["why"]) for c in d["cannot_take"]] == [("alpha", "no vision"), ("gamma", "no vision")]


def test_test_and_archived_configs_are_not_listed_as_unable(client, dash, vision_suite):
    set_config(dash, "alpha", status="archived")
    set_config(dash, "gamma", status="test")
    assert lb(client, vision_suite)["cannot_take"] == []


def test_a_config_that_can_take_some_of_a_suite_is_not_listed(client):
    assert lb(client, "core")["cannot_take"] == []   # alpha cannot take two of its seven questions


# ---------- the combined board ----------

def board(client, **q):
    """The combined board: short context and no vision, unless the query says otherwise, so every config is on it."""
    from urllib.parse import urlencode
    q = {"capabilities": "", **q}
    status, d = client.get("/api/combined?" + urlencode({k: ",".join(v) if isinstance(v, list) else v for k, v in q.items()}))
    assert status == 200, d
    return d


def test_test_configs_are_not_on_the_combined_board(client, dash):
    set_config(dash, "gamma", status="test")
    d = board(client)
    assert [c["config"] for c in d["configs"]] == ["alpha", "beta"]
    assert [m["config"] for m in d["models"]] == ["alpha", "beta"]


def test_archived_configs_come_with_the_option(client, dash):
    set_config(dash, "beta", status="archived")
    d = board(client)
    assert [c["config"] for c in d["configs"]] == ["alpha", "gamma"] and d["archived_configs"] == 1
    d = board(client, archived="1")
    assert [c["config"] for c in d["configs"]] == ["alpha", "beta", "gamma"]
    assert [m["config"] for m in board(client, archived="1", configs=["beta"])["models"]] == ["beta"]


def test_configs_that_share_a_label_show_their_names(client, dash):
    set_config(dash, "alpha", label="X", vision=1)
    set_config(dash, "beta", label="X", vision=1)
    assert {c["config"]: c["name"] for c in board(client)["configs"]} == {
        "alpha": "X · alpha", "beta": "X · beta", "gamma": "Textm Q2"}


def test_no_models_ticked_is_an_empty_board(client):
    d = board(client, configs="")
    assert d["models"] == [] and d["common"] == 0 and d["pool"] == 5
    d = board(client, suites="")
    assert d["pool"] == 0 and not any(s["selected"] for s in d["suites"])


@pytest.mark.parametrize("q", [{"capabilities": "nope"}, {"weight": "nope"}, {"suites": "nope"}, {"configs": "nope"},
                               {"archived": "2"}])
def test_a_selection_the_board_does_not_have_is_400(client, q):
    from urllib.parse import urlencode
    status, body = client.get("/api/combined?" + urlencode(q))
    assert status == 400 and "error" in body


def test_collections_are_not_combined_suites(client):
    assert [s["name"] for s in board(client)["suites"]] == ["core", "extra"]


# ---------- the widest fair comparison ----------

def item(scores):
    return {"scores": dict(scores)}


def scores_on_shared(cs, pool):
    """The rule written out: how many scores these configs have on the questions every one of them answered."""
    return len(cs) * sum(all(c in i["scores"] for c in cs) for i in pool) if len(cs) >= 2 else 0


def brute(cs, pool):
    best, value = list(cs), scores_on_shared(cs, pool)
    for k in range(1, len(cs) + 1):
        for sub in itertools.combinations(cs, k):
            v = scores_on_shared(sub, pool)
            if v > value or (v == value and len(sub) > len(best)):
                best, value = list(sub), v
    return set(best), value


def test_the_widest_fair_comparison_is_the_most_scores_on_shared_questions():
    pool = [item({"a": 1, "b": 1, "c": 1, "d": 1}), item({"a": 1, "b": 1, "c": 1}), item({"a": 1, "b": 1}),
            item({"a": 1, "b": 1, "d": 1}), item({"a": 1, "b": 1, "c": 1})]
    # {a, b}: 2 scores on each of the 5 questions = 10; adding c leaves out the two it has not answered (3 x 3 = 9)
    assert combined._best_set(["a", "b", "c", "d"], pool) == {"a", "b"}


def test_the_widest_fair_comparison_matches_trying_every_subset():
    rng = random.Random(7)
    for _ in range(25):
        cs = [chr(97 + k) for k in range(rng.randint(2, 7))]
        pool = [item({c: 1 for c in cs if rng.random() < .7}) for _ in range(12)]
        got = combined._best_set(cs, pool)
        want, value = brute(cs, pool)
        assert scores_on_shared(got, pool) == value and len(got) == len(want)   # not which of two equals


def test_beyond_fourteen_configs_the_least_covered_are_dropped_first():
    cs = [f"c{k:02d}" for k in range(16)]
    pool = [item({c: 1 for c in cs[: 16 - k]}) for k in range(12)]   # c15 answers the least, c00 the most
    got = combined._best_set(cs, pool)
    assert len(got) >= 2 and "c00" in got and "c15" not in got


# ---------- the variant name: the stored label (configs.display_name) ----------

def test_every_page_names_a_variant_the_same_way(client, dash):
    set_config(dash, "alpha", label="Other")
    set_config(dash, "beta", label="Shown")
    want = {"alpha": "Other", "beta": "Shown", "gamma": "Textm Q2"}
    assert {c: v["label"] for c, v in client.get("/api/labels")[1].items()} == want
    assert {r["config"]: r["label"] for r in lb(client)["rows"]} == want
    assert {c["config"]: c["label"] for c in board(client)["configs"]} == want
    assert {v["variant"] for v in client.get("/api/usage")[1]["variants"]} == set(want.values())


def test_a_config_that_cannot_take_a_suite_comes_with_its_variant(client, dash, vision_suite):
    set_config(dash, "alpha", label="Seen-less")
    assert [(c["config"], c["label"]) for c in lb(client, vision_suite)["cannot_take"]] == [
        ("alpha", "Seen-less"), ("gamma", "Textm Q2")]


# ---------- retired configs ----------

def test_a_retired_config_stays_on_its_leaderboard_marked_retired(client, dash):
    before = {r["config"]: r for r in lb(client)["rows"]}
    assert not any(r["retired"] for r in before.values())
    (dash.ROOT / "configs" / "gamma.yaml").unlink()   # its yaml is gone: sync retires it
    con = db.connect(dash.DB)
    sync.run(con, dash.ROOT, log=lambda *a: None)
    con.commit()
    con.close()
    after = {r["config"]: r for r in lb(client)["rows"]}
    assert after["gamma"]["retired"] and not after["alpha"]["retired"]
    assert after["gamma"]["answers"] == before["gamma"]["answers"]   # its answers still count
    assert after["gamma"]["score"] == before["gamma"]["score"]


# ---------- answers that wait for a score ----------

def waiting(judge=0, rejudge=0, grader=0):
    return {"judge": judge, "rejudge": rejudge, "grader": grader}


def test_the_boards_count_the_answers_that_wait_for_a_score(client, dash):
    got = {c["config"]: c["unscored"] for c in board(client)["configs"]}
    # judge: never judged; rejudge: judged by an older judge only (the fixture's `judge` grades)
    assert got == {"alpha": {"core": waiting(judge=2, rejudge=2)}, "beta": {"core": waiting(judge=1, rejudge=2)},
                   "gamma": {"core": waiting(judge=1)}}
    assert {r["config"]: r["unscored"] for r in lb(client, "core")["rows"]} == {c: s["core"] for c, s in got.items()}


def test_an_answer_no_grader_has_seen_waits_for_a_score(client, dash):
    with contextlib.closing(sqlite3.connect(dash.DB)) as con, con:
        sid, config = con.execute(
            "SELECT sample_id, config FROM scope_answer WHERE counts AND scope = 'core' AND task_id = 'math.add'"
            " AND grading = 'graded' ORDER BY sample_id").fetchone()
        con.execute("DELETE FROM grade WHERE sample_id = ?", (sid,))
    row = next(c for c in board(client)["configs"] if c["config"] == config)
    assert row["unscored"]["core"]["grader"] == 1


def test_the_combined_board_names_only_the_gaps(client):
    """A suite is in a config's gaps when an answer that counts here is missing or waits for a score, ticked or not."""
    d = board(client)
    gaps = {c["config"]: {g["suite"]: (g["graded"], g["askable"], g["unscored"]) for g in c["gaps"]} for c in d["configs"]}
    assert gaps == {"alpha": {"core": (7, 10, waiting(judge=2, rejudge=2))}, "beta": {"core": (8, 10, waiting(judge=1, rejudge=2))},
                    "gamma": {"core": (2, 10, waiting(judge=1))}}
    assert [c["gaps"] for c in board(client, suites="core")["configs"]] == [c["gaps"] for c in d["configs"]]


def test_every_category_is_in_one_group():
    listed = [c for cats in catalog.CATEGORY_GROUPS.values() for c in cats]
    assert sorted(listed) == sorted(catalog.CATEGORIES)


def test_groups_do_not_change_the_combined_score(client):
    """A column is the mean of its categories (or of their tasks, weighted by task); the score weighs the categories."""
    for weight in combined.WEIGHTS:
        d = board(client, weight=weight)
        assert "Facts & writing" in [g["name"] for g in d["groups"]]
        for m in d["models"]:
            cats = m["categories"]
            if weight == "category":
                assert m["score"] == pytest.approx(sum(cats.values()) / len(cats))
                for g in d["groups"]:
                    has = [cats[c] for c in g["categories"] if c in cats]
                    assert m["groups"].get(g["name"]) == (pytest.approx(sum(has) / len(has)) if has else None)


def test_a_suite_board_groups_by_answer(client):
    d = lb(client)
    assert [g["name"] for g in d["groups"]] == ["Math & logic", "Facts & writing", "Images", "Long documents"]
    alpha = d["group_heat"]["alpha"]
    assert alpha["Math & logic"] == d["heat"]["alpha"]["math"]
    assert min(d["heat"]["alpha"][c] for c in ("knowledge", "writing")) <= alpha["Facts & writing"] <= max(
        d["heat"]["alpha"][c] for c in ("knowledge", "writing"))
    assert d["na_groups"]["alpha"] == {"Images": "no vision", "Long documents": "prompt does not fit in its 4k context"}


# ---------- short, medium and long tasks (evalkit/task_length.py) ----------

@pytest.fixture
def timed(dash):
    """Every task of alpha, beta and gamma answered in its own time: the order of the ids, so the groups are known."""
    with contextlib.closing(sqlite3.connect(dash.DB)) as con, con:
        ids = [t for t, in con.execute("SELECT DISTINCT task_id FROM task_version ORDER BY task_id")]
        for n, t in enumerate(ids):
            con.execute("UPDATE sample SET duration_s = ? WHERE task_version_id IN (SELECT id FROM task_version WHERE task_id = ?)",
                        (2.0 ** n, t))
    return dash


def lengths_of(dash):
    with contextlib.closing(db.connect(dash.DB, readonly=True)) as con:
        d = combined.Data(con)
        return d, combined.task_lengths(d)[0]


def test_a_group_shows_only_its_tasks_and_weighs_them_the_same(client, timed):
    d, group = lengths_of(timed)
    every = board(client)
    assert every["tasks"] is None and [g["name"] for g in every["lengths"]] == ["short", "medium", "long"]
    assert sum(g["n"] for g in every["lengths"]) == every["common"] > 0
    chosen = [m["config"] for m in every["models"]]
    for g in every["lengths"]:
        shown = board(client, tasks=g["name"])
        assert (shown["tasks"], shown["common"], shown["lengths"]) == (g["name"], every["common"], every["lengths"])
        mine = [i for k, i in d.items.items() if group[k] == g["name"] and "vision" not in i["needs"]
                and "long_context" not in i["needs"] and all(i["scores"].get(c) is not None for c in chosen)]
        assert g["n"] == len(mine) and [m["config"] for m in shown["models"]] == chosen
        for m in shown["models"]:
            assert m["n"] == len(mine)
            if mine:
                want = sum(i["scores"][m["config"]] for i in mine) / len(mine)
                assert m["score"] == pytest.approx(want)
                assert shown["by_variant"]["rows"][m["config"]]["score"] == pytest.approx(want)
                assert shown["over_duration"]["curves"][m["config"]][-1][1] == pytest.approx(want)


def test_what_is_selected_moves_no_task(client, timed):
    """The groups come from every task and every config in use: another selection only leaves tasks out."""
    d, group = lengths_of(timed)
    for q in ({"configs": "beta"}, {"configs": "alpha,beta"}, {"configs": "beta", "capabilities": "vision,long_context"}):
        b = board(client, **q)
        cs, off = [m["config"] for m in b["models"]], {"vision", "long_context"} - set(q.get("capabilities", "").split(","))
        want = [sum(group[k] == g for k, i in d.items.items() if not off & set(i["needs"])
                    and all(i["scores"].get(c) is not None for c in cs)) for g in ("short", "medium", "long")]
        assert [g["n"] for g in b["lengths"]] == want


def test_a_category_kept_apart_counts_only_when_its_suite_is_ticked_and_moves_no_task(client, timed, monkeypatch):
    """catalog.APART: a suite of only such tasks is offered unticked, and its tasks decide no one's length."""
    everything = {s["name"] for s in board(client)["suites"] if s["selected"]}
    monkeypatch.setattr(catalog, "APART", frozenset({"math"}))
    b = board(client)
    assert everything == {"core", "extra"} and {s["name"]: s["selected"] for s in b["suites"]} == {"core": True, "extra": False}
    assert board(client, suites="extra")["pool"] == 2
    d, group = lengths_of(timed)
    assert {i["category"] for k, i in d.items.items() if group[k] is None and i["scores"]} == {"math"}


def test_an_unknown_group_of_tasks_is_a_bad_request(client):
    status, d = client.get("/api/combined?tasks=hard")
    assert status == 400 and "short, medium, long" in str(d)


def test_the_table_has_the_main_entries_or_the_rows_that_are_open(client, timed):
    """What a group's rows say is what the board of that group says of them, whatever group the board shows."""
    every = board(client)
    mains = {v["id"] for v in every["by_variant"]["variants"]}
    for g in every["lengths"]:
        shown = board(client, tasks=g["name"], within=1)
        assert shown["lengths"] == every["lengths"]   # neither the group shown nor a limit changes the table
        if not g["n"]:
            assert (g["rows"], g["picks"], g["mark"], g["highest"]) == ({}, {}, None, None)
            continue
        own = {m["config"]: m for m in shown["models"]}
        assert set(g["picks"]) == mains and set(g["rows"]) == set(g["picks"].values())
        for c, r in g["rows"].items():
            assert r["score"] == pytest.approx(own[c]["score"]) and r["duration"] == pytest.approx(own[c]["task_duration_s"])
    one = board(client, leads_of="beta")
    assert all(set(g["rows"]) <= {"beta"} for g in one["lengths"]) and any(g["rows"] for g in one["lengths"])
