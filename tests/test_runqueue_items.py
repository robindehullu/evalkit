"""The run queue's items and the changes a person (or the dashboard) can make to them: add, list, remove, move,
postpone, requeue, cancel, pause. A throwaway evalkit root and database (the `queue_root` fixture); no worker runs."""
import os
import subprocess
import sys
import time

import pytest

from conftest import hold_lease, queue_db, set_item
from evalkit import cli


@pytest.fixture
def rq(queue_root):
    return queue_root


def states(rq):
    return {x["id"]: x["state"] for x in rq.read()["items"]}


def waiting(rq):
    return [x["id"] for x in rq.read()["items"] if x["state"] == "waiting"]


def set_state(rq, iid, **cols):
    """Put an item into a state only the worker produces (running, done, ...): columns of queue_item."""
    set_item(rq, iid, **cols)


def order(rq, ids):
    """Put the items into this order (positions), as a person moving them by hand would."""
    for pos, i in enumerate(ids):
        set_item(rq, i, position=pos)


# ---------- add ----------

def test_an_empty_queue_has_no_items_and_is_not_paused(rq):
    q = rq.read()
    assert q["items"] == [] and q["paused"] is False and q["next_id"] == 1


def test_an_added_item_waits_with_its_suite_config_and_a_new_id(rq):
    a, b = rq.add("s1", "a"), rq.add("s2", "x", reps=3, notes="  compare  ")
    assert (a["id"], b["id"]) == (1, 2)
    assert (a["state"], a["suite"], a["config"], a["reps"], a["notes"]) == ("waiting", "s1", "a", None, None)
    assert (b["reps"], b["notes"]) == (3, "compare")
    assert [x["id"] for x in rq.read()["items"]] == [1, 2]


def test_ids_are_not_reused_after_an_item_is_cancelled(rq):
    first = rq.add("s1", "a")
    rq.cancel(first["id"])
    assert rq.add("s1", "a")["id"] == first["id"] + 1


def test_notes_are_cut_at_200_characters(rq):
    assert len(rq.add("s1", "a", notes="x" * 500)["notes"]) == 200


def test_the_estimate_given_with_an_item_is_stored(rq):
    assert rq.add("s1", "a", estimate={"eta_s": 90})["estimate"] == {"eta_s": 90}


def test_an_unknown_suite_is_refused(rq):
    with pytest.raises(ValueError, match="unknown suite 'nope'"):
        rq.add("nope", "a")
    assert rq.read()["items"] == []


def test_an_unknown_config_is_refused(rq):
    with pytest.raises(ValueError, match="unknown config 'nope'"):
        rq.add("s1", "nope")


def test_an_archived_config_is_refused_with_the_reason(rq):
    with pytest.raises(ValueError, match="archived"):
        rq.add("s1", "old")


@pytest.mark.parametrize("reps", [0, 21, -1])
def test_reps_outside_1_to_20_are_refused(rq, reps):
    with pytest.raises(ValueError, match="reps must be 1-20"):
        rq.add("s1", "a", reps=reps)


def test_reps_at_the_limits_are_accepted(rq):
    assert rq.add("s1", "a", reps=1)["reps"] == 1 and rq.add("s1", "a", reps=20)["reps"] == 20


def test_an_item_added_to_the_front_goes_before_the_waiting_ones(rq):
    a, b = rq.add("s1", "a"), rq.add("s1", "o")
    f = rq.add("s2", "x", front=True)
    assert waiting(rq) == [f["id"], a["id"], b["id"]] and f["front"] is True


def test_the_front_goes_after_items_that_are_running_or_finished(rq):
    done, running, w = rq.add("s1", "a"), rq.add("s1", "a"), rq.add("s1", "o")
    set_state(rq, done["id"], state="done")
    set_state(rq, running["id"], state="running")
    f = rq.add("s1", "x", front=True)
    assert [x["id"] for x in rq.read()["items"]] == [done["id"], running["id"], f["id"], w["id"]]


def test_an_item_goes_to_the_end(rq):
    a1, o1, b1 = rq.add("s1", "a"), rq.add("s1", "o"), rq.add("s1", "b")
    assert waiting(rq) == [a1["id"], o1["id"], b1["id"]]


