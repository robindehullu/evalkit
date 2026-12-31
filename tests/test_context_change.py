"""A config whose context alone changed keeps the answers the old context did not touch, once someone gives the evidence
that its speed is the same (db.keep_answers); the others are out of date and run again (views.KEPT)."""
import copy
import json

import pytest
import yaml

from evalkit import cli, configs, db, migrations, runner, structured
from test_fixture import synced

OLD, NEW = 32768, 65536
WHY = "study beta-context run 1: the same speed"
SCORES = "SELECT scope, config, answers, score, pass FROM leaderboard ORDER BY 1, 2"


def rows(con, sql, *args):
    return [tuple(r) for r in con.execute(sql, args)]


def todo(con):
    return {(t, r) for t, r in con.execute(
        "SELECT t.task_id, t.rep FROM to_run t JOIN dim_scope_member m ON m.suite_version_id = t.suite_version_id"
        " AND m.scope = t.suite WHERE t.config = 'beta' AND t.suite IN ('core', 'speed')")}


def outdated(con):
    return {r[0] for r in con.execute("SELECT sample_id FROM fact_answer WHERE config = 'beta' AND counts AND outdated_config")}


class History:
    """The fixture's beta, whose version 1 had a context of OLD tokens; every answer ended by itself."""

    def __init__(self, con):
        self.con = con
        self.id, spec = con.execute("SELECT cv.id, cv.spec FROM config_version cv JOIN config c ON c.id = cv.config_id"
                                    " WHERE c.name = 'beta'").fetchone()
        self.old = {**json.loads(spec), "settings": {"context": OLD}}
        con.execute("UPDATE config_version SET spec = ?, hash = ? WHERE id = ?",
                    (db.jdump(self.old), db.config_hash("beta", self.old), self.id))
        con.execute("UPDATE sample SET ended_by = 'model' WHERE status = 'ok'")
        con.commit()
        self.before = todo(con)

    def change(self, context=NEW, **setup):
        """The yaml now resolves to another context (and `setup`), and a sync has seen it."""
        spec = {**copy.deepcopy(self.old), **setup}
        spec["settings"]["context"] = context
        self.con.execute("UPDATE config SET context = ? WHERE name = 'beta'", (context,))
        db.set_current(self.con, "beta", db.config_hash("beta", spec))
        self.con.commit()
        return spec


@pytest.fixture
def beta(tmp_path):
    con = db.connect(synced(tmp_path)[1])
    yield History(con)
    con.close()


ALL = {20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 31, 32}
SPEED = 32   # of an ungraded suite, which measures the setup itself, its memory too


def test_a_new_context_puts_every_answer_out_of_date_until_someone_keeps_them(beta):
    con, spec = beta.con, beta.change()
    assert outdated(con) == ALL
    scores = rows(con, SCORES)
    assert db.keep_answers(con, "beta", spec, WHY, dry_run=True) == (sorted(ALL - {SPEED}), [SPEED])
    assert outdated(con) == ALL
    assert db.keep_answers(con, "beta", spec, WHY) == (sorted(ALL - {SPEED}), [SPEED])
    assert outdated(con) == {SPEED}
    assert todo(con) == beta.before | {("speed.probe", 1)}
    assert rows(con, SCORES) == scores
    assert rows(con, "SELECT config_version_id, for_hash, reason FROM version_kept") == [
        (beta.id, db.config_hash("beta", spec), WHY)]


@pytest.mark.parametrize("touched", [
    "ended_by = 'context'",
    "ended_by = NULL",   # nobody knows how it ended
    """extra = '{"harness_record": {"compactions": 1}}'"""])
def test_every_rep_of_a_task_the_old_context_touched_runs_again(beta, touched):
    con, spec = beta.con, beta.change()
    con.execute(f"UPDATE sample SET {touched} WHERE id = 22")
    db.keep_answers(con, "beta", spec, WHY)
    assert outdated(con) == {22, 23, SPEED}
    assert {("math.mul", 1), ("math.mul", 2)} <= todo(con)


def test_a_rep_asked_again_leaves_the_others_out_of_date(beta):
    """The rerun replaces the answer the context cut: the other reps still wait for theirs."""
    con, spec = beta.con, beta.change()
    con.execute("UPDATE sample SET ended_by = 'context' WHERE id = 22")
    db.keep_answers(con, "beta", spec, WHY)
    vid = db.upsert_config_version(con, "beta", spec, label="beta")
    db.set_current(con, "beta", db.config_hash("beta", spec))
    answer = dict(con.execute("SELECT * FROM sample WHERE id = 22").fetchone())
    del answer["id"]
    new = structured.insert_replacing(con, {**answer, "config_version_id": vid, "ended_by": "model"})
    assert rows(con, "SELECT superseded_by FROM sample WHERE id = 22") == [(new,)]
    assert outdated(con) == {23, SPEED}


def test_a_smaller_context_keeps_only_answers_that_fit_in_it(beta):
    con, spec = beta.con, beta.change(context=16384)
    con.execute("UPDATE sample SET prompt_tokens = 10000, gen_tokens = 7000 WHERE id = 20")
    db.keep_answers(con, "beta", spec, WHY)
    assert {20, 21} <= outdated(con) and 22 not in outdated(con)


