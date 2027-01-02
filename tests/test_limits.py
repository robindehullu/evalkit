"""Replies end at the config's context, not at a cap a suite chose (schema 22): what is asked for, how the harness tasks
end, which older answers are asked again, and how their reruns replace them."""
import json
import types

import pytest

import yaml

from evalkit import db, estimate, harness, migrations, runner, structured, suites, sync
from conftest import AGENT, AGENT_COMPACT, PROGRAM, PROGRAM_FITTED, harness_task
from test_fixture import synced
from test_stream import ROOT, server  # noqa: F401  (server is a fixture)

# ---------- what is asked for ----------

def test_only_an_ungraded_suite_limits_its_replies():
    defs = suites.load_all(ROOT)
    params = {n: d.get("params") or {} for n, d in defs.items() if not suites.is_collection(n, defs)}
    assert [n for n, p in params.items() if "max_tokens" in p] == ["speed-memory"]
    assert not [n for n, p in params.items() if "reply_tokens" in (p.get("harness_overrides") or {})]
    assert "max_tokens" not in suites.DEFAULT_PARAMS


def test_a_reply_may_fill_the_context_unless_the_suite_or_task_says_less():
    def asked(params, context, **spec):
        tv = {"system": None, "prompt": "hi", "spec": json.dumps(spec), "files": "{}", "expected": None}
        return runner.build_request(tv, {}, params, context=context).get("max_tokens")
    assert asked({}, 65536) == 65536
    assert asked({"max_tokens": 512}, 65536) == 512
    assert asked({}, 65536, limits={"max_tokens": 100}) == 100
    assert asked({"max_tokens": 512}, 65536, limits={"max_tokens": 100}) == 100
    assert asked({}, None) is None   # nothing is known: the server's own limit


# ---------- the harness tasks ----------

def ending(finish, prompt, tokens):
    """A server script: one reply that ends as said."""
    def script(send, n):
        send({"content": "Once"})
        send({}, finish)
        send(usage={"prompt_tokens": prompt, "completion_tokens": tokens},
             timings={"prompt_n": prompt, "predicted_n": tokens, "predicted_ms": 50})
    return script


def harness_run(stub, task_id, context=None, **params):
    srv = types.SimpleNamespace(base=stub.base, url=stub.url)
    spec = {"name": "s", "engine": "external", "url": stub.base + "/v1", "served_model": "m", "settings": {}}
    request, rec, failure = harness.run(ROOT, srv, spec, harness_task(task_id), {"seed": 1, **params}, 1, context=context)
    return request, runner.harness_row(rec, failure)


def chats(stub):
    return [b for b in stub.bodies if "messages" in b and "max_tokens" in b]


@pytest.mark.parametrize("task_id", [PROGRAM, AGENT, PROGRAM_FITTED, AGENT_COMPACT])
def test_a_harness_reply_may_fill_the_context_of_the_config(server, task_id):  # noqa: F811
    s = server(ending("stop", 9, 5))
    request, row = harness_run(s, task_id, context=100_000)
    assert row["ended_by"] == "model"
    asked = chats(s)[0]["max_tokens"]
    assert asked == 100_000 if task_id in (PROGRAM, AGENT) else 80_000 < asked < 100_000   # the prompt is taken off
    assert request["settings"]["context"] == 100_000


@pytest.mark.parametrize("task_id", [PROGRAM, AGENT, PROGRAM_FITTED, AGENT_COMPACT])
def test_a_harness_request_carries_the_configs_sampling_and_request_extra(server, task_id):  # noqa: F811
    s = server(ending("stop", 9, 5))
    srv = types.SimpleNamespace(base=s.base, url=s.url)
    off = {"chat_template_kwargs": {"enable_thinking": False}}
    spec = {"name": "s", "engine": "external", "url": s.base + "/v1", "served_model": "m", "settings": {},
            "sampling": {"temperature": 0.5, "top_p": 0.9}, "request_extra": off}
    harness.run(ROOT, srv, spec, harness_task(task_id), {"seed": 1}, 1, context=100_000)
    assert chats(s)
    for body in chats(s):
        assert (body["temperature"], body["top_p"], body.get("chat_template_kwargs")) == (0.5, 0.9, off["chat_template_kwargs"])


