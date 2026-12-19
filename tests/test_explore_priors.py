"""History priors (PLAN-explore-shorter.md, step 6): what an option did in earlier planned studies on this machine,
matched by engine, GPU, spill, the option's condition and the size facts it reads. A prior orders a plan and explains
it; it never skips an option and never stands in for a measurement."""
import json

import pytest
import yaml

from evalkit import configs, explore, explore_plan, migrations, runner

FACTS = {"gpu_total_mib": 24000, "gpu_other_mib": 0, "gpu_servers_ignored_mib": 0, "gpu_usable_mib": 20000,
         "gpu_need_mib": 22000, "spill_mib": 2000, "spill_raw_mib": 2000, "experts_mib": 3000, "kv_mib": 4000,
         "kv_q8_saving_mib": 2000, "context": 8192, "kv_mib_per_token": 0.5, "has_table": False, "table_mib": 0,
         "mmproj_mib": 0, "mmproj_on_gpu": False, "has_drafter": True, "ram_total_mib": 64000,
         "ram_available_mib": 40000, "estimate": {}, "architecture": "qwen4exp"}
OPTIONS = {
    "kv_q8": {"does": "d", "kind": "numerics", "when": "spill_mib > 0", "levels": {"q8": {"settings": {"kv": "q8_0"}}}},
    "drafter_type": {"does": "d", "kind": "numerics", "when": "has_drafter",
                     "levels": {"none": {"settings": {"drafter": None}}}},
    "cache": {"does": "d", "kind": "data", "when": "spill_mib > 0", "sizes": ["spill_mib"], "round_to": 512,
              "name": "c{value}", "change": {"set": {"--moe-cache-mib": "{value}"}}},
    "ram_sized": {"does": "d", "kind": "data", "when": "True", "sizes": ["ram_available_mib / 4"], "round_to": 1024,
                  "name": "r{value}", "change": {"set": {"--x": "{value}"}}},
}
CFGS = {"base": {"name": "base", "engine": "llama-server", "build": "/x/llama-server", "model": {"file": "/x/m.gguf"},
                 "settings": {"context": 8192, "drafter": {"type": "mtp"}}}}
STUDY = {"name": "s", "groups": {"a": {"base": "base"}}, "consider": list(OPTIONS)}


@pytest.fixture
def con(tmp_path):
    return migrations.migrated(tmp_path / "e.sqlite")


@pytest.fixture
def root(tmp_path):
    (tmp_path / "explore" / "options").mkdir(parents=True)
    (tmp_path / "explore" / "options" / "llama-server.yaml").write_text(yaml.safe_dump({"options": OPTIONS}))
    return tmp_path


def past(con, rows, facts=None, gpu="RTX", engine="llama-server", study="old", started=0.0):
    """An earlier planned run of one group `g`: rows {name: decode tok/s}, `reference` first, every other one a
    single option `option=level`, one complete round each."""
    env = con.execute("INSERT INTO environment(hash, spec, created_at) VALUES (?, ?, 0)",
                      (f"h{gpu}{started}{engine}{len(rows)}", json.dumps({"gpus": [{"name": gpu}]}))).lastrowid
    spec = {"consider": "all", "facts": {"g": {**FACTS, **(facts or {})}}}
    run_id = con.execute("INSERT INTO explore_run(study, study_hash, spec, rounds, started_at, status, environment_id)"
                         " VALUES (?, 'h', ?, 1, ?, 'done', ?)", (study, json.dumps(spec), started, env)).lastrowid
    for name, tps in rows.items():
        ref = name == "reference"
        axes = {} if ref else dict([name.split("=")])
        cid = con.execute(
            "INSERT INTO explore_candidate(explore_run_id, grp, name, axes, is_reference, stage, spec)"
            " VALUES (?, 'g', ?, ?, ?, 1, ?)", (run_id, name, json.dumps(axes), int(ref),
                                                json.dumps({"engine": engine, "build": {"commit": "abcdef0123456789"}}))
        ).lastrowid
        for probe in ("decode:a", "long", "end"):
            con.execute("INSERT INTO explore_measure(candidate_id, round, probe, rep, status, gen_tps)"
                        " VALUES (?, 1, ?, 1, 'ok', ?)", (cid, probe, None if probe == "end" else tps))
    con.commit()
    return run_id


def priors(con, root, facts=None, gpus=("RTX",), study=STUDY):
    return explore_plan.history_priors(con, study, CFGS, {"a": {**FACTS, **(facts or {})}}, root, list(gpus))["a"]


