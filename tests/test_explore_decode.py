"""The decode probes ask the questions of the suite `explore.SPEED_SUITE`, as the model receives them. A study run
records them with its probe settings, so a run that measured other prompts, or none, is not continued with these."""
import pytest
import yaml

from conftest import ROOT
from evalkit import explore, migrations, suites, tasks

SPEED_PROMPTS = explore.speed_prompts   # the real one: conftest replaces it in every test, as a test root has no suites


def test_the_decode_probes_ask_the_speed_suite_questions():
    index = tasks.index(ROOT)
    ids = suites.resolve(explore.SPEED_SUITE, suites.load_all(ROOT), index)["task_ids"]
    path = {t["task_id"]: t["path"] for t in index}
    assert ids
    assert SPEED_PROMPTS(ROOT) == [[i.split(".")[-1], tasks.load_folder(ROOT / path[i], ROOT)["prompt"]] for i in ids]


def test_a_root_without_the_speed_suite_is_an_error(tmp_path):
    """Not a study without decode probes, which would rank on the long answer alone."""
    with pytest.raises(KeyError, match=explore.SPEED_SUITE):
        SPEED_PROMPTS(tmp_path)


def test_a_suite_without_questions_is_an_error(tmp_path):
    (tmp_path / "suites").mkdir()
    (tmp_path / "suites" / f"{explore.SPEED_SUITE}.yaml").write_text(yaml.safe_dump({"description": "d", "tasks": []}))
    with pytest.raises(ValueError, match="no questions"):
        SPEED_PROMPTS(tmp_path)


def start(con, root, monkeypatch, prompts):
    """Start study `grid` with these decode prompts and stop before its first candidate: the run's id."""
    class Started(Exception):
        pass

    def stage(*a, **k):
        raise Started
    monkeypatch.setattr(explore, "speed_prompts", lambda r: prompts)
    monkeypatch.setattr(explore, "_run_stage", stage)
    monkeypatch.setattr(explore, "_register", lambda *a, **k: [])
    with pytest.raises(Started):
        explore.run(con, root, "grid", rounds=1)
    return con.execute("SELECT max(id) FROM explore_run WHERE study = 'grid'").fetchone()[0]


def test_a_study_run_records_its_decode_prompts_and_continues_only_with_them(queue_root, monkeypatch):
    con = migrations.db.connect(queue_root.db_file())
    rid = start(con, queue_root.ROOT, monkeypatch, [["short", "p"]])
    spec = yaml.safe_load(con.execute("SELECT spec FROM explore_run WHERE id = ?", (rid,)).fetchone()[0])
    assert spec["probe"]["speed_prompts"] == [["short", "p"]]
    assert start(con, queue_root.ROOT, monkeypatch, [["short", "p"]]) == rid       # continued
    assert start(con, queue_root.ROOT, monkeypatch, [["short", "q"]]) > rid        # other prompts: a new run

