"""What the dashboard serves is what the views say: leaderboard rows, the run preview (the to_run view and the
estimate, no `evalkit run --dry-run` scraping), and the queue's cached estimates. Uses the fixture history."""
import sqlite3
import subprocess

import pytest

from evalkit import estimate
from test_views_board import long_prompt  # noqa: E402
from test_dashboard_http import client, dash  # noqa: F401  (fixtures)


def view_rows(dash, sql, args=()):
    with dash.con() as c:
        return [dict(r) for r in c.execute(sql, args)]


# ---------- leaderboards ----------

def test_leaderboard_rows_are_the_view_rows(client, dash):
    status, lb = client.get("/api/leaderboard?suite=core&questions=all")
    assert status == 200
    want = {r["config"]: r for r in view_rows(dash, "SELECT * FROM leaderboard WHERE scope = 'core'")}
    assert {r["config"] for r in lb["rows"]} == set(want)
    for r in lb["rows"]:
        for k in ("answers", "expected", "graded", "score", "pass", "tps", "task_duration_s", "tokens", "energy_j", "last"):
            assert r[k] == want[r["config"]][k], (r["config"], k)


def test_vram_is_served_in_gib(client, dash):
    lb = client.get("/api/leaderboard?suite=core&questions=all")[1]
    beta = next(r for r in lb["rows"] if r["config"] == "beta")
    assert beta["vram"] == 3000 and beta["vram_gib"] == pytest.approx(3000 / 1024)
    gamma = next(r for r in lb["rows"] if r["config"] == "gamma")
    assert gamma["vram_gib"] is None


def test_suites_come_with_their_description(client):
    status, suites = client.get("/api/suites")
    assert status == 200
    core = next(s for s in suites if s["name"] == "core")
    assert core["n_tasks"] == 7 and core["reps"] == 2 and "description" in core


# ---------- the run preview ----------

def to_run_count(dash, suite, config):
    return view_rows(dash, "SELECT COUNT(*) AS n FROM to_run WHERE suite = ? AND config = ?", (suite, config))[0]["n"]


@pytest.mark.parametrize("suite, config", [("core", "alpha"), ("core", "beta"), ("extra", "alpha"), ("speed", "alpha")])
def test_the_preview_is_the_to_run_view(client, dash, suite, config, monkeypatch):
    def no_subprocess(*a, **k):
        raise AssertionError(f"the preview started a process: {a}")
    monkeypatch.setattr(subprocess, "run", no_subprocess)
    status, p = client.get(f"/api/queue/preview?suite={suite}&config={config}")
    assert status == 200
    assert p["to_run"] == to_run_count(dash, suite, config)
    assert p["to_run"] + p["reused"] == view_rows(
        dash, "SELECT COUNT(*) AS n FROM suite_version_slot sl WHERE sl.suite_version_id = (SELECT current_version_id"
              " FROM suite WHERE name = ?) AND NOT EXISTS (SELECT 1 FROM config_task_na n WHERE n.config = ? AND"
              " n.task_id = sl.task_id)", (suite, config))[0]["n"]


def test_the_preview_estimates_the_time(client):
    p = client.get("/api/queue/preview?suite=core&config=alpha")[1]
    assert p["to_run"] == 3 and p["reused"] == 7
    assert p["eta_s"] and p["eta_s"] > 0 and p["basis"]


def test_the_preview_of_a_finished_suite_has_nothing_to_run(client, dash):
    # beta's speed run is the one thing in `speed`: done
    p = client.get("/api/queue/preview?suite=speed&config=beta")[1]
    assert p["to_run"] == 0 and p["eta_s"] == 0


def test_the_preview_of_an_unknown_suite_or_config_is_404(client):
    assert client.get("/api/queue/preview?suite=nope&config=alpha")[0] == 404
    assert client.get("/api/queue/preview?suite=core&config=nope")[0] == 404
    assert client.get("/api/queue/preview")[0] == 400


def test_the_preview_says_when_a_sync_is_due(client, dash):
    """The preview's numbers are as of the last sync: it lists what changed since (sync.due), [] when nothing did."""
    assert client.get("/api/queue/preview?suite=core&config=alpha")[1]["sync_due"] == []
    suite = dash.ROOT / "suites" / "core.yaml"
    suite.write_text(suite.read_text() + "\n# edited after the sync\n")
    assert client.get("/api/queue/preview?suite=core&config=alpha")[1]["sync_due"] == ["suites"]


# ---------- the queue's estimates are cached ----------

@pytest.fixture
def plans(monkeypatch):
    """The estimate.plan calls the dashboard makes."""
    calls = []
    real = estimate.plan

    def counting(*a, **k):
        calls.append((a, {key: v for key, v in k.items() if key != "con"}))
        return real(*a, **k)
    monkeypatch.setattr(estimate, "plan", counting)
    return calls


def queue_three(client):
    for suite, config in (("core", "alpha"), ("core", "beta"), ("extra", "alpha")):
        assert client.post("/api/queue/add", {"suite": suite, "config": config})[0] == 200


