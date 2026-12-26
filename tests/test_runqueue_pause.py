"""A pause in the queue: an entry that pauses the queue when it is reached, and can power the machine off then.

The queue is the throwaway one of `queue_root`. `sudo` is a stand-in that records its arguments and writes the unit
file systemd-run would make, in a temporary folder: no test asks for a password or can power anything off."""
import json
import stat

import pytest

from conftest import drop_lease, hold_lease, queue_db, set_item
from evalkit import cli, poweroff
from test_runqueue_worker import worker  # noqa: F401  (the fixture: a worker whose evalkit is a stand-in)

pytestmark = pytest.mark.usefixtures("sudo")

@pytest.fixture
def rq(queue_root):
    return queue_root


def line(rq):
    return [x["id"] for x in rq.read()["items"]]


def item(rq, iid):
    return next(x for x in rq.read()["items"] if x["id"] == iid)


def fired(rq):
    """The trigger files evalkit has written: each one starts the unit that waits for it."""
    d = rq.ROOT / "data" / "poweroff"
    return sorted(p.name for p in d.iterdir()) if d.exists() else []


def token(rq, iid):
    con = queue_db(rq)
    try:
        return con.execute("SELECT poweroff FROM queue_item WHERE id = ?", (iid,)).fetchone()[0]
    finally:
        con.close()


def queue(*args):
    cli.main(["queue", *map(str, args)])


# ---------- its place in the queue ----------

def test_a_pause_goes_to_the_end_to_the_front_or_after_an_item(rq):
    a, b = rq.add("s1", "a")["id"], rq.add("s1", "o")["id"]
    end = rq.add_pause(notes="done for today")
    assert (end["kind"], end["state"], end["notes"]) == ("pause", "waiting", "done for today")
    after = rq.add_pause(after=a)["id"]
    assert line(rq) == [a, after, b, end["id"]]
    set_item(rq, a, state="running")
    front = rq.add_pause(front=True)["id"]
    assert line(rq) == [a, front, after, b, end["id"]]


def test_a_pause_with_nothing_before_it_is_refused(rq):
    with pytest.raises(ValueError, match="nothing runs or waits before it"):
        rq.add_pause()
    a = rq.add("s1", "a")["id"]
    with pytest.raises(ValueError, match="nothing runs or waits before it"):
        rq.add_pause(front=True)
    set_item(rq, a, state="done")
    with pytest.raises(ValueError, match="item is done"):
        rq.add_pause(after=a)
    assert line(rq) == [a]


def test_a_pause_moves_and_is_postponed_requeued_cancelled_and_retried_like_any_item(rq):
    a, b = rq.add("s1", "a")["id"], rq.add("s1", "o")["id"]
    h = rq.add_pause()["id"]
    rq.move(h, -1)
    assert line(rq) == [a, h, b]
    rq.postpone(h)
    assert item(rq, h)["state"] == "postponed"
    rq.requeue(h)
    rq.cancel(h)
    assert item(rq, h)["state"] == "cancelled"
    again = rq.retry(h)
    assert again["kind"] == "pause" and line(rq)[-1] == again["id"]


# ---------- the worker reaches it ----------

def test_the_queue_pauses_at_a_pause_and_resume_goes_on_after_it(worker):  # noqa: F811
    rq = worker.rq
    a = rq.add("ok", "a")["id"]
    h = rq.add_pause()["id"]
    b = rq.add("ok", "o")["id"]
    worker.start()
    worker.wait(h, "done")
    worker.gone()
    assert rq.is_paused() and "finished" in item(rq, h)
    assert item(rq, a)["state"] == "done" and item(rq, b)["state"] == "waiting"
    assert fired(rq) == []   # a plain pause leaves the machine on
    rq.resume()
    worker.wait(b, "done")


def test_a_postponed_pause_is_passed(worker):  # noqa: F811
    rq = worker.rq
    rq.add("ok", "a")
    h = rq.add_pause()["id"]
    b = rq.add("ok", "o")["id"]
    rq.postpone(h)
    worker.start()
    worker.wait(b, "done")
    assert not rq.is_paused() and item(rq, h)["state"] == "postponed"


