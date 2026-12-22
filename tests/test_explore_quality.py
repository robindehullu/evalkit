"""Whether a candidate's answers stay the reference's is a state of its own: `same`, `differs` or `not measured`. What
nobody measured does not pass as unchanged: such a candidate cannot win, push another out or be combined, unless its
option only moves data. Also what studies do on an engine that gives no distributions or cannot switch its cache off."""
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest
import yaml

from evalkit import explore, explore_plan, migrations, runner

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dashboard import machine  # noqa: E402

DIST = {"warmup": 0, "tokens": [1, 2], "ids": [[1, 2], [1, 2]], "logprobs": [[-0.1, -3.0], [-0.1, -3.0]]}
FAR = {**DIST, "logprobs": [[-3.0, -0.1], [-3.0, -0.1]]}


@pytest.fixture
def con(tmp_path):
    c = migrations.migrated(tmp_path / "e.sqlite")
    yield c
    c.close()


def study(con, cands, kinds=None):
    """A finished one-round study. cands: {name: (tok/s, greedy text or None, distribution or None)}; the first is the
    reference. kinds: {candidate: the kind of its option}, as a planned study stores them."""
    plan = {"g": [{"option": n, "kept": True, "levels": ["x"], "kind": k} for n, k in (kinds or {}).items()]}
    con.execute("INSERT INTO explore_run(id, study, study_hash, spec, rounds, started_at, status) VALUES (1, 's', 'h', ?, 1, 0, 'done')",
                (json.dumps({"plan": plan}),))
    for i, (name, (tps, text, dist)) in enumerate(cands.items(), 1):
        con.execute("INSERT INTO explore_candidate(id, explore_run_id, grp, name, axes, is_reference) VALUES (?, 1, 'g', ?, ?, ?)",
                    (i, name, json.dumps({} if i == 1 else {name: "x"}), int(i == 1)))
        add = lambda probe, **kw: con.execute(
            f"INSERT INTO explore_measure(candidate_id, round, probe, rep, status, {', '.join(kw)}) VALUES (?, 1, ?, 1, 'ok'"
            + ", ?" * len(kw) + ")", (i, probe, *kw.values()))
        add("load", load_s=1)
        add("decode:p" if text is not None else "first", gen_tps=tps, text=text)
        add("long" if text is not None else "decode:only-here-%d" % i, gen_tps=tps, text=text)
        if dist:
            add("dist", extra=json.dumps(dist))
        add("end", rss_mib=1000)
    con.commit()
    gs = explore.summary(con, 1)["groups"]["g"]
    return {r["name"]: r for r in gs["rows"]}, gs["pick"]


def test_a_candidate_nobody_compared_is_not_measured_and_cannot_win(con):
    rows, pick = study(con, {"ref": (100, None, None), "fast": (200, None, None)})
    assert rows["fast"]["quality"] == "not measured"
    assert pick["name"] == "ref"


def test_a_candidate_that_only_moves_data_can_win_unmeasured(con):
    rows, pick = study(con, {"ref": (100, None, None), "fast": (200, None, None)}, {"fast": "data"})
    assert rows["fast"]["quality"] == "not measured"
    assert pick["name"] == "fast"


def test_a_low_kl_is_the_same_quality_and_a_high_one_leaves_it_to_the_score(con):
    rows, pick = study(con, {"ref": (100, "a", DIST), "close": (200, "b", DIST), "far": (300, "a", FAR)})
    assert (rows["close"]["quality"], rows["far"]["quality"]) == ("same", "not measured")
    assert pick["name"] == "close"


def test_greedy_answers_decide_nothing(con):
    """One different token changes every word after it: equal answers are no evidence, nor are different ones."""
    rows, pick = study(con, {"ref": (100, "a", None), "equal": (150, "a", None), "other": (200, "b", None)})
    assert (rows["equal"]["quality"], rows["other"]["quality"]) == ("not measured", "not measured")
    assert pick["name"] == "ref"


