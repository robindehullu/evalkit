"""Another build that counts as a config version's setup (evalkit/builds.py): a study compares the two builds,
`evalkit builds accept` stores what passes in accepted_build, and db.version_for then gives the old version for the
new build, so its answers stay current. Studies are written straight into a temporary database; runs go to a stub
server. No GPU, no live database."""
import json
import math

import pytest

from evalkit import builds, catalog, cli, db, engines, explore, explore_plan, migrations, runner, sync, views
from test_ledger_errors import stub
from test_ledger_fixture import synced
from test_ledger_rules import point_alpha_at, reply

QUIET = dict(log=lambda *a: None)
OLD = {"commit": "a" * 40, "dirty": False, "version": ["version: 1 (build 1, commit aaaaaaaaa)"]}
NEW = {"commit": "b" * 40, "dirty": False, "version": ["version: 1 (build 1, commit bbbbbbbbb)"]}
POSITIONS = explore.PROBE["kl_positions"]


def spec(name, build=OLD, **kw):
    """A resolved llama-server setup as configs.resolve gives it."""
    return {"name": name, "engine": "llama-server", "args": [["--jinja", None]], "build": build,
            "settings": {"context": 8192}, "files": [{"role": "model", "size": 1, "sha256": "m"}],
            "sampling": {"temperature": 0.6}, "request_extra": {}, "launch": {"argv": ["llama-server"]}, **kw}


def dist(flips=0, far=False):
    """Next-token distributions at every position: two tokens almost equally likely. flips: positions where the
    other one comes first (a different top token, KL ~0); far: the reference's top token much less likely."""
    lp = [-0.3, -1.4] if far else [-0.69, -0.70]
    return {"warmup": 0, "tokens": list(range(POSITIONS)),
            "ids": [[2, 1] if i < flips else [1, 2] for i in range(POSITIONS)], "logprobs": [lp] * POSITIONS}


REF = {"warmup": 0, "tokens": list(range(POSITIONS)), "ids": [[1, 2]] * POSITIONS,
       "logprobs": [[-0.69, -0.70]] * POSITIONS}
FAR_REF = {**REF, "logprobs": [[-0.1, -3.0]] * POSITIONS}


def study(con, groups, status="done", run_id=1):
    """A study run. groups: {group: [(name, spec, rounds, distribution or None, decode tok/s)]}, the reference first."""
    con.execute("INSERT INTO explore_run(id, study, study_hash, spec, rounds, started_at, status)"
                " VALUES (?, 'bump', 'h', '{}', 2, 0, ?)", (run_id, status))
    cid = con.execute("SELECT COALESCE(MAX(id), 0) FROM explore_candidate").fetchone()[0]
    for g, cands in groups.items():
        for i, (name, sp, rounds, d, tps) in enumerate(cands):
            cid += 1
            con.execute("INSERT INTO explore_candidate(id, explore_run_id, grp, name, axes, is_reference, hash, spec)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (cid, run_id, g, name, json.dumps({"build": name}),
                                                             int(i == 0), db.setup_hash(sp), json.dumps(sp)))
            for rnd in range(1, rounds + 1):
                add = lambda probe, **kw: con.execute(
                    f"INSERT INTO explore_measure(candidate_id, round, probe, rep, status, {', '.join(kw)})"
                    f" VALUES (?, ?, ?, 1, 'ok'{', ?' * len(kw)})", (cid, rnd, probe, *kw.values()))
                add("load", load_s=1)
                add("decode:p", gen_tps=tps, text="same text")
                add("long", gen_tps=tps, text="long text")
                if d:
                    add("dist", extra=json.dumps(d))
                add("prefill:4096", prompt_tps=tps * 10, gen_tps=tps, prompt_tokens=4096)
                add("end", rss_mib=1000)
    con.commit()


@pytest.fixture
def con(tmp_path):
    c = migrations.migrated(tmp_path / "data" / "evalkit.sqlite")
    yield c
    c.close()


def version(con, name, sp):
    vid = db.upsert_config_version(con, name, sp, label=name)
    db.set_current(con, name, db.config_hash(name, sp))
    con.commit()
    return vid


def accepted(con):
    return con.execute("SELECT config_version_id, hash FROM accepted_build ORDER BY id").fetchall()