def test_an_option_measured_in_a_matching_study_is_a_prior(con, root):
    run_id = past(con, {"reference": 100, "kv_q8=q8": 105, "drafter_type=none": 82}, study="earlier")
    p = priors(con, root, facts={"spill_mib": 2500})
    (kv,) = p["kv_q8"]
    assert kv["run"] == run_id and kv["study"] == "earlier" and kv["level"] == "q8"
    assert kv["effect"] == pytest.approx(1.05)
    assert kv["quality"] == explore.NOT_MEASURED and kv["build"] == "abcdef012345"
    assert kv["same_architecture"] is True
    assert p["drafter_type"][0]["effect"] == pytest.approx(0.82)


def test_the_effect_is_read_on_this_studys_objective(con, root):
    past(con, {"reference": 100, "kv_q8=q8": 105})
    study = {**STUDY, "objective": {"decode": 1.0, "prefill": {16384: 0.5}}}
    (kv,) = priors(con, root, study=study)["kv_q8"]
    assert kv["effect"] is None   # the earlier run measured no prefill at 16384: no number to stand in for it


def test_a_study_on_another_gpu_or_engine_is_no_prior(con, root):
    past(con, {"reference": 100, "kv_q8=q8": 105}, gpu="other")
    past(con, {"reference": 100, "kv_q8=q8": 105}, engine="strata", started=1)
    assert priors(con, root) == {}
    assert priors(con, root, gpus=()) == {}


def test_whether_the_model_spills_must_be_the_same_for_every_option(con, root):
    """drafter_type reads no fact, yet a drafter's loss where nothing spills says nothing where 3.9 GiB spill (run
    10)."""
    past(con, {"reference": 100, "drafter_type=none": 82}, facts={"spill_mib": 0, "spill_raw_mib": -500})
    assert priors(con, root) == {}
    assert priors(con, root, facts={"spill_mib": 0})["drafter_type"]


def test_an_engine_that_cannot_tell_whether_the_model_spills_has_no_priors(con, root):
    """Strata and QEngine have no memory estimate: an IQ4_XS run would otherwise be evidence for Q4_K_XL."""
    unknown = {k: None for k in ("gpu_usable_mib", "gpu_need_mib", "spill_mib", "spill_raw_mib", "experts_mib",
                                 "kv_mib", "kv_q8_saving_mib", "kv_mib_per_token", "has_table", "table_mib")}
    past(con, {"reference": 100, "drafter_type=none": 82}, facts=unknown)
    assert priors(con, root, facts=unknown) == {}


def test_the_options_condition_must_give_the_same_answer(con, root):
    past(con, {"reference": 100, "drafter_type=none": 82}, facts={"has_drafter": False})
    assert priors(con, root) == {}


def test_a_size_fact_the_option_reads_must_be_within_a_factor_of_two(con, root):
    past(con, {"reference": 100, "cache=c1024": 110}, facts={"spill_mib": 900})
    assert priors(con, root, facts={"spill_mib": 2500}) == {}      # 2.8x
    assert priors(con, root, facts={"spill_mib": 1800})["cache"]   # 2.0x


def test_facts_of_the_moment_take_no_part(con, root):
    past(con, {"reference": 100, "ram_sized=r9216": 101}, facts={"ram_available_mib": 5000, "gpu_other_mib": 3000})
    assert priors(con, root, facts={"ram_available_mib": 40000})["ram_sized"]


def test_the_same_architecture_comes_first_then_the_newest(con, root):
    old = past(con, {"reference": 100, "kv_q8=q8": 105}, started=1)
    other = past(con, {"reference": 100, "kv_q8=q8": 95}, facts={"architecture": "gemma4"}, started=3)
    new = past(con, {"reference": 100, "kv_q8=q8": 104}, started=2)
    assert [e["run"] for e in priors(con, root)["kv_q8"]] == [new, old, other]


def test_a_run_of_the_same_study_is_history_but_not_the_run_itself(con, root):
    run_id = past(con, {"reference": 100, "kv_q8=q8": 105})
    assert explore_plan.history_priors(con, STUDY, CFGS, {"a": FACTS}, root, ["RTX"], exclude=run_id) == {"a": {}}


def test_priors_order_the_plan_and_skip_nothing(con, root):
    past(con, {"reference": 100, "kv_q8=q8": 80, "drafter_type=none": 110})
    study = {**STUDY, "consider": ["kv_q8", "cache", "drafter_type"]}
    pri = explore_plan.history_priors(con, study, CFGS, {"a": FACTS}, root, ["RTX"])
    plain = explore_plan.plan(study, CFGS, {"a": FACTS}, root)
    ordered = explore_plan.plan(study, CFGS, {"a": FACTS}, root, pri)
    names = lambda p: [c["name"] for c in p["candidates"]]
    assert names(plain) == ["reference", "kv_q8=q8", "cache=c2048", "drafter_type=none"]
    # the option that helped before first, one without history next, the earlier loser last: every one still runs
    assert names(ordered) == ["reference", "drafter_type=none", "cache=c2048", "kv_q8=q8"]