def test_the_same_openai_endpoint_and_model_is_one_server_other_models_are_not(rq):
    cfg = {"engine": "external", "url": "http://127.0.0.1:1/v1/", "served_model": "m"}
    other = {"engine": "external", "url": "http://127.0.0.1:1/v1", "served_model": "n"}
    key = rq.server_key
    cfgs = {"p": cfg, "q": {**cfg, "url": "http://127.0.0.1:1/v1"}, "r": other}
    assert key("p", cfgs) == key("q", cfgs) != key("r", cfgs)


# ---------- explore items ----------

def test_a_study_is_queued_as_an_exploration_item(rq):
    it = rq.add_explore("grid", notes="try it")
    assert (it["kind"], it["study"], it["suite"], it["config"], it["state"], it["notes"]) == (
        "explore", "grid", "explore", "grid", "waiting", "try it")   # the shape the dashboard reads
    # one candidate (the base) x two rounds, ~4 minutes a server start; the reference alone is not scored
    assert it["estimate"]["eta_s"] == 2 * 240


def test_a_study_is_stored_as_kind_study_without_a_suite_or_config(rq):
    it = rq.add_explore("grid")
    s = rq.add("s1", "a")
    con = queue_db(rq)
    rows = {r["id"]: tuple(r) for r in con.execute("SELECT id, kind, suite, config, study FROM queue_item")}
    con.close()
    assert rows[it["id"]] == (it["id"], "study", None, None, "grid")
    assert rows[s["id"]] == (s["id"], "suite_run", "s1", "a", None)


def test_an_unknown_study_is_refused(rq):
    with pytest.raises(ValueError, match="unknown study"):
        rq.add_explore("nope")


def test_a_study_can_be_queued_to_the_front(rq):
    a = rq.add("s1", "a")
    st = rq.add_explore("grid", front=True)
    assert waiting(rq) == [st["id"], a["id"]]


# ---------- read, remove, find ----------

def test_read_returns_a_copy_that_changes_nothing(rq):
    rq.add("s1", "a")
    q = rq.read()
    q["items"].clear()
    assert len(rq.read()["items"]) == 1


def test_a_waiting_item_can_be_cancelled(rq):
    a, b = rq.add("s1", "a"), rq.add("s1", "o")
    rq.cancel(a["id"])
    assert states(rq) == {a["id"]: "cancelled", b["id"]: "waiting"}


@pytest.mark.parametrize("call", ["postpone", "requeue", "cancel", "retry"])
def test_an_unknown_item_is_an_error(rq, call):
    with pytest.raises(ValueError, match="no queue item 99"):
        getattr(rq, call)(99)


def test_ids_may_be_given_as_text(rq):
    a = rq.add("s1", "a")
    rq.postpone(str(a["id"]))
    assert states(rq)[a["id"]] == "postponed"


# ---------- move ----------

def test_a_waiting_item_moves_to_the_place_it_is_given_and_the_others_close_up(rq):
    a, b, c, d = (rq.add("s1", "a")["id"] for _ in range(4))
    rq.move(a, 3)
    assert waiting(rq) == [b, c, a, d]
    rq.move(d, 1)
    assert waiting(rq) == [d, b, c, a]
    rq.move(b, 2)
    assert waiting(rq) == [d, b, c, a]


def test_a_place_past_the_end_is_the_last_one_and_a_place_below_1_is_refused(rq):
    a, b = rq.add("s1", "a")["id"], rq.add("s1", "a")["id"]
    rq.move(a, 99)
    assert waiting(rq) == [b, a]
    for place in (0, -1):
        with pytest.raises(ValueError, match="1 or higher"):
            rq.move(a, place)
    assert waiting(rq) == [b, a]


def test_a_move_counts_only_waiting_items_and_leaves_the_others_where_they_are(rq):
    run, a, later, b, c = (rq.add("s1", "a")["id"] for _ in range(5))
    set_state(rq, run, state="running")
    rq.postpone(later)
    rq.move(c, 1)
    assert [x["id"] for x in rq.read()["items"]] == [run, c, later, a, b]
    rq.move(c, 2)
    assert [x["id"] for x in rq.read()["items"]] == [run, a, later, c, b]


def test_only_waiting_items_can_be_moved(rq):
    a = rq.add("s1", "a")
    rq.postpone(a["id"])
    with pytest.raises(ValueError, match="only waiting items can be moved"):
        rq.move(a["id"], 1)


# ---------- postpone, requeue, cancel ----------

