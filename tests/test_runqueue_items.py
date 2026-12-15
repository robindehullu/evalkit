"""The run queue's items and the changes a person (or the dashboard) can make to them: add, list, remove, move, pause,
resume, cancel, hold, regroup. A throwaway queue and evalkit root (the `queue_root` fixture); no worker runs."""
import subprocess
import sys
import time

import pytest


@pytest.fixture
def rq(queue_root):
    return queue_root


def states(rq):
    return {x["id"]: x["state"] for x in rq.read()["items"]}


def waiting(rq):
    return [x["id"] for x in rq.read()["items"] if x["state"] == "waiting"]


def set_state(rq, iid, **fields):
    """Put an item into a state only the worker produces (running, done, ...)."""
    with rq.locked() as q:
        next(x for x in q["items"] if x["id"] == iid).update(fields)


# ---------- add ----------

def test_an_empty_queue_has_no_items_and_is_not_on_hold(rq):
    q = rq.read()
    assert q["items"] == [] and q["paused"] is False and q["next_id"] == 1


def test_an_added_item_waits_with_its_suite_config_and_a_new_id(rq):
    a, b = rq.add("s1", "a"), rq.add("s2", "x", reps=3, notes="  compare  ")
    assert (a["id"], b["id"]) == (1, 2)
    assert (a["state"], a["suite"], a["config"], a["reps"], a["notes"]) == ("waiting", "s1", "a", None, None)
    assert (b["reps"], b["notes"]) == (3, "compare")
    assert [x["id"] for x in rq.read()["items"]] == [1, 2]


def test_ids_are_not_reused_after_an_item_is_removed(rq):
    first = rq.add("s1", "a")
    rq.remove(first["id"])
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


def test_an_item_for_the_same_model_server_joins_its_group(rq):
    a1, o1, b1 = rq.add("s1", "a"), rq.add("s1", "o"), rq.add("s1", "b")   # a and b start the same server
    assert waiting(rq) == [a1["id"], b1["id"], o1["id"]]


def test_an_item_for_a_new_server_goes_to_the_end(rq):
    a1, o1, x1 = rq.add("s1", "a"), rq.add("s1", "o"), rq.add("s1", "x")
    assert waiting(rq) == [a1["id"], o1["id"], x1["id"]]


def test_an_item_for_the_running_items_server_goes_next(rq):
    running, other = rq.add("s1", "a"), rq.add("s1", "o")
    set_state(rq, running["id"], state="running")
    b1 = rq.add("s1", "b")
    assert waiting(rq) == [b1["id"], other["id"]]


def test_the_running_servers_next_slot_comes_after_front_items(rq):
    running = rq.add("s1", "a")
    set_state(rq, running["id"], state="running")
    other = rq.add("s1", "o")
    f = rq.add("s1", "x", front=True)
    b1 = rq.add("s1", "b")
    assert waiting(rq) == [f["id"], b1["id"], other["id"]]


def test_the_same_openai_endpoint_and_model_is_one_server_other_models_are_not(rq):
    cfg = {"endpoint": {"type": "openai", "url": "http://127.0.0.1:1/v1/", "model": "m"}}
    other = {"endpoint": {"type": "openai", "url": "http://127.0.0.1:1/v1", "model": "n"}}
    key = rq.server_key
    cfgs = {"p": cfg, "q": {"endpoint": {**cfg["endpoint"], "url": "http://127.0.0.1:1/v1"}}, "r": other}
    assert key("p", cfgs) == key("q", cfgs) != key("r", cfgs)


# ---------- explore items ----------

def test_a_study_is_queued_as_an_exploration_item(rq):
    it = rq.add_explore("grid", notes="try it")
    assert (it["kind"], it["study"], it["suite"], it["config"], it["state"], it["notes"]) == (
        "explore", "grid", "explore", "grid", "waiting", "try it")
    assert it["estimate"]["eta_s"] == 4 * 240      # two candidates x two rounds, ~4 minutes a server start


def test_an_unknown_study_is_refused(rq):
    with pytest.raises(ValueError, match="unknown exploration study"):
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


def test_a_waiting_item_can_be_removed(rq):
    a, b = rq.add("s1", "a"), rq.add("s1", "o")
    rq.remove(a["id"])
    assert states(rq) == {b["id"]: "waiting"}


def test_a_running_item_cannot_be_removed(rq):
    a = rq.add("s1", "a")
    set_state(rq, a["id"], state="running")
    with pytest.raises(ValueError, match="cancel it instead"):
        rq.remove(a["id"])


@pytest.mark.parametrize("call", ["remove", "pause", "resume", "cancel", "retry"])
def test_an_unknown_item_is_an_error(rq, call):
    with pytest.raises(ValueError, match="no queue item 99"):
        getattr(rq, call)(99)


def test_ids_may_be_given_as_text(rq):
    a = rq.add("s1", "a")
    rq.pause(str(a["id"]))
    assert states(rq)[a["id"]] == "paused"


# ---------- move ----------

