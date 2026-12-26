"""A parallel test as a queue item, with a real `evalkit parallel` process and a real stub server: postpone, requeue, and a
postpone whose Ctrl-C is lost."""

import pytest

from conftest import free_port, listening, write_yaml
from evalkit.engines import Command
from test_runqueue_runs import WRAPPER, managed_config, query, run_root  # noqa: F401  (run_root is a fixture)

pytestmark = pytest.mark.slow
# the stub's engine can take several requests, and levels are short
PATCHED = WRAPPER.replace("from evalkit.cli import main\n", """from evalkit import parallel
from evalkit.cli import main
from evalkit.engines import Command
Command.for_parallel = lambda self, cfg, n, context: dict(cfg)
parallel.MIN_REQUESTS, parallel.CHECK_S = 8, 0.1
""")


@pytest.fixture
def queued(run_root, tmp_path, monkeypatch):  # noqa: F811
    assert "for_parallel" in PATCHED
    run_root.rq.EVALKIT.write_text(PATCHED)
    monkeypatch.setattr(Command, "for_parallel", lambda self, cfg, n, context: dict(cfg), raising=False)   # queue add
    monkeypatch.setenv("FAKE_SERVER_DELAY", "0.15")   # x1: 8 requests, ~1.2 s; x2: ~0.6 s; x4: ~0.6 s
    port = free_port()
    managed_config(tmp_path, "stub-a", port)
    write_yaml(tmp_path / "suites" / "speed-memory.yaml", {"description": "d", "tasks": ["writing.explain_fridge_to_teen"]})
    write_yaml(tmp_path / "parallel" / "stub-levels.yaml", {
        "description": "d", "configs": ["stub-a"], "levels": [1, 2, 4], "context": 2048, "workloads": ["chat"]})
    return run_root, tmp_path, port


@pytest.mark.parametrize("lost", [False, True], ids=["ctrl-c", "ctrl-c lost"])
def test_a_postponed_parallel_test_stops_its_server_and_continues_with_the_missing_levels(queued, monkeypatch, lost):
    w, root, port = queued
    if lost:
        monkeypatch.setenv("LOSE_CTRL_C", "1")
    a = w.rq.add_parallel("stub-levels")["id"]
    w.start()
    levels = lambda: query(root, "SELECT level, COUNT(*) FROM parallel_request GROUP BY level")
    w.wait_until("the first level", lambda: levels(), limit=60)
    w.rq.postpone(a)
    x = w.wait(a, "postponed", "done", "failed", "cancelled", limit=30)
    kept = query(root, "SELECT id, started_at FROM parallel_request ORDER BY id")
    assert x["state"] == "postponed", w.log(a)
    assert query(root, "SELECT status, queue_item_id FROM parallel_run") == [("interrupted", a)]
    assert all(n == (8 if lv < 4 else 16) for lv, n in levels()) and len(levels()) < 3   # whole levels only
    w.wait_until("the server to stop", lambda: not listening(port), limit=30)
    assert query(root, "SELECT COUNT(*) FROM model_server") == [(0,)]

    monkeypatch.delenv("LOSE_CTRL_C", raising=False)
    w.rq.requeue(a)
    x = w.wait(a, "done", "failed", "cancelled", limit=60)
    assert x["state"] == "done" and x["starts"] == 2, w.log(a)
    assert levels() == [(1, 8), (2, 8), (4, 16)]
    assert query(root, f"SELECT id, started_at FROM parallel_request ORDER BY id LIMIT {len(kept)}") == kept
    assert query(root, "SELECT id, status FROM parallel_run") == [(1, "done")]
    assert "continuing parallel run 1" in w.log(a) and "total tok/s" in w.log(a)
    assert query(root, "SELECT outcome, load_s > 0 FROM parallel_setup") == [("done", 1)]