def test_queue_estimates_are_not_recomputed_on_every_poll(client, plans):
    queue_three(client)
    plans.clear()
    for _ in range(5):
        status, q = client.get("/api/queue")
        assert status == 200
    assert len(plans) <= 3   # once per waiting item, however often the page asks
    waiting = [x for x in q["items"] if x["state"] == "waiting"]
    assert all(x["estimate"]["to_run"] is not None for x in waiting)
    # the queue puts items that need the same model server together: core/alpha, extra/alpha, then core/beta
    assert {(x["suite"], x["config"]): x["estimate"]["to_run"] for x in waiting} == {
            ("core", "alpha"): 3, ("extra", "alpha"): 1, ("core", "beta"): 3}


def test_queue_estimates_follow_the_database(client, dash, plans):
    queue_three(client)
    client.get("/api/queue")
    plans.clear()
    client.get("/api/queue")
    assert not plans   # nothing changed: nothing recomputed
    con = sqlite3.connect(dash.DB)   # an answer arrives: what is still to run changes
    con.execute("INSERT INTO meta VALUES ('touched', 'now')")
    con.commit()
    con.close()
    client.get("/api/queue")
    assert len(plans) == 3


def test_queue_estimates_follow_a_config_yaml(client, dash, plans):
    queue_three(client)
    client.get("/api/queue")
    plans.clear()
    f = dash.ROOT / "configs" / "alpha.yaml"
    f.write_text(f.read_text() + "\n")   # a changed yaml can change what the config can take
    client.get("/api/queue")
    assert len(plans) == 3


# ---------- out-of-date answers ----------

def test_leaderboard_rows_say_how_many_answers_are_out_of_date(client, dash):
    lb = client.get("/api/leaderboard?suite=core&questions=all")[1]
    want = {r["config"]: r["out_of_date"] for r in view_rows(dash, "SELECT config, out_of_date FROM leaderboard"
                                                                " WHERE scope = 'core'")}
    assert {r["config"]: r["out_of_date"] for r in lb["rows"]} == want
    assert want["alpha"] == 1 and want["beta"] == 0   # an older config version


def test_the_combined_board_knows_which_suites_have_out_of_date_answers(client, dash):
    long_prompt(dash)   # short context drops it, so alpha is on the board
    board = client.get("/api/combined?capabilities=")[1]
    want = {}
    for r in view_rows(dash, "SELECT config, scope, out_of_date FROM leaderboard WHERE out_of_date > 0 AND scope IN"
                             " (SELECT suite FROM benchmark_item)"):
        want[r["config"]] = want.get(r["config"], 0) + r["out_of_date"]
    assert want
    got = {c["config"]: c["out_of_date"] for c in board["configs"]}
    assert {c: n for c, n in got.items() if n} == want
    only_core = client.get("/api/combined?capabilities=&suites=core")[1]
    assert {c["config"]: c["out_of_date"] for c in only_core["configs"]}["alpha"] == 1   # `extra`'s answer is left out


def test_a_running_run_flags_its_answers_of_an_older_config_version(dash, monkeypatch):
    run = dict(dash.rows("SELECT * FROM fact_run WHERE config = 'alpha' ORDER BY started_at")[1], state="running")
    monkeypatch.setattr(dash, "runs", lambda limit=30: [run])
    monkeypatch.setattr(dash, "live_studies", lambda: [])
    monkeypatch.setattr(dash, "run_eta", lambda r: None)
    a = dash.live()["active"][0]
    assert any(x["task_id"] == "math.mul" and x["out_of_date"] for x in a["reps"])


# ---------- only a busy database is "no estimate" ----------

def locked_error(tmp_path):
    """The error a read gets while another connection holds the database: SQLITE_BUSY."""
    path = tmp_path / "busy.sqlite"
    a = sqlite3.connect(path, isolation_level=None)
    a.execute("CREATE TABLE t (x)")
    a.execute("BEGIN EXCLUSIVE")
    b = sqlite3.connect(path, timeout=0)
    with pytest.raises(sqlite3.OperationalError) as e:
        b.execute("SELECT * FROM t")
    a.close()
    b.close()
    return e.value


def other_errors(tmp_path):
    """OperationalErrors that are bugs: a missing table, a write on a read-only connection."""
    path = tmp_path / "ro.sqlite"
    sqlite3.connect(path).execute("CREATE TABLE t (x)")
    ro = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    out = []
    for sql in ("SELECT * FROM missing", "INSERT INTO t VALUES (1)"):
        with pytest.raises(sqlite3.OperationalError) as e:
            ro.execute(sql)
        out.append(e.value)
    return out


def raiser(e):
    def plan(*a, **k):
        raise e
    return plan


def test_a_busy_database_shows_the_queue_without_an_estimate(dash, monkeypatch, tmp_path):
    from dashboard import queue_api
    monkeypatch.setattr(estimate, "plan", raiser(locked_error(tmp_path)))
    assert queue_api.PlanCache().plan(None, ("fp",), "core", "alpha") is None
    run = {"collection": None, "suite": "core", "config": "alpha"}
    eta = dash.run_eta(run)
    assert eta["suite_s"] is None and eta["basis"] == {"recent": 0}


def test_other_database_errors_are_not_hidden_as_no_estimate(dash, monkeypatch, tmp_path):
    from dashboard import queue_api
    for e in other_errors(tmp_path):
        monkeypatch.setattr(estimate, "plan", raiser(e))
        with pytest.raises(sqlite3.OperationalError):
            queue_api.PlanCache().plan(None, ("fp",), "core", "alpha")
        with pytest.raises(sqlite3.OperationalError):
            dash.run_eta({"collection": None, "suite": "core", "config": "alpha"})