def test_a_long_answer_fits_in_a_larger_context(beta):
    con, spec = beta.con, beta.change()
    con.execute("UPDATE sample SET gen_tokens = 90000 WHERE id = 20")   # the turns of an agent task together
    db.keep_answers(con, "beta", spec, WHY)
    assert outdated(con) == {SPEED}


def test_answers_held_back_by_a_reply_limit_still_run_again(beta):
    con, spec = beta.con, beta.change()
    con.execute("UPDATE sample SET outdated_limit = 1 WHERE id = 20")
    kept, again = db.keep_answers(con, "beta", spec, WHY)
    assert again == [20, SPEED] and ("math.add", 1) in todo(con)


def test_they_are_kept_for_one_setup_only(beta):
    con, spec = beta.con, beta.change()
    db.keep_answers(con, "beta", spec, WHY)
    beta.change(context=131072)
    assert outdated(con) == ALL   # nobody looked at this one
    beta.change()
    assert outdated(con) == {SPEED}
    beta.change(context=OLD)
    assert outdated(con) == set()


def test_only_the_context_may_differ(beta):
    con = beta.con
    for spec in (beta.change(sampling={"temperature": 0.1}), {k: v for k, v in beta.change().items() if k != "settings"}):
        with pytest.raises(db.KeepError):
            db.keep_answers(con, "beta", spec, WHY)
    with pytest.raises(db.KeepError, match="evidence"):
        db.keep_answers(con, "beta", beta.change(), " ")
    assert rows(con, "SELECT * FROM version_kept") == []


def test_a_run_shows_the_kept_answers_as_reused(beta):
    con, spec = beta.con, beta.change()
    db.keep_answers(con, "beta", spec, WHY)
    vid = db.upsert_config_version(con, "beta", spec, label="beta")
    db.set_current(con, "beta", db.config_hash("beta", spec))
    old = con.execute("SELECT * FROM run WHERE config_version_id = ? AND suite = 'core'", (beta.id,)).fetchone()
    run = con.execute("INSERT INTO run(suite, suite_version_id, config_version_id, environment_id, params_hash, started_at,"
                      " status) VALUES ('core', ?, ?, ?, ?, ?, 'running')",
                      (old["suite_version_id"], vid, old["environment_id"], old["params_hash"], old["started_at"] + 9999)).lastrowid
    total, done, reused = con.execute("SELECT total, done, reused FROM run_progress WHERE run_id = ?", (run,)).fetchone()
    assert done == reused > 0 and total - done == len(beta.before)
    assert {r[0] for r in con.execute("SELECT sample_id FROM run_answer WHERE for_run = ? AND kept", (run,))} == ALL - {SPEED}


def test_a_dry_run_counts_the_kept_answers_of_a_setup_that_has_not_run_yet(tmp_path, capsys):
    root, path = synced(tmp_path)
    con = db.connect(path)
    now = db.config_hash("beta", configs.resolve(con, configs.load_all(root)["beta"], store=False))
    History(con)   # the stored version has another context than the yaml, so the yaml's setup has no version
    db.set_current(con, "beta", now)
    con.commit()
    assert runner.run(con, root, "core", "beta", dry_run=True) is None
    assert " 0 reused" in capsys.readouterr().out
    con.execute("INSERT INTO version_kept(config_version_id, for_hash, reason, kept_at)"
                " SELECT cv.id, ?, ?, 0 FROM config_version cv JOIN config c ON c.id = cv.config_id WHERE c.name = 'beta'",
                (now, WHY))
    db.set_current(con, "beta", now)
    con.commit()
    waiting = con.execute("SELECT COUNT(*) FROM to_run t JOIN dim_scope_member m ON m.suite_version_id = t.suite_version_id"
                          " AND m.scope = t.suite WHERE t.config = 'beta' AND t.suite = 'core'").fetchone()[0]
    runner.run(con, root, "core", "beta", dry_run=True)
    out = capsys.readouterr().out
    assert " 0 reused" not in out and f"{waiting} to run" in out and "a new version" in out
    con.close()


def test_the_command_keeps_the_answers_of_the_config_as_its_yaml_is_now(tmp_path, monkeypatch, capsys):
    root, path = synced(tmp_path)
    monkeypatch.setenv("EVALKIT_ROOT", str(root))
    with pytest.raises(SystemExit, match="context"):   # an external config states no context in its settings
        cli.main(["keep-answers", "-c", "beta", "--reason", WHY, "--dry-run"])
    cfg = root / "configs" / "beta.yaml"
    cfg.write_text(yaml.safe_dump({**yaml.safe_load(cfg.read_text()), "sampling": {"temperature": 0.3}}))
    with pytest.raises(SystemExit, match="sync"):
        cli.main(["keep-answers", "-c", "beta", "--reason", WHY])


def test_the_migration_adds_the_table_once(tmp_path):
    con = db.open_raw(synced(tmp_path)[1])
    migrations._drop_views(con)
    con.execute("DROP TABLE version_kept")
    con.execute("DROP INDEX ix_sample_version")
    con.execute("ALTER TABLE config_version DROP COLUMN kept")
    for expected in ({"columns added": 1}, {}):
        migrations.stamp(con, 23)
        con.commit()
        assert dict(migrations.migrate(con, log=lambda *a: None))[24] == expected
    assert rows(con, "SELECT SUM(kept) FROM config_version") == [(0,)]
    con.close()