def test_different_greedy_answers_mean_nothing_when_the_reference_varies_too(con):
    """A server that is not deterministic: its own answers change between rounds."""
    study(con, {"ref": (100, "a", None), "other": (200, "b", None)})
    for cid, text in ((1, "c"), (2, "b")):
        con.execute("INSERT INTO explore_measure(candidate_id, round, probe, rep, status, gen_tps, text) VALUES (?, 2, 'long', 1, 'ok', 100, ?)",
                    (cid, text))
    rows = {r["name"]: r for r in explore.summary(con, 1)["groups"]["g"]["rows"]}
    assert rows["other"]["quality"] == "not measured"


def test_an_unmeasured_candidate_pushes_nobody_out(con):
    study(con, {"ref": (100, None, None), "slow": (50, None, None), "fast": (200, None, None)})
    explore.eliminate(con, 1, 1)
    out = dict(con.execute("SELECT name, out_reason FROM explore_candidate"))
    assert not (out["slow"] or "").startswith("beaten by fast") and out["ref"] is None and out["fast"] is None


def test_the_report_says_what_was_not_measured_and_what_to_do(con, capsys):
    study(con, {"ref": (100, None, None), "fast": (200, None, None)})
    explore.report(con, "s")
    out = capsys.readouterr().out
    assert "quality not measured: fast" in out and "only move data" in out


# ---------- what an engine can do ----------

class Srv:
    """A server that answers every request and remembers the prompts."""
    base, pid, log, load_s = "http://127.0.0.1:9", None, None, 1.0

    def __init__(self, **can):
        self.engine = types.SimpleNamespace(
            buffers=lambda log: {}, common_reply=lambda r: r,
            tokenize=lambda cfg, texts, base=None: [[ord(c) for c in t] for t in texts],
            prefix_by_tokens=lambda cfg, text, n, base=None: text[:n], **can)
        self.prompts = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return None

    def chat(self, body, timeout):
        self.prompts.append(body["messages"][0]["content"])
        return {"choices": [{"message": {"content": "x"}}], "timings": {"prompt_n": 10, "predicted_per_second": 50.0}}


@pytest.fixture
def probe(con, tmp_path, monkeypatch):
    con.execute("INSERT INTO explore_run(id, study, study_hash, spec, started_at, status) VALUES (1, 's', 'h', '{}', 0, 'running')")
    con.execute("INSERT INTO explore_candidate(id, explore_run_id, grp, name) VALUES (1, 1, 'g', 'c')")
    con.commit()
    nothing = dict.fromkeys(("rss_mib", "rss_anon_mib", "rss_file_mib", "vram_mib", "ram_used_mib", "resident_mib"), 0)
    monkeypatch.setattr(explore, "snapshot", lambda srv, spec: {**nothing, "extra": {}})
    monkeypatch.setattr(explore, "long_text", lambda root: "text " * 2000)
    measured = []
    monkeypatch.setattr(explore, "measure_dist", lambda *a: measured.append(1))

    def run(**can):
        srv = Srv(**can)
        monkeypatch.setattr(runner, "Server", lambda *a, **k: srv)
        params = {**explore.PROBE, "cold": False, "reps": 1, "depths": [1000], "seed": 1, "speed_prompts": []}
        for rnd in (1, 2):
            assert explore.run_candidate(con, tmp_path, {"launch": {}, "engine": "llama-server"}, {}, 1, rnd, params, "c",
                                         lead=(1000,)) == "ok"
        con.execute("UPDATE explore_candidate SET spec=? WHERE id=1",
                    (json.dumps({"engine": "llama-server", "launch": {}}),))
        con.commit()
        cands = [{"group": "g", "name": "c", "cfg": {"engine": "llama-server"}, "recall": False}]
        # pass 2 asks the live server, not the stored engine name
        explore._pass2(con, tmp_path, 1, {"objective": {"prefill": {1000: 1}}}, cands, params)
        return srv.prompts, measured
    return run


def test_distributions_are_only_asked_of_an_engine_that_gives_them(probe):
    assert len(probe(distributions=True, cache_control=True)[1]) == 1


def test_an_engine_without_distributions_or_cache_switch_gets_a_prompt_it_never_saw(probe):
    prompts, measured = probe(distributions=False, cache_control=False)
    assert measured == []
    deep = [p for p in prompts if "what kind of document" in p]
    assert len(deep) == 2 and deep[0].splitlines()[0] != deep[1].splitlines()[0]


