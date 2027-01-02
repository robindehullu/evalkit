"""A study's quality verdict from scores on a fixed text (evalkit/scoring.py), the free checks on its answers, the
long-context recall task, the order in which candidates are scored, the objective, the limits, group axes and the
anchor. Temporary databases with made-up scores; no model and no server."""
import json

import pytest
import yaml

from conftest import new_db
from evalkit import explore, runner, scoring, server_args

SPEC = {"engine": "llama-server", "build": "b", "model": {"file": "m"}, "settings": {"context": 131072}}
KV8 = {**SPEC, "settings": {**SPEC["settings"], "kv": "q8_0"}}
TEXT = type("Text", (), {"version": "v1", "hash": "t"})()   # what score_text gives: its version and hash


def score(lp, text_hash="t", ids_hash="i") -> dict:
    """The stored form of a score with these log p, one segment."""
    return scoring.Score("v1", text_hash, ids_hash, (scoring.Scores(
        "seg", 32, tuple(lp), tuple(((1, x), (2, x - 1)) for x in lp)),)).extra()


SURE = [-1.0] * 200
WORSE = [-1.3] * 200                                                  # a clear, constant loss: margin 0
NOISY = [-1.0 + (0.5 if (i // 20) % 2 else -0.5) for i in range(200)]   # no mean loss, a wide margin


@pytest.fixture
def con(tmp_path):
    c = new_db(tmp_path / "e.sqlite")
    yield c
    c.close()


class Run:
    """One exploration run's rows, as a study stores them: one complete round per candidate."""

    def __init__(self, con, spec=None):
        self.con, self.ids = con, {}
        self.run_id = con.execute("INSERT INTO explore_run(study, study_hash, spec, rounds, started_at, status)"
                                  " VALUES ('s', 'h', ?, 1, 0, 'running')", (json.dumps(spec or {}),)).lastrowid

    def add(self, name, tps=100.0, ram=10_000, ref=False, axes=None, spec=SPEC, group="g", text="an answer",
            gen_tokens=100, prefill=None, recall=None, setup=None):
        cid = self.con.execute(
            "INSERT INTO explore_candidate(explore_run_id, grp, name, axes, is_reference, hash, spec)"
            " VALUES (?,?,?,?,?,?,?)", (self.run_id, group, name, json.dumps(axes if axes is not None else
                                        ({} if ref else {name: "on"})), int(ref), setup or f"{group}/{name}",
                                        json.dumps(spec))).lastrowid
        self.ids[(group, name)] = cid
        m = lambda probe, **kw: self.measure(cid, probe, **kw)
        m("load", load_s=1.0)
        m("decode:p", gen_tps=tps, text=text, gen_tokens=gen_tokens)
        m("long", gen_tps=tps, text=text, gen_tokens=gen_tokens)
        for depth, tps_ in (prefill or {}).items():
            m(f"prefill:{depth}", prompt_tps=tps_, gen_tps=tps, prompt_tokens=depth)
        m("end", rss_mib=ram)
        if recall is not None:
            m("recall", extra=json.dumps({"task": "t", "score": float(recall), "passed": recall == 1, "details": {}}))
        return cid

    def measure(self, cid, probe, rnd=1, status="ok", **cols):
        keys = ["candidate_id", "round", "probe", "rep", "status", *cols]
        self.con.execute(f"INSERT INTO explore_measure({','.join(keys)}) VALUES ({','.join('?' * len(keys))})",
                         [cid, rnd, probe, 1, status, *cols.values()])
        self.con.commit()

    def score(self, name, lp, group="g", **kw):
        self.measure(self.ids[(group, name)], "score", rnd=0, prompt_tokens=len(lp), extra=json.dumps(score(lp, **kw)))

    def summary(self):
        return explore.summary(self.con, self.run_id)

    def rows(self, group="g"):
        return {r["name"]: r for r in self.summary()["groups"][group]["rows"]}


@pytest.fixture
def run(con):
    return Run(con)


# ---------- the verdict ----------

def test_a_score_equal_to_the_references_holds(run):
    run.add("ref", ref=True)
    run.add("c", 150)
    run.score("ref", SURE)
    run.score("c", SURE)
    r = run.rows()["c"]
    assert r["quality"] == "holds" and r["score"]["difference"] == 0 and r["score"]["margin"] == 0
    assert run.summary()["groups"]["g"]["pick"]["name"] == "c"


def test_a_clear_loss_differs_and_cannot_win(run):
    run.add("ref", ref=True)
    run.add("c", 150)
    run.score("ref", SURE)
    run.score("c", WORSE)
    assert run.rows()["c"]["quality"] == "differs"
    assert run.summary()["groups"]["g"]["pick"]["name"] == "ref"


def test_a_margin_too_wide_to_rule_out_loss_max_is_not_measured(run):
    run.add("ref", ref=True)
    run.add("c", 150)
    run.score("ref", SURE)
    run.score("c", NOISY)
    r = run.rows()["c"]
    assert r["quality"] == "not measured" and "cannot be ruled out" in r["quality_why"] and not r["pending"]


def test_scores_of_other_token_ids_or_texts_do_not_compare(run):
    run.add("ref", ref=True)
    run.add("tok", 150)
    run.add("txt", 150)
    run.score("ref", SURE)
    run.score("tok", SURE, ids_hash="other")
    run.score("txt", SURE, text_hash="other")
    rows = run.rows()
    for n in ("tok", "txt"):
        assert rows[n]["quality"] == "not measured" and "not comparable" in rows[n]["quality_why"]


def test_a_candidate_without_a_score_is_pending_when_its_engine_scores(run):
    run.add("ref", ref=True)
    run.add("c", 150)
    r = run.rows()["c"]
    assert r["quality"] == "not measured" and r["pending"]


def test_a_low_kl_is_the_same_quality_without_a_score(run):
    dist = {"warmup": 0, "tokens": [1], "ids": [[1, 2]], "logprobs": [[-0.1, -3.0]]}
    run.add("ref", ref=True)
    run.add("c", 150)
    for n in ("ref", "c"):
        run.measure(run.ids[("g", n)], "dist", extra=json.dumps(dist))
    assert run.rows()["c"]["quality"] == "same"


def test_the_score_of_a_setup_counts_from_another_run_or_study(con):
    old = Run(con)
    old.add("ref", ref=True, setup="shared")
    old.score("ref", SURE)
    new = Run(con)
    new.add("ref", ref=True, setup="shared")
    new.add("c", 150)
    new.score("c", SURE)
    assert new.rows()["c"]["quality"] == "holds"


# ---------- free checks on the answers ----------

@pytest.mark.parametrize("answer, tokens, why", [
    ("", 10, "is empty"),
    ("abcdefghij" * 100, 100, "repeats itself in a loop"),
    ("an answer", 1024, "reaches its max_tokens"),
])
def test_an_answer_the_reference_never_gives_differs_without_a_score(run, answer, tokens, why):
    run.add("ref", ref=True, gen_tokens=100)
    run.add("c", 150, text=answer, gen_tokens=tokens)
    r = run.rows()["c"]
    assert r["quality"] == "differs" and why in r["quality_why"]


def test_reaching_max_tokens_says_nothing_when_the_reference_runs_long_too(run):
    run.add("ref", ref=True, gen_tokens=900)
    run.add("c", 150, gen_tokens=1024)
    assert run.rows()["c"]["answer_issues"] == []


def test_an_answer_cut_while_thinking_is_not_empty():
    ms = [{"probe": "long", "rep": 1, "status": "ok", "text": "thinking...\n</think>\n", "gen_tokens": 4096}]
    x = explore.answer_checks(ms, explore.PROBE)[("long", 1)]
    assert x["max_tokens"] and not x["empty"]


# ---------- the long-context recall task ----------

def test_a_kv_context_or_position_change_needs_the_recall_task():
    assert explore.changes_positions(KV8, SPEC)
    assert explore.changes_positions({**SPEC, "settings": {"context": 65536}}, SPEC)
    assert explore.changes_positions({**SPEC, "args": ["--rope-freq-scale", "0.5"]}, SPEC)
    assert not explore.changes_positions({**SPEC, "args": ["-t", "8"]}, SPEC)


VLLM = {"engine": "vllm", "settings": {"context": 65536}}


@pytest.mark.parametrize("setup, plain, moved", [
    (SPEC, ["-t", "8"], ["-t", "8", "--rope-freq-scale", "0.5"]),
    (SPEC, ["-t", "8"], ["-t", "8", "--kv-offload-dir", "/dev/shm"]),
    (VLLM, ["--reasoning-parser", "qwen3", "--enable-x"],
     ["--reasoning-parser", "qwen3", "--enable-x", "--hf-overrides.rope_parameters.factor", "2"]),
])
def test_a_stored_setup_says_who_needs_the_recall_task(run, setup, plain, moved):
    """The database keeps a setup's arguments as pairs (server_args.normal), not as a config writes them."""
    def stored(args):
        return {**setup, "args": server_args.normal(args)}
    run.add("ref", ref=True, spec=stored(plain))
    run.add("same", 150, spec=stored(plain))
    run.add("moved", 150, spec=stored(moved))
    rows = run.rows()
    assert not rows["same"]["recall_needed"]
    assert rows["moved"]["recall_needed"]


def test_failing_the_recall_task_the_reference_passes_differs(run):
    run.add("ref", ref=True, recall=True)
    run.add("kv", 150, spec=KV8, recall=False)
    run.score("ref", SURE)
    run.score("kv", SURE)
    r = run.rows()["kv"]
    assert r["recall_needed"] and r["quality"] == "differs" and "recall" in r["quality_why"]


@pytest.mark.parametrize("ref, kv, quality, why", [
    (5 / 6, 0, "differs", "0%"),              # the reference fails the task too, but is far better at it
    (5 / 6, 4 / 6, "differs", "67%"),
    (5 / 6, 5 / 6, "holds", "no loss"),
    (4 / 6, 5 / 6, "holds", "no loss"),
    (0, 0, "not measured", "recall"),         # nothing can score lower than this reference: the task shows nothing
    (0, 1, "holds", "no loss"),
    (None, 5 / 6, "differs", "recall"),       # nothing to compare with: only a pass clears the candidate
    (None, 1, "holds", "no loss"),
])
def test_a_recall_score_is_judged_against_the_references_score(run, ref, kv, quality, why):
    run.add("ref", ref=True, recall=ref)
    run.add("kv", 150, spec=KV8, recall=kv)
    run.score("ref", SURE)
    run.score("kv", SURE)
    r = run.rows()["kv"]
    assert (r["quality"], why in r["quality_why"]) == (quality, True), r["quality_why"]


def test_a_low_recall_score_counts_before_an_equal_kl(run):
    """A KL of zero on short text says nothing about the far end of the context."""
    dist = json.dumps({"tokens": list(range(40)), "ids": [[1, 2]] * 40, "logprobs": [[-0.1, -3.0]] * 40})
    for name, kw in (("ref", {"ref": True, "recall": 5 / 6}), ("kv", {"spec": KV8, "recall": 0})):
        run.measure(run.add(name, **kw), "dist", extra=dist)
    r = run.rows()["kv"]
    assert r["kl"]["kl"] == 0 and r["quality"] == "differs"


def test_a_kv_change_holds_only_once_it_passed_the_recall_task(run):
    run.add("ref", ref=True, recall=True)
    run.add("unknown", 150, spec=KV8)
    run.add("passed", 150, spec=KV8, recall=True, setup="g/passed")
    run.score("ref", SURE)
    run.score("unknown", SURE)
    run.score("passed", SURE)
    rows = run.rows()
    assert rows["unknown"]["quality"] == "not measured" and "recall" in rows["unknown"]["quality_why"]
    assert rows["passed"]["quality"] == "holds"


def test_the_recall_task_runs_in_pass_2_not_in_pass_1(con, tmp_path, monkeypatch):
    con.execute("INSERT INTO explore_run(id, study, study_hash, spec, started_at, status) VALUES (1, 's', 'h', '{}', 0, 'running')")
    con.execute("INSERT INTO explore_candidate(id, explore_run_id, grp, name, spec) VALUES (1, 1, 'g', 'c', ?)",
                ('{"engine": "llama-server"}',))
    con.commit()
    order = []

    class Srv:
        base, pid, log, load_s = "http://127.0.0.1:9", None, None, 1.0
        engine = type("E", (), {"buffers": staticmethod(lambda log: {}), "common_reply": staticmethod(lambda r: r),
                                "distributions": False, "cache_control": True,
                                "tokenize": staticmethod(lambda cfg, texts, base=None: [[ord(c) for c in t] for t in texts]),
                                "prefix_by_tokens": staticmethod(lambda cfg, text, n, base=None: text[:n])})()
        __enter__ = lambda self: self
        __exit__ = lambda self, *a: None

        def chat(self, body, timeout):
            return {"choices": [{"message": {"content": "x"}}], "timings": {}}
    monkeypatch.setattr(runner, "Server", lambda *a, **k: Srv())
    nothing = dict.fromkeys(("rss_mib", "rss_anon_mib", "rss_file_mib", "vram_mib", "ram_used_mib", "resident_mib"), 0)
    monkeypatch.setattr(explore, "snapshot", lambda srv, spec: order.append("snapshot") or {**nothing, "extra": {}})
    monkeypatch.setattr(explore, "measure_recall", lambda pr, srv, spec, root: order.append("recall") or pr.store(
        {"probe": "recall", "rep": 1, "status": "ok", "extra": {"score": 1.0, "passed": True}}))
    params = {**explore.PROBE, "cold": False, "reps": 1, "depths": [], "speed_prompts": []}
    for rnd in (1, 2):
        assert explore.run_candidate(con, tmp_path, {"launch": {}}, {}, 1, rnd, params, "c") == "ok"
    assert "recall" not in order
    cands = [{"group": "g", "name": "c", "cfg": {"engine": "llama-server"}, "recall": True}]
    assert explore._pass2(con, tmp_path, 1, {}, cands, params) == "done"
    assert order[-1] == "recall"


# ---------- the order of scoring ----------

@pytest.fixture
def stage(run, tmp_path, monkeypatch):
    """Run the scoring stage with a fake scorer: `lps` gives the log p of each setup it scores."""
    def go(lps, study=None):
        scored = []
        names = {cid: n for (g, n), cid in run.ids.items()}

        def score_one(con, root, cid, spec, cfg, text, params):
            scored.append(names[cid])
            run.measure(cid, "score", rnd=0, prompt_tokens=200, extra=json.dumps(score(lps[names[cid]])))
            return True
        monkeypatch.setattr(explore, "score_one", score_one)
        monkeypatch.setattr(explore, "score_text", lambda params, root: TEXT)
        cands = [{"group": g, "name": n, "cfg": SPEC} for g, n in run.ids]
        assert explore._score_stage(run.con, tmp_path, run.run_id, study or {}, cands, explore.PROBE) == "done"
        return scored
    return go


def test_scoring_stops_at_the_first_candidate_that_holds(run, stage):
    run.add("ref", ref=True)
    run.add("best", 150)
    run.add("second", 130)
    assert stage({"ref": SURE, "best": SURE, "second": SURE}) == ["ref", "best"]
    assert run.summary()["groups"]["g"]["pick"]["name"] == "best"


def test_a_candidate_that_differs_hands_the_turn_to_the_next(run, stage):
    run.add("ref", ref=True)
    run.add("best", 150)
    run.add("second", 130)
    run.add("slower", 50)
    assert stage({"ref": SURE, "best": WORSE, "second": SURE}) == ["ref", "best", "second"]
    assert run.summary()["groups"]["g"]["pick"]["name"] == "second"


def test_a_failed_combination_gets_its_single_options_scored(run, stage):
    run.add("ref", ref=True)
    run.add("both", 200, axes={"a": "x", "b": "y"})
    run.add("a=x", 90, axes={"a": "x"})
    run.add("b=y", 80, axes={"b": "y"})
    scored = stage({"ref": SURE, "both": WORSE, "a=x": SURE, "b=y": WORSE})
    assert scored[:2] == ["ref", "both"] and set(scored[2:]) == {"a=x", "b=y"}
    rows = run.rows()
    assert (rows["a=x"]["quality"], rows["b=y"]["quality"]) == ("holds", "differs")


def test_nothing_ranked_below_the_reference_is_scored(run, stage):
    run.add("ref", 100, ref=True)
    run.add("slow", 50)
    assert stage({}) == []


def test_a_reference_with_a_stored_score_starts_nothing(run, stage):
    run.add("ref", ref=True)
    run.add("c", 150)
    run.score("ref", SURE)
    assert stage({"ref": SURE, "c": SURE}) == ["c"]


def test_a_run_started_with_new_scores_again(con, tmp_path, monkeypatch):
    old = Run(con)
    old.add("ref", ref=True, setup="shared")
    old.add("c", 150, setup="c")
    old.score("ref", SURE)
    old.score("c", SURE)
    new = Run(con, {"score_fresh": True})
    new.add("ref", ref=True, setup="shared")
    new.add("c", 150, setup="c")
    assert new.rows()["c"]["pending"]
    scored = []
    names = {cid: n for (g, n), cid in new.ids.items()}

    def score_one(con_, root, cid, spec, cfg, text, params):
        scored.append(names[cid])
        new.measure(cid, "score", rnd=0, prompt_tokens=200, extra=json.dumps(score(SURE)))
        return True
    monkeypatch.setattr(explore, "score_one", score_one)
    monkeypatch.setattr(explore, "score_text", lambda params, root: TEXT)
    explore._score_stage(con, tmp_path, new.run_id, {}, [{"group": "g", "name": n, "cfg": SPEC} for n in ("ref", "c")],
                         explore.PROBE)
    assert scored == ["ref", "c"]


def test_a_candidate_with_a_low_kl_needs_no_score(run, stage):
    dist = {"warmup": 0, "tokens": [1], "ids": [[1, 2]], "logprobs": [[-0.1, -3.0]]}
    run.add("ref", ref=True)
    run.add("c", 150)
    for n in ("ref", "c"):
        run.measure(run.ids[("g", n)], "dist", extra=json.dumps(dist))
    assert stage({}) == []


def test_with_an_anchor_every_pick_is_scored_and_compared(con, tmp_path, monkeypatch):
    run = Run(con, {"anchor": "a"})
    run.add("ref", 100, ref=True, group="a", setup="a-ref")
    run.add("ref", 200, ref=True, group="b", setup="b-ref", ram=20_000)
    scored = []
    names = {cid: f"{g}/{n}" for (g, n), cid in run.ids.items()}

    def score_one(con_, root, cid, spec, cfg, text, params):
        scored.append(names[cid])
        run.measure(cid, "score", rnd=0, prompt_tokens=200,
                    extra=json.dumps(score(SURE if names[cid] == "a/ref" else WORSE)))
        return True
    monkeypatch.setattr(explore, "score_one", score_one)
    monkeypatch.setattr(explore, "score_text", lambda params, root: TEXT)
    cands = [{"group": g, "name": n, "cfg": SPEC} for g, n in run.ids]
    explore._score_stage(con, tmp_path, run.run_id, {"anchor": "a"}, cands, explore.PROBE)
    assert sorted(scored) == ["a/ref", "b/ref"]
    b = run.summary()["anchor"]["groups"]["b"]
    assert b["score"]["difference"] == pytest.approx(0.3) and b["speed_ratio"] == 2 and b["same_weights"] is False


# ---------- the objective and the limits ----------

def test_without_an_objective_the_fastest_decoder_wins_and_with_one_the_weighted_speeds(con):
    dist = {"warmup": 0, "tokens": [1], "ids": [[1, 2]], "logprobs": [[-0.1, -3.0]]}
    for objective, want in ((None, "decoder"), ({"decode": 1.0, "prefill": {16384: 1.0}}, "reader")):
        run = Run(con, {"objective": objective} if objective else {})
        run.add("ref", 100, ref=True, prefill={16384: 1000})
        run.add("decoder", 120, prefill={16384: 500})    # geometric mean 0.77
        run.add("reader", 100, prefill={16384: 1500})    # 1.22
        for n in ("ref", "decoder", "reader"):
            run.measure(run.ids[("g", n)], "dist", extra=json.dumps(dist))
        assert run.summary()["groups"]["g"]["pick"]["name"] == want
    assert explore.merit({"decode_tps": 120, "long_tps": 120, "prefill": {16384: {"prompt_tps": 500}}},
                         {"decode_tps": 100, "long_tps": 100, "prefill": {16384: {"prompt_tps": 1000}}},
                         {"decode": 1.0, "prefill": {"16384": 1.0}}) == pytest.approx((1.2 * 0.5) ** 0.5)


def test_a_candidate_under_min_context_cannot_win(con):
    run = Run(con, {"min_context": 100_000})
    run.add("ref", ref=True)
    run.add("short", 200, spec={**SPEC, "settings": {"context": 65536}}, axes={"context": "c64k"})
    run.score("ref", SURE)
    run.score("short", SURE)
    assert run.summary()["groups"]["g"]["pick"]["name"] == "ref"


@pytest.fixture
def root(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "explore").mkdir()
    (tmp_path / "configs" / "base.yaml").write_text(yaml.safe_dump(
        {"engine": "llama-server", "build": "/nonexistent/llama-server", "model": {"file": "/nonexistent/m.gguf"},
         "settings": {"context": 8192}}))
    return tmp_path


def study(root, **keys):
    (root / "explore" / "s.yaml").write_text(yaml.safe_dump({"description": "d", "groups": {"g": {"base": "base"}},
                                                             **keys}))


def test_a_base_under_min_context_fails_the_dry_run_and_starts_nothing(root, monkeypatch):
    monkeypatch.setattr(runner, "stop_kept", lambda *a: pytest.fail("a dry run stops nothing"))
    study(root, min_context=65536)
    con = new_db(root / "data" / "e.sqlite")
    with pytest.raises(explore.specs.SpecError, match="min_context"):
        explore.run(con, root, "s", dry_run=True)
    assert con.execute("SELECT COUNT(*) FROM explore_run").fetchone()[0] == 0


def test_an_objective_depth_the_study_does_not_measure_is_an_error(root):
    study(root, objective={"prefill": {12345: 1.0}})
    with pytest.raises(explore.specs.SpecError, match="12345"):
        explore.load_all(root)
    study(root, objective={"prefill": {16384: 1.0}})
    assert "s" in explore.load_all(root)


def test_the_dry_run_writes_nothing(root, capsys):
    study(root)
    con = new_db(root / "data" / "e.sqlite")
    assert explore.run(con, root, "s", dry_run=True) is None
    assert sum(con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
               for t in ("explore_run", "explore_candidate", "explore_measure")) == 0
    assert "scored setups" in capsys.readouterr().out


# ---------- the estimate ----------

def test_the_estimate_counts_the_scored_setups(root):
    import evalkit.configs as configs
    study(root)
    e = explore.estimate(explore.load_all(root)["s"], configs.load_all(root), root)
    assert e["starts"] == 2 and e["scored"] == 0   # one group, two rounds, the reference alone
    study(root, groups={"g": {"base": "base"}, "h": {"base": "base"}}, anchor="g")
    assert explore.estimate(explore.load_all(root)["s"], configs.load_all(root), root)["scored"] == 2
    assert explore.scored_estimate({"a": 1, "b": 3}, anchor=True) == 3


# ---------- storing a score and a recall answer ----------

STRATA = {"engine": "strata", "settings": {"context": 131072}}   # an engine that scores in a program of its own


def test_a_score_is_stored_as_a_score_row_and_a_failure_as_an_error_row(run, tmp_path, monkeypatch):
    from evalkit.engines import ScoreError
    cid = run.add("ref", ref=True)
    monkeypatch.setattr(runner, "stop_kept", lambda datadir: None)
    made = scoring.Score.from_extra(score(SURE))
    monkeypatch.setattr(scoring, "score", lambda cfg, logdir, base=None, text=None: made)
    assert explore.score_one(run.con, tmp_path, cid, STRATA, STRATA, TEXT, explore.PROBE)

    def fails(cfg, logdir, base=None, text=None):
        raise ScoreError("segment code: 3 of 400 positions scored")
    monkeypatch.setattr(scoring, "score", fails)
    assert not explore.score_one(run.con, tmp_path, cid, STRATA, STRATA, TEXT, explore.PROBE)
    rows = run.con.execute("SELECT round, status, prompt_tokens, error, extra FROM explore_measure WHERE probe='score'"
                           " ORDER BY id").fetchall()
    assert [(r["round"], r["status"], r["prompt_tokens"]) for r in rows] == [(0, "ok", 200), (0, "error", None)]
    assert json.loads(rows[0]["extra"]) == score(SURE) and "3 of 400" in rows[1]["error"]


def test_the_recall_answer_is_graded_by_the_tasks_grader(run, tmp_path, monkeypatch):
    from evalkit import harness
    cid = run.add("ref", ref=True)
    monkeypatch.setattr(explore, "recall_task", lambda root: ({"id": "t", "harness": {}, "grader": {"type": "harness_cases"}}, {}))
    for cases in ([["a", True], ["b", True]], [["a", True], ["b", False]]):
        rec = {"results": cases, "tokens": 50, "stop": "done", "content": "ANSWER: x"}
        monkeypatch.setattr(harness, "run", lambda root, srv, spec, tspec, params, rep, rec=rec: ({}, rec, None))
        explore.measure_recall(explore.Probe(run.con, None, SPEC, cid, 1, explore.PROBE), None, SPEC, tmp_path)
    passed = [json.loads(e)["passed"] for (e,) in run.con.execute(
        "SELECT extra FROM explore_measure WHERE probe='recall' ORDER BY id")]
    assert passed == [True, False]
    assert run.rows()["ref"]["recall"] is False   # every round must pass


def test_a_setup_with_too_little_context_does_not_answer_the_recall_task(run, tmp_path, monkeypatch):
    cid = run.add("ref", ref=True)
    monkeypatch.setattr(explore, "recall_task", lambda root: pytest.fail("not asked"))
    short = {**SPEC, "settings": {"context": 32768}}
    explore.measure_recall(explore.Probe(run.con, None, short, cid, 1, explore.PROBE), None, short, tmp_path)
    assert run.rows()["ref"]["recall"] is None