def test_a_harness_reply_that_fills_its_room_ended_at_the_context(server):  # noqa: F811
    """A harness that counts asks for the room its count leaves, so the reply ends a little before the context: not at a cap."""
    for task_id in (PROGRAM_FITTED, AGENT_COMPACT):
        _, row = harness_run(server(ending("length", 100, 99_000)), task_id, context=100_000)
        assert row["ended_by"] == "context", task_id
        made = []   # its count of the prompt was far too high: the reply has all it was given, not all there is
        made.append(server(lambda send, n: ending("length", 100, chats(made[0])[-1]["max_tokens"])(send, n)))
        _, row = harness_run(made[0], task_id, context=20_000)
        assert row["ended_by"] == "context", task_id


def test_a_cap_a_suite_sets_is_a_cap(server):  # noqa: F811
    _, row = harness_run(server(ending("length", 100, 2000)), PROGRAM, context=100_000,
                         harness_overrides={"reply_tokens": 2000})
    assert row["ended_by"] == "token_cap"


def test_only_the_context_limits_an_agents_reply(server):  # noqa: F811
    s = server(ending("length", 100, 999_500))
    _, row = harness_run(s, AGENT_COMPACT, context=1_000_000)
    assert row["ended_by"] == "context" and chats(s)[0]["max_tokens"] > 900_000


# ---------- the answers from before ----------

TODO = ("SELECT t.config, t.suite, t.task_id, t.rep FROM to_run t JOIN dim_scope_member m"
        " ON m.suite_version_id = t.suite_version_id AND m.scope = t.suite ORDER BY 1, 2, 3, 4")
SCORES = "SELECT scope, config, answers, score, pass, out_of_date FROM leaderboard ORDER BY 1, 2"


def rows(con, sql):
    return [tuple(r) for r in con.execute(sql)]


def moved(tmp_path, *updates):
    """The fixture's history as schema 21 left it, with `updates` made to it, then migrated and synced with suite files
    without caps: (con, what step 22 did, the scores and the slots to run from before)."""
    root, path = synced(tmp_path)
    con = db.connect(path)
    before = rows(con, SCORES), rows(con, TODO)
    con.close()
    con = db.open_raw(path)   # without the TEMP views, which read the column
    migrations._drop_views(con)
    con.execute("ALTER TABLE sample DROP COLUMN outdated_limit")
    con.execute("UPDATE sample SET ended_by = 'model' WHERE status = 'ok'")
    for sql in updates:
        con.execute(sql)
    migrations.stamp(con, 21)
    con.commit()
    done = dict(migrations.migrate(con, log=lambda *a: None))[22]
    migrations.stamp(con, 21)   # as if its stamp were lost: the state says it is done
    con.commit()
    assert dict(migrations.migrate(con, log=lambda *a: None))[22] == {}
    con.close()
    for f in (root / "suites").glob("*.yaml"):
        s = yaml.safe_load(f.read_text())
        if s.get("grade", True) and "params" in s:
            del s["params"]["max_tokens"]
            f.write_text(yaml.safe_dump(s))
    con = db.connect(path)
    sync.run(con, root, log=lambda *a: None)
    return con, done, before


def outdated(con):
    return [r[0] for r in con.execute("SELECT id FROM sample WHERE outdated_limit ORDER BY id")]


def test_answers_that_no_limit_touched_stay_valid(tmp_path):
    con, _, before = moved(tmp_path)
    assert (rows(con, SCORES), rows(con, TODO)) == before and before[0]
    assert outdated(con) == []
    assert con.execute("SELECT json_extract(params, '$.max_tokens') FROM sample WHERE id = 20").fetchone()[0] == 100
    # an answer to an older version of its question keeps its key; so does an ungraded suite's
    key = {i: con.execute("SELECT params_hash FROM sample WHERE id = ?", (i,)).fetchone()[0] for i in (14, 15, 17)}
    old = {n: suites.params_key({**suites.DEFAULT_PARAMS, "max_tokens": m, **x})
           for n, m, x in (("core", 100, {}), ("speed", 50, {"grade": False}))}
    assert key == {14: old["core"], 15: suites.params_key(suites.DEFAULT_PARAMS), 17: old["speed"]}
    # the runs from before still show their answers
    assert con.execute("SELECT COUNT(*) FROM run_answer a JOIN sample s ON s.id = a.sample_id"
                       " WHERE a.kept AND s.id = 20 AND a.for_run = s.run_id").fetchone()[0] == 1