def test_a_waiting_item_can_be_postponed_and_is_skipped_until_requeued(rq):
    a, b = rq.add("s1", "a"), rq.add("s1", "a")
    rq.postpone(a["id"])
    assert states(rq) == {a["id"]: "postponed", b["id"]: "waiting"}
    assert "postponed_at" in rq.read()["items"][0]


def test_requeueing_puts_a_postponed_item_back_at_its_old_place(rq):
    a, b = rq.add("s1", "a"), rq.add("s1", "a")
    rq.postpone(a["id"])
    x = rq.requeue(a["id"])
    assert x["state"] == "waiting" and "requeued" in x
    assert waiting(rq) == [a["id"], b["id"]]


def test_requeue_can_replace_the_estimate(rq):
    a = rq.add("s1", "a", estimate={"eta_s": 10})
    rq.postpone(a["id"])
    assert rq.requeue(a["id"], estimate={"eta_s": 5})["estimate"] == {"eta_s": 5}


def test_requeueing_an_interrupted_item_clears_how_it_ended(rq):
    a = rq.add("s1", "a")
    set_state(rq, a["id"], state="interrupted", finished_at=time.time(), rc=1)
    x = rq.requeue(a["id"])
    assert x["state"] == "waiting" and "finished" not in x and "rc" not in x


@pytest.mark.parametrize("state", ["waiting", "running", "done", "failed", "cancelled"])
def test_only_postponed_or_interrupted_items_can_be_requeued(rq, state):
    a = rq.add("s1", "a")
    set_state(rq, a["id"], state=state)
    with pytest.raises(ValueError, match="not postponed"):
        rq.requeue(a["id"])


@pytest.mark.parametrize("state", ["done", "failed", "cancelled", "interrupted", "postponed"])
def test_only_waiting_or_running_items_can_be_postponed(rq, state):
    a = rq.add("s1", "a")
    set_state(rq, a["id"], state=state)
    with pytest.raises(ValueError, match=f"item is {state}"):
        rq.postpone(a["id"])


@pytest.mark.parametrize("state", ["waiting", "postponed"])
def test_a_waiting_or_postponed_item_can_be_cancelled(rq, state):
    a = rq.add("s1", "a")
    set_state(rq, a["id"], state=state)
    rq.cancel(a["id"])
    x = rq.read()["items"][0]
    assert x["state"] == "cancelled" and "finished" in x


@pytest.mark.parametrize("state", ["done", "failed", "cancelled", "interrupted"])
def test_a_finished_item_is_taken_off_the_list_when_cancelled(rq, state):
    a = rq.add("s1", "a")
    set_state(rq, a["id"], state=state)
    rq.cancel(a["id"])
    assert rq.read()["items"] == []


@pytest.mark.parametrize("call, flag", [("postpone", "postpone"), ("cancel", "cancel")])
def test_postponing_or_cancelling_a_running_item_interrupts_its_process_and_flags_it(rq, call, flag):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        a = rq.add("s1", "a")
        set_state(rq, a["id"], state="running", pid=child.pid)
        getattr(rq, call)(a["id"])
        assert child.wait(timeout=15) != 0           # Ctrl-C: the child stops
        x = rq.read()["items"][0]
        assert x[flag] is True and x["state"] == "running"   # the worker moves it on once the process is gone
    finally:
        child.kill()


def test_postponing_a_running_item_whose_process_is_gone_only_flags_it(rq):
    a = rq.add("s1", "a")
    set_state(rq, a["id"], state="running", pid=2**22 + 1)
    rq.postpone(a["id"])
    assert rq.read()["items"][0]["postpone"] is True


# ---------- retry ----------

@pytest.mark.parametrize("state, stays", [("failed", False), ("interrupted", False), ("done", True), ("cancelled", True)])
def test_a_retry_takes_a_problem_off_the_list_and_keeps_other_items(rq, state, stays):
    a = rq.add("s1", "a", reps=2, notes="n")
    set_state(rq, a["id"], state=state)
    again = rq.retry(a["id"])
    assert again["id"] != a["id"] and again["state"] == "waiting"
    assert states(rq) == ({a["id"]: state} if stays else {}) | {again["id"]: "waiting"}


def test_retry_refuses_what_is_no_longer_there(rq, tmp_path):
    a = rq.add("s1", "a")
    (tmp_path / "configs" / "a.yaml").unlink()
    set_state(rq, a["id"], state="failed")
    with pytest.raises(ValueError, match="unknown config 'a'"):
        rq.retry(a["id"])
    assert states(rq) == {a["id"]: "failed"}   # a retry that adds nothing takes nothing off


