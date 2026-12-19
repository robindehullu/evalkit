"""Online priors (PLAN-explore-shorter.md, step 7): what an upstream source says about an option, a `prior:` entry in
the engine's catalogue that a person collected and reviewed. `evalkit lint` checks the format; the plan, the survey
and the report show each entry apart from the history priors, with whether the facts it was seen under hold here.
They decide nothing: the plan is the same with or without them."""
import datetime
import json

import pytest
import yaml

from evalkit import explore, explore_plan, migrations, specs
from test_explore_priors import CFGS, FACTS, OPTIONS, STUDY, past

PRIOR = {"source": "https://github.com/ggml-org/llama.cpp/discussions/1", "date": datetime.date(2026, 11, 2),
         "claim": "+12% decode with q8_0 KV when the model spills", "hardware": "RTX 4090 24 GB",
         "version": "b6500", "when": "spill_mib > 0", "confidence": "medium"}


def catalogue(**priors):
    opts = json.loads(json.dumps(OPTIONS))
    for name, entries in priors.items():
        opts[name]["prior"] = entries
    return {"options": opts}


def lint(cat):
    return explore_plan.check_catalogue(cat)


@pytest.fixture
def con(tmp_path):
    return migrations.migrated(tmp_path / "e.sqlite")


@pytest.fixture
def root(tmp_path):
    (tmp_path / "explore" / "options").mkdir(parents=True)
    (tmp_path / "explore" / "options" / "llama-server.yaml").write_text(
        yaml.safe_dump(catalogue(kv_q8=[PRIOR])))
    return tmp_path


# ---------- the format, checked by lint ----------

def test_a_reviewed_prior_passes_lint():
    assert lint(catalogue(kv_q8=[PRIOR])) == []
    bare = {k: PRIOR[k] for k in ("source", "date", "claim", "confidence")}
    assert lint(catalogue(kv_q8=[bare, {**bare, "date": "2026-10-01"}])) == []


def test_the_catalogue_file_reads_its_date_as_a_day(tmp_path):
    text = yaml.safe_dump(catalogue(kv_q8=[PRIOR]))
    assert "date: 2026-11-02" in text
    assert lint(yaml.safe_load(text)) == []


@pytest.mark.parametrize("change, says", [
    ({"source": "github.com/x"}, "does not match"),
    ({"confidence": "certain"}, "must be one of low, medium, high"),
    ({"date": "2.11.2026"}, "is not a day"),
    ({"date": 20261102}, "must be a day"),
    ({"date": datetime.date.today() + datetime.timedelta(days=2)}, "after today"),
    ({"when": "spill_gb > 0"}, "spill_gb"),
    ({"seen_on": "a 4090"}, "seen_on"),
])
def test_lint_names_what_is_wrong_with_a_prior(change, says):
    errs = lint(catalogue(kv_q8=[{**PRIOR, **change}]))
    assert len(errs) == 1 and "options.kv_q8.prior[0]" in errs[0] and says in errs[0], errs


@pytest.mark.parametrize("missing", ["source", "date", "claim", "confidence"])
def test_a_prior_needs_its_source_date_claim_and_confidence(missing):
    errs = lint(catalogue(kv_q8=[{k: v for k, v in PRIOR.items() if k != missing}]))
    assert errs and missing in errs[0], errs


def test_a_study_cannot_add_a_prior():
    study = {**STUDY, "description": "d", "options": {"kv_q8": {"prior": [PRIOR]}}}
    errs = specs.check_study(study, names=explore_plan.VARS, catalogue=catalogue(), configs=CFGS)
    assert any("options.kv_q8" in e and "prior" in e for e in errs), errs


# ---------- what they say about a plan ----------

def test_each_prior_says_whether_its_facts_hold_here():
    seen = [{**PRIOR, "when": "spill_mib > 0", "confidence": "low"},
            {**PRIOR, "when": "spill_mib == 0", "confidence": "high"},
            {**PRIOR, "when": "context > 4096", "confidence": "high"},
            {k: v for k, v in PRIOR.items() if k != "when"}]
    got = explore_plan.online_priors(catalogue(kv_q8=seen)["options"], STUDY, {**FACTS, "context": None})["kv_q8"]
    # those that hold first, then by confidence; a fact not known here is neither
    assert [(e["holds"], e["confidence"]) for e in got] == [(True, "medium"), (True, "low"), (False, "high"),
                                                            (None, "high")]
    assert got[0]["date"] == "2026-11-02"
    assert explore_plan.online_priors(catalogue()["options"], STUDY, FACTS) == {}