def test_the_plan_in_words_shows_what_each_option_did_before(con, root):
    run_id = past(con, {"reference": 100, "kv_q8=q8": 95}, study="earlier")
    pri = explore_plan.history_priors(con, STUDY, CFGS, {"a": FACTS}, root, ["RTX"])
    p = explore_plan.plan(STUDY, CFGS, {"a": FACTS}, root, pri)
    text = "\n".join(explore_plan.describe({"a": FACTS}, p["notes"], pri))
    assert f"run {run_id} (earlier g," in text and "q8 -5.0%" in text and "not measured" in text
    assert "drafter_type" in text and "no earlier study" not in text


# ---------- stored with the run ----------

@pytest.fixture
def planned_queue(queue_root, monkeypatch):
    rq = queue_root
    (rq.ROOT / "explore" / "options").mkdir(parents=True)
    (rq.ROOT / "explore" / "options" / "llama-server.yaml").write_text(yaml.safe_dump({"options": OPTIONS}))
    (rq.ROOT / "configs" / "drafted.yaml").write_text(yaml.safe_dump(
        {k: v for k, v in CFGS["base"].items() if k != "name"}))
    (rq.ROOT / "explore" / "plan.yaml").write_text(yaml.safe_dump(
        {"description": "a planned study", "groups": {"a": {"base": "drafted"}}, "consider": list(OPTIONS),
         "rounds": 1}))
    monkeypatch.setattr(runner, "stop_kept", lambda datadir: None)
    monkeypatch.setattr(explore_plan, "survey", lambda study, cfgs, root: {"a": dict(FACTS)})
    monkeypatch.setattr(configs, "environment", lambda: {"gpus": [{"name": "RTX"}]})
    monkeypatch.setattr(explore, "_register", lambda *a, **k: {})
    return rq


class Started(Exception):
    pass


def test_a_run_stores_its_priors_and_a_resumed_run_keeps_them(planned_queue, monkeypatch, capsys):
    rq = planned_queue
    ran = []

    def stage(con, root, run_id, study, cands, *a, **k):
        ran.append([c["name"] for c in cands])
        raise Started
    monkeypatch.setattr(explore, "_run_stage", stage)
    con = migrations.db.connect(rq.db_file())
    first = past(con, {"reference": 100, "drafter_type=none": 110})
    with pytest.raises(Started):
        explore.run(con, rq.ROOT, "plan")
    spec = json.loads(con.execute("SELECT spec FROM explore_run WHERE study = 'plan'").fetchone()["spec"])
    assert [e["run"] for e in spec["priors"]["a"]["drafter_type"]] == [first]
    assert ran[0][:2] == ["reference", "drafter_type=none"]
    assert f"run {first}" in capsys.readouterr().out

    past(con, {"reference": 100, "kv_q8=q8": 150, "drafter_type=none": 50}, started=5)   # later history
    with pytest.raises(Started):
        explore.run(con, rq.ROOT, "plan")
    again = json.loads(con.execute("SELECT spec FROM explore_run WHERE study = 'plan'").fetchone()["spec"])
    assert again["priors"] == spec["priors"] and ran[1] == ran[0]


def test_a_dry_run_shows_the_priors_and_writes_nothing(planned_queue, monkeypatch, capsys):
    rq = planned_queue
    con = migrations.db.connect(rq.db_file())
    first = past(con, {"reference": 100, "drafter_type=none": 110})
    assert explore.run(con, rq.ROOT, "plan", dry_run=True, survey=True) is None
    assert f"run {first}" in capsys.readouterr().out
    assert con.execute("SELECT COUNT(*) FROM explore_run WHERE study = 'plan'").fetchone()[0] == 0


def test_the_report_shows_each_prior_beside_the_effect_measured(con, root, capsys):
    first = past(con, {"reference": 100, "kv_q8=q8": 105}, study="earlier")
    pri = explore_plan.history_priors(con, STUDY, CFGS, {"a": FACTS}, root, ["RTX"])
    now = past(con, {"reference": 100, "kv_q8=q8": 103}, study="s", started=9)
    spec = json.loads(con.execute("SELECT spec FROM explore_run WHERE id=?", (now,)).fetchone()[0])
    spec["priors"] = {"g": pri["a"]}
    con.execute("UPDATE explore_run SET spec=? WHERE id=?", (json.dumps(spec), now))
    con.commit()
    explore.report(con, "s", run_id=now)
    out = capsys.readouterr().out
    assert any(f"kv_q8=q8: +3.0% here; earlier: run {first} (earlier g," in line and "+5.0%" in line
               for line in out.splitlines()), out