def test_cancelling_a_finished_item_takes_it_off_the_list(rq):
    ids = {s: rq.add("s1", "a")["id"] for s in ("waiting", "running", "postponed", "done", "failed", "cancelled", "interrupted")}
    for s, i in ids.items():
        if s != "waiting":
            set_state(rq, i, state=s)
    for s in ("done", "failed", "cancelled", "interrupted"):
        rq.cancel(ids[s])
    assert set(states(rq).values()) == {"waiting", "running", "postponed"}


# ---------- the queue's pause ----------

def test_holding_the_queue_is_a_flag_on_the_queue_not_on_its_items(rq):
    a = rq.add("s1", "a")
    rq.pause()
    assert rq.read()["paused"] is True and states(rq) == {a["id"]: "waiting"} and rq.is_paused()
    rq.resume()
    assert rq.read()["paused"] is False and not rq.is_paused()


# ---------- process checks ----------

def test_a_live_process_is_alive_and_nothing_else_is(rq):
    assert rq.alive(os.getpid()) and not rq.alive(None) and not rq.alive(2**22 + 1)


def test_a_worker_is_alive_while_its_lease_is_held(rq):
    assert not rq.worker_alive(rq.read()) and rq.read()["worker"] == {}
    hold_lease(rq, "worker", "worker")
    q = rq.read()
    assert rq.worker_alive(q) and q["worker"]["pid"] == os.getppid() and q["worker"]["status"] == "idle"
    hold_lease(rq, "worker", "worker", expires_in=-1)   # not renewed in time
    assert not rq.worker_alive(rq.read())
    assert not rq.worker_alive({})


def test_the_worker_status_says_who_holds_the_gpu(rq):
    hold_lease(rq, "worker", "worker")
    hold_lease(rq, "gpu", "run", run_id=None)
    assert rq.read()["worker"]["status"].startswith("waiting for a run started outside the queue: evalkit run")
    a = rq.add("s1", "a")
    hold_lease(rq, "gpu", "run", queue_item_id=a["id"])
    assert rq.read()["worker"]["status"] == "running"


# ---------- command line ----------

def queue(*args):
    cli.main(["queue", *map(str, args)])


def test_the_command_line_adds_lists_pauses_and_resumes(rq, capsys):
    queue("add", "-s", "s1", "-c", "a", "--reps", "2", "--notes", "hello")
    queue("add", "-e", "grid")
    queue("postpone", 1)
    capsys.readouterr()
    queue("list")
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("worker: not running, though there is work for one")   # nothing here starts one
    assert out[1].split() == ["#1", "postponed", "s1", "a"] and out[2].split() == ["#2", "waiting", "study", "grid"]
    queue("pause")
    assert rq.read()["paused"] is True
    queue("list")
    assert "paused" in capsys.readouterr().out.splitlines()[0]
    queue("resume")
    queue("requeue", 1)
    assert rq.read()["paused"] is False and states(rq)[1] == "waiting"


def test_the_command_line_needs_a_suite_and_a_config_to_add(rq):
    with pytest.raises(SystemExit):
        queue("add", "-s", "s1")


def test_the_command_line_cancels_retries_and_moves(rq, capsys):
    queue("add", "-s", "s1", "-c", "a")
    queue("add", "-s", "s1", "-c", "o")
    queue("cancel", 1)
    queue("retry", 1)
    queue("move", 3, 1)
    assert waiting(rq) == [3, 2]
    queue("move", 3, 2)
    assert waiting(rq) == [2, 3]
    for step in ("+1", "-1"):   # a step up or down is not a place
        with pytest.raises(SystemExit):
            queue("move", 3, step)
    queue("cancel", 2)
    assert [(x["id"], x["state"]) for x in rq.read()["items"]] == [(1, "cancelled"), (2, "cancelled"), (3, "waiting")]