# ---------- changes and catalogues per engine ----------

def test_a_change_of_one_part_of_a_setting_keeps_the_rest():
    cfg = {"settings": {"drafter": {"type": "mtp", "max_tokens": 2}}}
    assert explore.apply_change(cfg, {"settings": {"drafter": {"max_tokens": 4}}})["settings"] == \
        {"drafter": {"type": "mtp", "max_tokens": 4}}
    assert explore.apply_change(cfg, {"settings": {"drafter": None}})["settings"] == {}


def test_a_change_the_config_already_has_changes_nothing():
    cfg = {"engine": "llama-server", "model": {"file": "m"}}
    assert explore.apply_change(cfg, {"settings": {"drafter": None}, "model": {"drafter": None}}) == cfg


LLAMA = {"name": "l", "engine": "llama-server", "build": "b", "model": {"file": "m"},
         "settings": {"drafter": {"type": "mtp", "max_tokens": 2}}}


def test_each_group_is_planned_with_the_options_of_its_engine(tmp_path, monkeypatch):
    from evalkit import engines
    other = type("Other", (engines.get("llama-server").__class__,), {"name": "other", "fit_tool": False})()
    monkeypatch.setitem(engines.ENGINES, "other", other)
    d = tmp_path / "explore" / "options"
    d.mkdir(parents=True)
    opt = lambda change: {"does": "d", "kind": "data", "levels": {"on": change}}
    (d / "llama-server.yaml").write_text(yaml.safe_dump({"options": {"a": opt({"add": ["--a"]}), "both": opt({"add": ["--l"]})}}))
    (d / "other.yaml").write_text(yaml.safe_dump({"options": {"b": opt({"env": {"B": 1}}), "both": opt({"add": ["--o"]})}}))
    cfgs = {"l": LLAMA, "o": {**LLAMA, "name": "o", "engine": "other"}}
    st = {"name": "s", "groups": {"gl": {"base": "l"}, "go": {"base": "o"}}, "consider": ["a", "b", "both"]}
    facts = {g: dict.fromkeys(explore_plan.FACTS) for g in st["groups"]}
    p = explore_plan.plan(st, cfgs, facts, tmp_path)
    names = {(c["group"], c["name"]): c["cfg"] for c in p["candidates"]}
    assert set(names) == {("gl", "reference"), ("gl", "a=on"), ("gl", "both=on"), ("go", "reference"), ("go", "b=on"), ("go", "both=on")}
    assert names[("gl", "both=on")]["args"] == ["--l"] and names[("go", "both=on")]["args"] == ["--o"]
    skipped = {(g, n["option"]): n["why"] for g, ns in p["notes"].items() for n in ns if not n["kept"]}
    assert set(skipped) == {("gl", "b"), ("go", "a")} and "other" in skipped[("go", "a")]
    assert explore.estimate_starts({**st, "rounds": 1}, cfgs, tmp_path) == 2 * (3 + explore.STAGE2_ESTIMATE)
    assert explore.spec_errors(tmp_path, {"s": {"description": "d", **st}}, cfgs) == []


def test_a_group_whose_memory_nobody_can_estimate_still_gets_a_plan_in_words():
    facts = {"g": {**dict.fromkeys(explore_plan.FACTS), "context": 4096}}
    assert "not estimated" in explore_plan.describe(facts, {"g": []})[0]


def test_the_dashboard_lists_the_servers_evalkit_started_whatever_they_are_called(tmp_path, monkeypatch):
    p = subprocess.Popen(["sleep", "31.5"], start_new_session=True)
    try:
        monkeypatch.setattr(runner, "server_groups", lambda datadir: {p.pid})
        assert any("sleep 31.5" in l for l in machine.evalkit_processes(tmp_path))
        monkeypatch.setattr(runner, "server_groups", lambda datadir: set())
        assert not any("sleep 31.5" in l for l in machine.evalkit_processes(tmp_path))
    finally:
        p.kill()
        p.wait()