def test_a_waiting_item_moves_down_and_up_among_the_waiting_ones(rq):
    a, b, c = (rq.add("s1", "a") for _ in range(3))
    rq.move(a["id"], +1)
    assert waiting(rq) == [b["id"], a["id"], c["id"]]
    rq.move(c["id"], -1)
    assert waiting(rq) == [b["id"], c["id"], a["id"]]


def test_moving_past_either_end_changes_nothing(rq):
    a, b = rq.add("s1", "a"), rq.add("s1", "a")
    rq.move(a["id"], -1)
    rq.move(b["id"], +1)
    assert waiting(rq) == [a["id"], b["id"]]


def test_a_move_skips_over_items_that_are_not_waiting(rq):
    a, held, b = rq.add("s1", "a"), rq.add("s1", "a"), rq.add("s1", "a")
    rq.pause(held["id"])
    rq.move(a["id"], +1)
    assert [x["id"] for x in rq.read()["items"]] == [b["id"], held["id"], a["id"]]


def test_only_waiting_items_can_be_moved(rq):
    a = rq.add("s1", "a")
    rq.pause(a["id"])
    with pytest.raises(ValueError, match="only waiting items can be moved"):
        rq.move(a["id"], +1)


# ---------- pause, resume, cancel ----------

def test_a_waiting_item_can_be_paused_and_is_skipped_until_resumed(rq):
    a, b = rq.add("s1", "a"), rq.add("s1", "a")
    rq.pause(a["id"])
    assert states(rq) == {a["id"]: "paused", b["id"]: "waiting"}
    assert "paused_at" in rq.read()["items"][0]


def test_resuming_puts_a_paused_item_back_at_its_old_place(rq):
    a, b = rq.add("s1", "a"), rq.add("s1", "a")
    rq.pause(a["id"])
    x = rq.resume(a["id"])
    assert x["state"] == "waiting" and "resumed" in x
    assert waiting(rq) == [a["id"], b["id"]]


def test_resume_can_replace_the_estimate(rq):
    a = rq.add("s1", "a", estimate={"eta_s": 10})
    rq.pause(a["id"])
    assert rq.resume(a["id"], estimate={"eta_s": 5})["estimate"] == {"eta_s": 5}


def test_resuming_an_interrupted_item_clears_how_it_ended(rq):
    a = rq.add("s1", "a")
    set_state(rq, a["id"], state="interrupted", finished=time.time(), rc=1)
    x = rq.resume(a["id"])
    assert x["state"] == "waiting" and "finished" not in x and "rc" not in x


@pytest.mark.parametrize("state", ["waiting", "running", "done", "failed", "cancelled"])
def test_only_paused_or_interrupted_items_can_be_resumed(rq, state):
    a = rq.add("s1", "a")
    set_state(rq, a["id"], state=state)
    with pytest.raises(ValueError, match="not paused"):
        rq.resume(a["id"])


@pytest.mark.parametrize("state", ["done", "failed", "cancelled", "interrupted", "paused"])
def test_only_waiting_or_running_items_can_be_paused(rq, state):
    a = rq.add("s1", "a")
    set_state(rq, a["id"], state=state)
    with pytest.raises(ValueError, match=f"item is {state}"):
        rq.pause(a["id"])


@pytest.mark.parametrize("state", ["waiting", "paused"])
def test_a_waiting_or_paused_item_can_be_cancelled(rq, state):
    a = rq.add("s1", "a")
    set_state(rq, a["id"], state=state)
    rq.cancel(a["id"])
    x = rq.read()["items"][0]
    assert x["state"] == "cancelled" and "finished" in x


@pytest.mark.parametrize("state", ["done", "failed", "cancelled", "interrupted"])
def test_a_finished_item_cannot_be_cancelled(rq, state):
    a = rq.add("s1", "a")
    set_state(rq, a["id"], state=state)
    with pytest.raises(ValueError, match=f"item is {state}"):
        rq.cancel(a["id"])


@pytest.mark.parametrize("call, flag", [("pause", "pause"), ("cancel", "cancel")])
def test_pausing_or_cancelling_a_running_item_interrupts_its_process_and_flags_it(rq, call, flag):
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


def test_pausing_a_running_item_whose_process_is_gone_only_flags_it(rq):
    a = rq.add("s1", "a")
    set_state(rq, a["id"], state="running", pid=2**22 + 1)
    rq.pause(a["id"])
    assert rq.read()["items"][0]["pause"] is True


# ---------- retry ----------

def test_a_retried_item_is_a_new_waiting_item_and_the_old_one_stays(rq):
    a = rq.add("s1", "a", reps=2, notes="n")
    set_state(rq, a["id"], state="failed")
    again = rq.retry(a["id"])
    assert again["id"] != a["id"] and again["state"] == "waiting"
    assert states(rq) == {a["id"]: "failed", again["id"]: "waiting"}


def test_retry_refuses_what_is_no_longer_there(rq, tmp_path):
    a = rq.add("s1", "a")
    (tmp_path / "configs" / "a.yaml").unlink()
    with pytest.raises(ValueError, match="unknown config 'a'"):
        rq.retry(a["id"])


# ---------- clear ----------