def test_every_rep_of_a_task_with_a_limited_answer_is_asked_again(tmp_path):
    record = """json_object('harness_record', json_object('compactions', 1))"""
    con, _, before = moved(
        tmp_path, "UPDATE sample SET ended_by = 'token_cap' WHERE id IN (20, 32, 40, 14)",   # 32: speed, 40: imported
        "UPDATE sample SET ended_by = 'time_limit', duration_s = 1800 WHERE id = 27",
        "UPDATE sample SET ended_by = 'time_limit', duration_s = 3600.4 WHERE id = 26",      # today's limit
        # beta has a context of 32768: one history was shortened for less, the other for the 65536 of then
        f"UPDATE sample SET extra = {record}, request = json_object('settings', json_object('CTX', 16384)) WHERE id = 22",
        f"UPDATE sample SET extra = {record} WHERE id = 24")
    assert outdated(con) == [20, 21, 22, 23, 27, 28]
    new = set(rows(con, TODO)) - set(before[1])
    assert {(c, t, r) for c, _, t, r in new} == {("beta", t, r) for t in ("math.add", "math.mul", "vision.count")
                                                 for r in (1, 2)}
    # they count until they are replaced
    assert [r[:3] for r in rows(con, SCORES)] == [r[:3] for r in before[0]]
    assert con.execute("SELECT out_of_date FROM leaderboard WHERE scope = 'core' AND config = 'beta'").fetchone()[0] == 6


def test_a_rerun_replaces_a_limited_answer_of_the_same_config_version(tmp_path):
    con, _, _ = moved(tmp_path, "UPDATE sample SET ended_by = 'token_cap' WHERE id = 20")
    for sid in (20, 21):
        old = con.execute("SELECT * FROM sample WHERE id = ?", (sid,)).fetchone()
        row = {k: old[k] for k in ("run_id", "task_version_id", "config_version_id", "params_hash", "params", "rep",
                                   "request", "started_at")}
        with pytest.raises(db.sqlite3.IntegrityError):
            structured.insert_replacing(con, {**row, "status": "ok", "run_id": None})
        assert con.execute("SELECT superseded_by FROM sample WHERE id = ?", (sid,)).fetchone()[0] is None
        failed = structured.insert_replacing(con, {**row, "status": "error", "error_kind": "timeout"})
        assert con.execute("SELECT superseded_by FROM sample WHERE id = ?", (sid,)).fetchone()[0] is None
        new = structured.insert_replacing(con, {**row, "status": "ok", "ended_by": "context"})
        assert new > failed
        assert con.execute("SELECT superseded_by FROM sample WHERE id = ?", (sid,)).fetchone()[0] == new
        # done at once, also while the other rep still waits for its rerun
        assert con.execute("SELECT done FROM answer_state WHERE sample_id = ?", (new,)).fetchone()[0] == 1
        with pytest.raises(db.sqlite3.IntegrityError):   # an answer that is not out of date is not replaced
            structured.insert_replacing(con, {**row, "status": "ok"})
    assert not [r for r in rows(con, TODO) if r[0] == "beta" and r[2] == "math.add"]
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []


# ---------- the estimate ----------

def test_a_guessed_answer_fits_the_context_and_the_time_limit():
    def h(config, task, tokens, tps, duration):
        return dict(config=config, task_id=task, params_hash="p", gen_tokens=tokens, gen_tps=tps, prompt_tokens=0,
                    prompt_tps=None, duration_s=duration)
    T = estimate.Times([h("a", "long", 50_000, 100, 500), h("b", "other", 1000, 10, 100)])
    assert T.answer("b", "long", "p", 8000) == (800, "tokens")
    assert T.answer("b", "long", "p") == (3600, "tokens")   # 5,000 s of writing, cut at the limit


def test_every_rep_of_a_task_an_agent_limit_cut_is_asked_again(tmp_path):
    _, path = synced(tmp_path)
    con = db.connect(path)
    con.execute("UPDATE sample SET ended_by = 'agent_limit' WHERE id IN (20, 14)")   # 14: an older version of its question
    migrations.stamp(con, 24)
    con.commit()
    assert dict(migrations.migrate(con, log=lambda *a: None))[25] == {"answers to ask again": 2}
    assert outdated(con) == [20, 21]
    con.execute("UPDATE sample SET outdated_limit = 0 WHERE id = 21")   # as an answer made since would be
    migrations.stamp(con, 24)
    con.commit()
    assert dict(migrations.migrate(con, log=lambda *a: None))[25] == {}
    assert outdated(con) == [20]
