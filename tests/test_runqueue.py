"""The run queue's items (a throwaway queue file; the repo's suites, configs and studies are only read)."""
import pytest

from evalkit import explore, runqueue


@pytest.fixture
def queue(tmp_path, monkeypatch):
    monkeypatch.setattr(runqueue, "QFILE", tmp_path / "q.json")
    monkeypatch.setattr(runqueue, "LOCK", tmp_path / "q.lock")
    return runqueue


def test_a_study_can_be_retried(queue):
    study = sorted(explore.load_all(queue.ROOT))[0]
    first = queue.add_explore(study, notes="first try")
    again = queue.retry(first["id"])
    assert again["id"] != first["id"]
    assert (again["kind"], again["study"], again["notes"]) == ("explore", study, "first try")


def test_a_suite_run_can_be_retried(queue):
    suite, config = sorted(queue.names("suites"))[0], "stub-server-for-tests"
    first = queue.add(suite, config, reps=2)
    again = queue.retry(first["id"])
    assert (again["suite"], again["config"], again["reps"]) == (suite, config, 2)