def test_clearing_removes_finished_items_and_keeps_the_rest(rq):
    ids = {s: rq.add("s1", "a")["id"] for s in ("waiting", "running", "paused", "done", "failed", "cancelled", "interrupted")}
    for s, i in ids.items():
        if s != "waiting":
            set_state(rq, i, state=s)
    rq.clear_finished()
    assert set(states(rq).values()) == {"waiting", "running", "paused"}


# ---------- hold ----------

def test_holding_the_queue_is_a_flag_on_the_queue_not_on_its_items(rq):
    a = rq.add("s1", "a")
    rq.set_paused(True)
    assert rq.read()["paused"] is True and states(rq) == {a["id"]: "waiting"}
    rq.set_paused(False)
    assert rq.read()["paused"] is False


# ---------- regroup ----------

def test_regroup_puts_same_server_items_together_in_order_of_each_groups_first_item(rq):
    a1, o1, b1, x1 = (rq.add("s1", c, front=True)["id"] for c in "aobx")   # front: the queue is not grouped on add
    with rq.locked() as q:
        by_id = {x["id"]: x for x in q["items"]}
        q["items"] = [by_id[i] for i in (a1, o1, b1, x1)]                  # a and b start the same server
    assert rq.regroup() == [a1, b1, o1, x1]
    assert waiting(rq) == [a1, b1, o1, x1]


def test_regroup_leaves_paused_and_finished_items_where_they_are(rq):
    a1 = rq.add("s1", "a")["id"]
    done = rq.add("s1", "o")["id"]
    o1 = rq.add("s1", "o")["id"]
    paused = rq.add("s1", "x")["id"]
    a2 = rq.add("s1", "b")["id"]
    set_state(rq, done, state="done")
    set_state(rq, paused, state="paused")
    with rq.locked() as q:
        by_id = {x["id"]: x for x in q["items"]}
        q["items"] = [by_id[i] for i in (a1, done, o1, paused, a2)]
    rq.regroup()
    assert [x["id"] for x in rq.read()["items"]] == [a1, done, a2, paused, o1]


# ---------- process checks ----------

def test_a_live_process_is_alive_and_nothing_else_is(rq):
    import os
    assert rq.alive(os.getpid()) and not rq.alive(None) and not rq.alive(2**22 + 1)


def test_a_worker_is_alive_only_with_a_live_pid_and_a_recent_heartbeat(rq):
    import os
    me = os.getpid()
    assert rq.worker_alive({"worker": {"pid": me, "seen": time.time()}})
    assert not rq.worker_alive({"worker": {"pid": me, "seen": time.time() - 60}})
    assert not rq.worker_alive({"worker": {"pid": 2**22 + 1, "seen": time.time()}})
    assert not rq.worker_alive({})


def test_runs_started_outside_the_queue_are_found_among_the_processes(monkeypatch):
    from evalkit import runqueue
    lines = "\n".join([
        "101 /x/evalkit run -s core-skills -c a",                  # a run by hand
        "102 /x/evalkit explore grid",                              # a study by hand
        "103 /x/evalkit explore grid --report",                     # reading a report: not a GPU user
        "104 /x/evalkit explore grid --dry-run",
        "105 pgrep -af evalkit (run|explore) ",                     # the search itself
        "106 /x/evalkit run --dry-run",                             # no -s: not a run
    ])
    monkeypatch.setattr(runqueue.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": lines})())
    assert [l.split()[0] for l in runqueue.other_runs()] == ["101", "102"]


# ---------- command line ----------

def test_the_command_line_adds_lists_holds_and_releases(rq, capsys):
    rq.main(["add", "-s", "s1", "-c", "a", "--reps", "2", "--notes", "hello"])
    rq.main(["add", "-e", "grid"])
    rq.main(["pause", "1"])
    capsys.readouterr()
    rq.main(["list"])
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "worker: not running"
    assert out[1].split() == ["#1", "paused", "s1", "a"] and out[2].split() == ["#2", "waiting", "explore", "grid"]
    rq.main(["pause"])
    assert rq.read()["paused"] is True
    rq.main(["list"])
    assert "(paused)" in capsys.readouterr().out.splitlines()[0]
    rq.main(["resume"])
    rq.main(["resume", "1"])
    assert rq.read()["paused"] is False and states(rq)[1] == "waiting"


def test_the_command_line_needs_a_suite_and_a_config_to_add(rq):
    with pytest.raises(SystemExit):
        rq.main(["add", "-s", "s1"])


def test_the_command_line_cancels_removes_retries_clears_and_regroups(rq, capsys):
    rq.main(["add", "-s", "s1", "-c", "a"])
    rq.main(["add", "-s", "s1", "-c", "o"])
    rq.main(["cancel", "1"])
    rq.main(["retry", "1"])
    rq.main(["remove", "2"])
    rq.main(["clear"])
    assert [(x["id"], x["state"]) for x in rq.read()["items"]] == [(3, "waiting")]
    capsys.readouterr()
    rq.main(["regroup"])
    assert capsys.readouterr().out.strip() == "waiting, in run order: #3"