def test_the_command_line_lists_the_queue_as_json_for_programs(rq, capsys):
    """desk and gamekit's gaming hold read whether the queue is paused, the running items and the GPU lease from `queue list --json`."""
    import json
    queue("add", "-s", "s1", "-c", "a")
    queue("add", "-s", "s1", "-c", "o")
    capsys.readouterr()
    queue("list", "--json")
    q = json.loads(capsys.readouterr().out)
    assert q["paused"] is False and q["gpu"] is None and q["worker"] == {}
    assert [(x["id"], x["state"]) for x in q["items"]] == [(1, "waiting"), (2, "waiting")]
    set_state(rq, 1, state="running", pid=os.getpid())
    hold_lease(rq, "gpu", "queue_item", queue_item_id=1)
    queue("pause")
    before = (rq.db_file().stat().st_mtime_ns, rq.read())
    capsys.readouterr()
    queue("list", "--json")
    q = json.loads(capsys.readouterr().out)
    assert q["paused"] is True
    assert [x["id"] for x in q["items"] if x["state"] == "running"] == [1]
    assert q["gpu"]["purpose"] == "queue_item" and q["gpu"]["queue_item_id"] == 1
    assert (rq.db_file().stat().st_mtime_ns, rq.read()) == before   # it reads only
    assert {k: v for k, v in q.items() if k != "gpu"} == json.loads(json.dumps(rq.read()))


def test_the_command_line_lists_who_holds_the_gpu(rq, capsys):
    hold_lease(rq, "gpu", "study", explore_run_id=None)
    queue("list")
    assert "GPU: evalkit explore (pid" in capsys.readouterr().out


def test_cancelled_items_keep_their_rows(rq):
    a, b = rq.add("s1", "a"), rq.add("s1", "a")
    set_state(rq, b["id"], state="done")
    rq.cancel(a["id"])
    rq.cancel(b["id"])
    assert [(x["id"], x["state"]) for x in rq.read()["items"]] == [(a["id"], "cancelled")]
    con = queue_db(rq)
    assert con.execute("SELECT COUNT(*) FROM queue_item WHERE removed_at IS NOT NULL").fetchone()[0] == 1
    assert con.execute("SELECT state FROM queue_item WHERE id = ?", (a["id"],)).fetchone()[0] == "cancelled"
    con.close()


# ---------- pause, stop, resume ----------

def test_stop_pauses_the_queue_and_asks_the_running_item_back_in_line(rq):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        a, b = rq.add("s1", "a"), rq.add("s1", "o")
        set_state(rq, a["id"], state="running", pid=child.pid)
        assert rq.stop() == a["id"]
        assert child.wait(timeout=15) != 0            # Ctrl-C now
        q = rq.read()
        assert q["paused"] is True and q["items"][0]["requeue"] is True and states(rq)[b["id"]] == "waiting"
        rq.resume()
        assert rq.read()["paused"] is False
    finally:
        child.kill()


def test_stop_with_nothing_running_only_pauses(rq):
    rq.add("s1", "a")
    assert rq.stop() is None and rq.read()["paused"] is True and rq.is_paused()


@pytest.mark.parametrize("asked, then, left", [("postpone", "requeue", "postpone"), ("cancel", "requeue", "cancel"),
                                               ("cancel", "postpone", "cancel"), ("requeue", "postpone", "postpone"),
                                               ("requeue", "cancel", "cancel")])
def test_what_a_person_asked_of_an_item_outlasts_a_stop_of_the_queue(rq, asked, then, left):
    """Stopping the queue asks the running item back in line; it does not undo a postpone or a cancel."""
    a = rq.add("s1", "a")["id"]
    set_state(rq, a, state="running", pid=None, stop_asked=asked)
    {"requeue": rq.stop, "postpone": lambda: rq.postpone(a), "cancel": lambda: rq.cancel(a)}[then]()
    x = rq.read()["items"][0]
    assert [k for k in ("postpone", "requeue", "cancel") if k in x] == [left]


def test_an_item_that_ended_meanwhile_is_not_asked_to_stop(rq):
    a = rq.add("s1", "a")["id"]
    set_state(rq, a, state="done")
    rq._interrupt(a, "requeue")        # it was running when stop() looked
    assert "requeue" not in rq.read()["items"][0]


@pytest.mark.parametrize("args", [("pause", 1), ("resume", 1), ("postpone",), ("requeue",), ("hold",), ("release",)])
def test_the_command_line_keeps_the_queue_and_an_item_apart(rq, args):
    """pause and resume take no id and postpone and requeue need one, so a forgotten or an old id starts nothing."""
    rq.add("s1", "a")
    with pytest.raises(SystemExit):
        queue(*args)
    assert rq.read()["paused"] is False and states(rq) == {1: "waiting"}