# ---------- the evidence ----------

def test_the_same_predictions_on_another_build_keep_the_version_and_its_answers(con, tmp_path):
    think = version(con, "p-think", spec("p-think", request_extra={"think": True}))
    nothink = version(con, "p-nothink", spec("p-nothink", sampling={"temperature": 0.2}))   # the same server
    study(con, {"prelude": [("old", spec("x"), 2, REF, 100), ("new", spec("x", NEW), 2, dist(flips=2), 104)]})
    assert builds.accept(con, tmp_path, "bump", **QUIET) == 2
    for name, vid, kw in (("p-think", think, {"request_extra": {"think": True}}),
                          ("p-nothink", nothink, {"sampling": {"temperature": 0.2}})):
        new = db.config_hash(name, spec(name, NEW, **kw))
        assert db.version_for(con, new) == vid
        assert db.upsert_config_version(con, name, spec(name, NEW, **kw), label=name) == vid   # no new version
        assert not db.set_current(con, name, new)                       # the same version stays current
        assert con.execute("SELECT is_current FROM config_version WHERE id = ?", (vid,)).fetchone()[0] == 1
    row = con.execute("SELECT kl, top1_same, speed_ratio, prefill_ratio FROM accepted_build LIMIT 1").fetchone()
    assert row["top1_same"] == pytest.approx(254 / 256) and row["kl"] < 1e-4
    assert row["speed_ratio"] == pytest.approx(1.04) and row["prefill_ratio"] == pytest.approx(1.04)
    # a later change of the setup is a new version, as before
    changed = spec("p-think", NEW, request_extra={"think": True}, settings={"context": 4096})
    assert db.version_for(con, db.config_hash("p-think", changed)) is None
    assert builds.accept(con, tmp_path, "bump", **QUIET) == 0           # a second accept adds nothing


def test_a_build_nobody_accepted_or_a_dirty_one_makes_a_new_version(con, tmp_path):
    vid = version(con, "c", spec("c"))
    study(con, {"g": [("old", spec("x"), 2, REF, 100), ("new", spec("x", NEW), 2, REF, 100)]})
    builds.accept(con, tmp_path, "bump", **QUIET)
    other = {**NEW, "commit": "c" * 40}
    assert db.version_for(con, db.config_hash("c", spec("c", other))) is None
    assert db.version_for(con, db.config_hash("c", spec("c", {**NEW, "dirty": True}))) is None
    assert db.version_for(con, db.config_hash("c", spec("c", NEW))) == vid


def test_a_dry_run_shows_the_verdicts_and_writes_nothing(con, tmp_path):
    version(con, "c", spec("c"))
    study(con, {"g": [("old", spec("x"), 2, REF, 100), ("new", spec("x", NEW), 2, REF, 100)]})
    said = []
    assert builds.accept(con, tmp_path, "bump", dry_run=True, log=said.append) == 0
    assert accepted(con) == [] and any("would be accepted" in s for s in said)


@pytest.mark.parametrize("new, ref, why", [
    (("new", spec("x", NEW), 2, dist(far=True), 100), None, "KL"),
    (("new", spec("x", NEW), 2, dist(flips=3), 100), None, "top token at 98.8%"),          # 253 of 256
    (("new", spec("x", NEW), 1, REF, 100), None, "1 complete round"),
    (("new", spec("x", NEW), 2, None, 100), None, "not measured"),
    (("new", spec("x", NEW, settings={"context": 4096}), 2, REF, 100), None, "more than the build"),
    (("new", spec("x", {**NEW, "dirty": True}), 2, REF, 100), None, "clean checkout"),
    (("new", spec("x"), 2, REF, 100), None, "reference's own build"),
    (("new", spec("x", NEW), 2, REF, 100), ("old", spec("x"), 1, REF, 100), "noise floor"),
])
def test_what_is_not_shown_to_be_the_same_is_not_accepted(con, tmp_path, new, ref, why):
    version(con, "c", spec("c"))
    study(con, {"g": [ref or ("old", spec("x"), 2, REF, 100), new]})
    said = []
    assert builds.accept(con, tmp_path, "bump", log=said.append) == 0
    assert accepted(con) == [] and why in "\n".join(said)


