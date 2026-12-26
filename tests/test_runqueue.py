"""Retrying the repo's own studies and suites (a throwaway root and database that link the repo's suites, configs and
studies; they are only read)."""
from pathlib import Path

import pytest

from conftest import new_db
from evalkit import explore, runqueue

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def queue(tmp_path, monkeypatch):
    for d in ("suites", "configs", "explore", "tasks", "models.yaml"):
        (tmp_path / d).symlink_to(REPO / d)
    new_db(tmp_path / "data" / "evalkit.sqlite").close()
    monkeypatch.setattr(runqueue, "ROOT", tmp_path)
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