def test_a_pause_waits_for_a_run_started_outside_the_queue(worker):  # noqa: F811
    """Its power-off would cut that run short."""
    rq = worker.rq
    a = rq.add("ok", "a")["id"]
    h = rq.add_pause(poweroff_too=True)["id"]
    set_item(rq, a, state="done")
    hold_lease(rq, "gpu", "run")
    worker.start()
    worker.wait_until("the worker to see the outside run",
                      lambda: rq.read()["worker"].get("status", "").startswith("waiting for a run"))
    assert item(rq, h)["state"] == "waiting" and fired(rq) == []
    drop_lease(rq)
    worker.wait(h, "done")
    worker.gone()
    assert fired(rq) == [token(rq, h)]


# ---------- powering off ----------

def test_sudo_arms_a_unit_that_powers_off_once_its_file_exists(rq, sudo):
    rq.add("s1", "a")
    h = rq.add_pause(poweroff_too=True)
    args = json.loads((sudo / "sudo-args").read_text())
    t = token(rq, h["id"])
    assert args[0] == "systemd-run" and f"--unit=evalkit-poweroff-{t}" in args and "--remain-after-exit" in args
    assert f"--path-property=PathExists={rq.ROOT.resolve()}/data/poweroff/{t}" in args
    assert args[args.index("shutdown"):][:3] == ["shutdown", "-h", "+1"]
    assert h["poweroff"] == "authorized" and fired(rq) == []
    assert stat.S_IMODE((rq.ROOT / "data" / "poweroff").stat().st_mode) == 0o700
    assert t not in json.dumps(rq.read())   # what programs and the page read does not name the trigger


def test_reaching_an_authorized_pause_powers_off_after_the_worker_let_go(worker, monkeypatch):  # noqa: F811
    rq, seen = worker.rq, []
    fire = poweroff.fire
    monkeypatch.setattr(poweroff, "fire", lambda *a: (seen.append((rq.is_paused(), rq.holder("gpu"), rq.holder("worker"))),
                                                      fire(*a))[1])
    rq.add("ok", "a")
    h = rq.add_pause(poweroff_too=True)["id"]
    b = rq.add("ok", "o")["id"]
    worker.start()
    worker.wait(h, "done")
    worker.gone()
    assert seen == [(True, None, None)]   # paused, so nothing starts by itself after the next boot
    assert fired(rq) == [token(rq, h)] and item(rq, b)["state"] == "waiting"


def test_a_queue_resumed_before_the_power_off_stays_on(worker, monkeypatch):  # noqa: F811
    rq = worker.rq
    monkeypatch.setattr(rq, "_stop_kept", rq.resume)   # resumed between reaching the pause and powering off
    rq.add("ok", "a")
    h = rq.add_pause(poweroff_too=True)["id"]
    b = rq.add("ok", "o")["id"]
    worker.start()
    worker.wait(b, "done")
    worker.gone()
    assert item(rq, h)["state"] == "done" and fired(rq) == []


def test_an_authorization_ends_with_a_reboot_and_can_be_given_again(worker, sudo, capsys):  # noqa: F811
    rq = worker.rq
    a = rq.add("ok", "a")["id"]
    h = rq.add_pause(poweroff_too=True)["id"]
    first = token(rq, h)
    (sudo / "units" / f"evalkit-poweroff-{first}.path").unlink()   # what a reboot does to a transient unit
    assert item(rq, h)["poweroff"] == "expired"
    queue("list")
    assert f"evalkit queue poweroff {h}" in capsys.readouterr().out
    queue("poweroff", h)
    assert item(rq, h)["poweroff"] == "authorized" and token(rq, h) != first
    (sudo / "units" / f"evalkit-poweroff-{token(rq, h)}.path").unlink()
    worker.start()
    worker.wait(h, "done")
    worker.gone()
    assert rq.is_paused() and fired(rq) == [] and item(rq, a)["state"] == "done"
    assert "stays on" in capsys.readouterr().out