def test_an_unfinished_study_is_not_evidence(con, tmp_path):
    version(con, "c", spec("c"))
    study(con, {"g": [("old", spec("x"), 2, REF, 100), ("new", spec("x", NEW), 2, REF, 100)]}, status="interrupted")
    [v] = builds.verdicts(con, 1)
    assert not v["ok"] and v["reasons"] == ["the study run is interrupted, not done"]


def test_speed_is_recorded_not_judged(con, tmp_path):
    version(con, "c", spec("c"))
    study(con, {"g": [("old", spec("x"), 2, REF, 100), ("new", spec("x", NEW), 2, REF, 120)]})
    assert builds.accept(con, tmp_path, "bump", **QUIET) == 1
    assert con.execute("SELECT speed_ratio FROM accepted_build").fetchone()[0] == pytest.approx(1.2)


def test_the_reference_must_be_the_versions_own_build(con, tmp_path):
    """A build accepted for a version is no reference for the next one: differences could add up."""
    version(con, "c", spec("c"))
    third = {**NEW, "commit": "c" * 40}
    study(con, {"g": [("new", spec("x", NEW), 2, REF, 100), ("third", spec("x", third), 2, REF, 100)]})
    said = []
    assert builds.accept(con, tmp_path, "bump", log=said.append) == 0
    assert "no config version has the reference's setup" in "\n".join(said)


def test_a_failing_group_does_not_hold_back_the_others(con, tmp_path):
    a = version(con, "a", spec("a"))
    version(con, "b", spec("b", settings={"context": 4096}))
    big = spec("x", settings={"context": 4096})
    study(con, {"small": [("old", spec("x"), 2, REF, 100), ("new", spec("x", NEW), 2, REF, 100)],
                "big": [("old", big, 2, FAR_REF, 100), ("new", {**big, "build": NEW}, 2, REF, 100)]})
    assert builds.accept(con, tmp_path, "bump", **QUIET) == 1
    assert [r[0] for r in accepted(con)] == [a]


def test_a_config_that_already_ran_the_other_build_is_refused(con, tmp_path):
    version(con, "c", spec("c"))
    own = db.upsert_config_version(con, "c", spec("c", NEW), label="c")   # answers of its own on the new build
    study(con, {"g": [("old", spec("x"), 2, REF, 100), ("new", spec("x", NEW), 2, REF, 100)]})
    said = []
    assert builds.accept(con, tmp_path, "bump", log=said.append) == 0
    assert db.version_for(con, db.config_hash("c", spec("c", NEW))) == own and "refused" in "\n".join(said)


def test_sync_names_the_way_to_keep_the_answers_when_only_the_build_changed(con):
    version(con, "c", spec("c"))
    assert builds.only_build_changed(con, "c", spec("c", NEW)) == ("aaaaaaaaa", "bbbbbbbbb")
    assert builds.only_build_changed(con, "c", spec("c", NEW, settings={"context": 1})) is None   # more than that
    assert builds.only_build_changed(con, "c", spec("c")) is None                                 # nothing changed
    assert "evalkit builds accept" in builds.new_version_hint("c", ("a", "b"))


def test_the_commands_accept_and_list(con, tmp_path, monkeypatch, capsys):
    version(con, "c", spec("c"))
    study(con, {"g": [("old", spec("x"), 2, REF, 100), ("new", spec("x", NEW), 2, REF, 100)]})
    monkeypatch.setenv("EVALKIT_ROOT", str(tmp_path))
    cli.main(["builds", "list"])
    assert "no build accepted yet" in capsys.readouterr().out
    cli.main(["builds", "accept", "bump", "--dry-run"])
    assert accepted(con) == []
    cli.main(["builds", "accept", "bump"])
    assert "1 config version(s) accepted" in capsys.readouterr().out
    cli.main(["builds", "list"])
    assert "c v1 (aaaaaaaaa): bbbbbbbbb accepted" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="no exploration run of study nothing"):
        cli.main(["builds", "accept", "nothing"])


# ---------- studies and the schema ----------