def test_priors_change_nothing_in_the_plan(root, tmp_path):
    with_priors = explore_plan.plan(STUDY, CFGS, {"a": FACTS}, root)
    (root / "explore" / "options" / "llama-server.yaml").write_text(yaml.safe_dump(catalogue()))
    without = explore_plan.plan(STUDY, CFGS, {"a": FACTS}, root)
    assert [c["name"] for c in with_priors["candidates"]] == [c["name"] for c in without["candidates"]]
    assert with_priors["notes"] == without["notes"]


def test_the_plan_in_words_shows_them_apart_from_the_history(con, root):
    run_id = past(con, {"reference": 100, "kv_q8=q8": 95}, study="earlier")
    pri = explore_plan.history_priors(con, STUDY, CFGS, {"a": FACTS}, root, ["RTX"])
    p = explore_plan.plan(STUDY, CFGS, {"a": FACTS}, root, pri)
    online = {"a": explore_plan.online_priors(p["options"]["a"], STUDY, FACTS)}
    lines = explore_plan.describe({"a": FACTS}, p["notes"], pri, online)
    kv = lines.index(next(x for x in lines if x.startswith("  + kv_q8")))
    assert lines[kv + 1].startswith(f"      earlier: run {run_id}")
    assert lines[kv + 2] == ("      upstream, medium confidence: +12% decode with q8_0 KV when the model spills"
                             " (RTX 4090 24 GB, b6500; https://github.com/ggml-org/llama.cpp/discussions/1,"
                             " 2026-11-02); seen where spill_mib > 0: holds here")
    assert sum("upstream" in x for x in lines) == 1


def test_the_report_shows_them_from_the_catalogue(con, root, capsys):
    now = past(con, {"reference": 100, "kv_q8=q8": 103}, study="s")
    spec = json.loads(con.execute("SELECT spec FROM explore_run WHERE id=?", (now,)).fetchone()[0])
    spec["plan"] = {"g": explore_plan.plan(STUDY, CFGS, {"a": FACTS}, root)["notes"]["a"]}
    con.execute("UPDATE explore_run SET spec=? WHERE id=?", (json.dumps(spec), now))
    con.commit()
    explore.report(con, "s", run_id=now, root=root)
    lines = capsys.readouterr().out.splitlines()
    kv = lines.index(next(x for x in lines if x.startswith("plan:   + kv_q8")))
    assert lines[kv + 1].startswith("plan:       upstream, medium confidence: +12% decode"), lines
    assert lines[kv + 1].endswith("holds here")


def test_the_report_shows_them_for_every_group(con, root, capsys):
    now = past(con, {"reference": 100, "kv_q8=q8": 103}, study="s")
    for cid, name, axes, ref, spec in con.execute(
            "SELECT id, name, axes, is_reference, spec FROM explore_candidate WHERE explore_run_id=?", (now,)).fetchall():
        new = con.execute("INSERT INTO explore_candidate(explore_run_id, grp, name, axes, is_reference, stage, spec)"
                          " VALUES (?, 'h', ?, ?, ?, 1, ?)", (now, name, axes, ref, spec)).lastrowid
        con.execute("INSERT INTO explore_measure(candidate_id, round, probe, rep, status, gen_tps) SELECT ?, round,"
                    " probe, rep, status, gen_tps FROM explore_measure WHERE candidate_id=?", (new, cid))
    spec = json.loads(con.execute("SELECT spec FROM explore_run WHERE id=?", (now,)).fetchone()[0])
    notes = explore_plan.plan(STUDY, CFGS, {"a": FACTS}, root)["notes"]["a"]
    spec.update(facts={"g": FACTS, "h": FACTS}, plan={"g": notes, "h": notes})
    con.execute("UPDATE explore_run SET spec=? WHERE id=?", (json.dumps(spec), now))
    con.commit()
    explore.report(con, "s", run_id=now, root=root)
    assert sum("upstream, medium confidence" in x for x in capsys.readouterr().out.splitlines()) == 2
