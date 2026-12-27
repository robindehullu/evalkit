---
name: evalkit-tests
description: Write, change, speed up or debug evalkit's own pytest tests (tests/test_*.py, conftest.py, the stub servers) so that they stay fast and don't flake. Use before adding or editing a test in evalkit, when the suite got slower, when a test fails only sometimes or only under load, or when asked to review or optimize the tests. For benchmark tasks (task.yaml), use evalkit-tasks instead.
---

# Writing evalkit tests

The goal: a test fails when the code is wrong and at no other time, and costs as close to nothing as it can. Almost all
the time this suite ever lost went to waiting and to building the same thing again, not to checking.

The canonical copy of this file is `tests/SKILL.md` in the evalkit repo. The rules for when a check is needed and how to run them
are in CLAUDE.md, "Commands" and "Tests and checks".

## Before you write one

1. Look for a test that already runs the same code path. Add an assertion or a parameter there rather than a second setup.
2. Test at the lowest level that can show the bug: a function, then a temporary database, then a stub server in
   this process, then a child process, and only then a real `evalkit run` (marked `slow`).
3. Before you parametrize over modules or engines, check that they run different code. `h2h3.hidden` *is*
   `h2h2.hidden`: one assertion of that replaced three 1 s tests.

## What to use

| You need | Use | Not |
|---|---|---|
| a new database at this code's schema | `conftest.new_db(path)`: copies a template | `migrations.migrated(path)`, unless the migration is what you test |
| a history with answers and grades | `test_fixture.build` or `.synced` | your own rows and a `sync.run` |
| a queue with configs and suites | the `queue_root` fixture; `queue_worker` for a worker in threads | a real worker process |
| a model server in this process | `conftest.serve(httpd)`: stops in 10 ms | `serve_forever()` with its 0.5 s poll |
| a model server evalkit starts | `STUB_COMMAND`, `fake_strata.py`, `fake_vllm.py` on `free_port()`, which keeps the port for it | a fixed port, or a port you looked up and let go: another test gets it |
| a state only the worker or another process writes | `set_item`, `hold_lease`, `drop_lease` | running the worker until it gets there |
| a GPU reading | set the function of `hw` the test is about | the real `nvidia-smi`: conftest hides it (`no_gpu_readings`), except in test_hw |

An expensive thing that no test changes is made once per process: a module constant (`TASKS = tasks.discover(ROOT)`), a
module-scoped fixture, or a template that each test copies. Something a test changes is never shared.

## Time

**Never sleep to let something happen.** Wait for the thing itself, look every 10 ms, and give the wait a generous limit:
`worker.wait(id, "done")`, `worker.wait_until("the first answers", lambda: ...)`. The limit costs nothing when the test
passes, so make it 10 s or more.

**Wait for the right thing.** A pid exists before the program has installed its signal handler, and the worker
takes its lease before it clears crashed items. Have the stand-in write a file when it is ready, or wait for the state you assert on.

**A Python stand-in can miss a Ctrl-C.** One that arrives while Python imports is now and then dropped ("Exception ignored
in: … `_get_module_lock`"), and the program runs on. evalkit then reads `stop_asked`; a stand-in doesn't. Make one that must stop
at any moment a shell script that ends in `exec sleep` (`FAKE_EVALKIT` in test_runqueue_worker).

**Don't read back a state the worker may change.** After `rq.requeue(id)` a running worker can start the item before the
test looks. Assert on what `requeue` returned, or pause the queue first.

**To show that nothing happens, sleep a few polls** of whatever could do it: 0.1 s for a worker that polls every 0.02 s. This
is the one good use of a sleep. First wait for the state in which it could have happened.

**Make time a value.** Code that waits or polls has a module constant (`runner.READY_POLL_S`, `runqueue.LEASE_S`,
`parallel.CHECK_S`), and the test sets it with monkeypatch. A number written inside a `sleep()` in evalkit can't be set: give it a
name, keep its value. A child process doesn't see the monkeypatch; its wrapper script sets the constant (`WRAPPER` in
test_runqueue_runs).

**Move the clock when only the arithmetic matters.** An expiry needs no real seconds:

```python
now = [time.time()]
monkeypatch.setattr(rq, "time", types.SimpleNamespace(time=lambda: now[0]))
now[0] += 1.1 * rq.LEASE_S
```

**When real time must pass, keep the ratios.** A lease of 0.4 s renewed every 0.05 s shows what 60 s and 5 s show. Leave
room for a machine that is ten times slower than usual: the thing that must not happen by accident needs 0.2 s or more of
slack. A stub's delay is only for a test that needs one (stopping a run half-way, comparing speeds); elsewhere it answers at once.

**Start racers together with a handshake**: each prints `ready`, then the test sends them all one start time. A fixed
"in 1.5 s" is too long on a quiet machine and too short on a busy one.

## Clean up

- A teardown that stops something looks again until it has ended. Looking once misses what is just starting:
  `Worker.stop()` did, and now and then waited out 15 s and left the process behind.
- A test that starts a process stops it in `finally` and reaps it (`wait()`). A zombie counts as alive.
- Processes you start on their own get `start_new_session=True`, so that stopping the group can't hit pytest.

## A test that fails sometimes

Don't raise a timeout, add a sleep or rerun until it passes. Find which two things race, then decide whose bug it is. It may be
evalkit's: a stub that answered at once showed that `parallel.Clients.run` crashed when its last client ended
between two looks. Write a test that forces that order every time, see it fail, then fix the code.

## Measure

One process, so that a test's time is its own:

```bash
.venv/bin/python -m pytest -q tests/test_x.py -n0 --durations=15 --durations-min=0.02
```

Every run ends with the slowest tests over 1 s. In the fast suite nothing should be there on a quiet machine, except the
hard-task harness's hang test, whose limit is whole seconds. A test over 0.3 s needs a reason.

- Compare `real` with `user` time. Much more real than user means the suite waits: look for sleeps, polls and timeouts.
- For CPU: `python -m cProfile -s tottime -m pytest -n0 -p no:cacheprovider tests/test_x.py`.
- Look at `setup` and `teardown` too. A teardown that takes long once in a few runs is a race, not a slow test.
- The machine is shared. While the queue runs a model, use `nice -n 19` and `-n4`: its speeds are results. Compare two
  measurements only if the load was alike (`uptime`): one build on all cores made the suite ten times slower.

After you change a test that depends on time, run its file five times, once while something else keeps the cores busy. After
a speed-up, compare the number of tests with before and name each test you removed or merged, and why nothing is lost.