def test_a_study_change_can_run_another_build():
    base = {"name": "b", "engine": "llama-server", "build": "/old/llama-server", "model": {"file": "/m.gguf"}}
    assert explore.apply_change(base, {"build": "/new/llama-server"})["build"] == "/new/llama-server"
    assert explore.apply_change(base, None)["build"] == "/old/llama-server"
    grid = {"name": "bump", "description": "d", "groups": {"g": {"base": "b"}}, "race": False,
            "axes": {"build": {"old": None, "new": {"build": "/new/llama-server"}}}, "reference": {"build": "old"}}
    assert explore_plan.check_study(grid, None, {"b": base}) == []


def test_step_11_is_checked_by_state(con):
    assert migrations.STEPS[11].apply(con) == {}
    assert migrations.migrate(con, **QUIET) == []
    assert {"engine_build"} <= {r[1] for r in con.execute("PRAGMA table_info(run)")}


# ---------- what a run records, and leaderboards over two builds ----------

def test_runs_record_their_build_and_a_board_row_says_it_mixes_two(tmp_path, monkeypatch):
    root, path = synced(tmp_path)
    con = migrations.migrated(path)
    httpd = stub(lambda n: reply("ANSWER: 4"))
    point_alpha_at(root, httpd.server_port)
    monkeypatch.setattr(engines.External, "build", lambda self, cfg: OLD)
    sync.run(con, root, force=True, **QUIET)
    try:
        runner.run(con, root, "extra", "alpha", auto_grade=False)
        vid = con.execute("SELECT config_version_id FROM run ORDER BY id DESC LIMIT 1").fetchone()[0]
        old = json.loads(con.execute("SELECT spec FROM config_version WHERE id = ?", (vid,)).fetchone()[0])
        con.execute("INSERT INTO explore_run(id, study, study_hash, spec, started_at, status) VALUES (1, 's', 'h', '{}',"
                    " 0, 'done')")
        con.execute("INSERT INTO explore_candidate(id, explore_run_id, grp, name) VALUES (1, 1, 'g', 'new')")
        new = {**{k: v for k, v in old.items() if k != "launch"}, "build": NEW}
        con.execute("INSERT INTO accepted_build(config_version_id, hash, spec, explore_run_id, candidate_id, kl,"
                    " top1_same, accepted_at) VALUES (?, ?, ?, 1, 1, 0, 1, 0)",
                    (vid, db.config_hash("alpha", new), json.dumps(new)))
        con.commit()
        monkeypatch.setattr(engines.External, "build", lambda self, cfg: NEW)
        sync.run(con, root, force=True, **QUIET)
        assert con.execute("SELECT is_current FROM config_version WHERE id = ?", (vid,)).fetchone()[0] == 1
        assert runner.run(con, root, "extra", "alpha", dry_run=True) is None   # nothing to rerun
        runner.run(con, root, "core", "alpha", auto_grade=False)
    finally:
        httpd.shutdown()
    runs = con.execute("SELECT config_version_id, engine_build FROM run ORDER BY id DESC LIMIT 2").fetchall()
    assert [(r[0], json.loads(r[1])["commit"]) for r in runs] == [(vid, NEW["commit"]), (vid, OLD["commit"])]
    views.with_yaml_support(con, root)
    built = dict(con.execute("SELECT DISTINCT engine_build, COUNT(*) FROM fact_answer WHERE config_version_id = ?"
                             " AND counts GROUP BY 1", (vid,)).fetchall())
    assert set(built) == {OLD["commit"], NEW["commit"]}
    row = con.execute("SELECT builds, out_of_date FROM leaderboard WHERE scope = 'core' AND config = 'alpha'").fetchone()
    assert tuple(row) == (2, 0)
    con.close()


def test_runs_from_before_the_column_show_their_versions_build(tmp_path):
    root, path = synced(tmp_path)
    con = migrations.migrated(path)
    assert con.execute("SELECT COUNT(*) FROM run WHERE engine_build IS NOT NULL").fetchone()[0] == 0
    have = dict(con.execute("SELECT r.run_id, r.engine_build FROM fact_run r"))
    info = dict(con.execute("SELECT r.id, ci.engine_build FROM run r LEFT JOIN config_version_info ci"
                            " ON ci.config_version_id = r.config_version_id"))
    assert have == info
    con.close()