def test_without_sudo_nothing_is_added(rq, sudo):
    a = rq.add("s1", "a")["id"]
    (sudo / "refuse").write_text("")
    with pytest.raises(poweroff.NotAuthorized):
        rq.add_pause(poweroff_too=True)
    assert line(rq) == [a]
    h = rq.add_pause()["id"]
    with pytest.raises(SystemExit, match="not authorized"):
        queue("poweroff", h)
    assert "poweroff" not in item(rq, h)


def test_a_refused_pause_does_not_ask_for_a_password(rq, sudo):
    with pytest.raises(ValueError):
        rq.add_pause(poweroff_too=True)
    assert not (sudo / "sudo-args").exists()


def test_only_a_pause_that_waits_can_power_off(rq, sudo):
    a = rq.add("s1", "a")["id"]
    h = rq.add_pause()["id"]
    with pytest.raises(ValueError, match="not a pause"):
        rq.authorize_poweroff(a)
    set_item(rq, h, state="done")
    with pytest.raises(ValueError, match="item is done"):
        rq.authorize_poweroff(h)
    assert not (sudo / "sudo-args").exists()


# ---------- a password from the dashboard ----------

def test_a_password_goes_to_sudo_on_its_standard_input_only(rq, sudo, capfd):
    rq.add("s1", "a")
    h = rq.add_pause()["id"]
    rq.authorize_poweroff(h, password="right horse")
    args = json.loads((sudo / "sudo-args").read_text())
    assert args[:4] == ["-k", "-S", "-p", ""]   # -k: neither uses nor leaves a cached password
    assert args[4] == "systemd-run" and "right horse" not in json.dumps(args)
    assert item(rq, h)["poweroff"] == "authorized"
    assert "right horse" not in "".join(capfd.readouterr())
    assert b"right horse" not in b"".join(f.read_bytes() for f in (rq.ROOT / "data").rglob("*") if f.is_file())


def test_a_wrong_password_authorizes_nothing_and_is_not_repeated(rq, sudo):
    rq.add("s1", "a")
    h = rq.add_pause()["id"]
    with pytest.raises(poweroff.NotAuthorized) as e:
        rq.authorize_poweroff(h, password="wrong horse")
    assert "wrong horse" not in str(e.value) and "Sorry, try again." in str(e.value)
    assert "poweroff" not in item(rq, h)


@pytest.mark.parametrize("password", ["", "one\ntwo", "nul\0"])
def test_a_password_that_is_no_single_line_does_not_reach_sudo(rq, sudo, password):
    rq.add("s1", "a")
    h = rq.add_pause()["id"]
    with pytest.raises(poweroff.NotAuthorized):
        rq.authorize_poweroff(h, password=password)
    assert not (sudo / "sudo-args").exists()


# ---------- command line ----------

def test_the_command_line_adds_and_lists_pauses(rq, capsys):
    queue("add", "-s", "s1", "-c", "a")
    queue("add", "-s", "s1", "-c", "o")
    queue("add", "--pause", "--after", 1, "--poweroff", "--notes", "night")
    queue("add", "--pause")
    capsys.readouterr()
    queue("list")
    out = [" ".join(x.split()) for x in capsys.readouterr().out.splitlines()[1:]]
    assert out == ["#1 waiting s1 a", "#3 waiting pause the queue, then power off", "#2 waiting s1 o",
                   "#4 waiting pause the queue"]


@pytest.mark.parametrize("args", [("--poweroff",), ("--after", 1), ("--pause", "--reps", 2), ("--pause", "-e", "grid")])
def test_options_that_do_not_go_together_are_refused(rq, args):
    base = () if "--pause" in args else ("-s", "s1", "-c", "a")
    with pytest.raises(SystemExit):
        queue("add", *base, *args)
    assert line(rq) == []
