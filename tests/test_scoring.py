"""The quality check on a fixed text (evalkit/scoring.py): the text and its hash, the positions an engine scores, the
stored form of a score, and the comparison of two scores. How each engine scores is tested in test_engines.py."""
import json
import math
import random

import pytest

from evalkit import engines, scoring


def scores(lps: dict, first=32, top=None, text_hash="t", ids_hash="i") -> scoring.Score:
    """A score of made-up log p per segment; the most likely tokens: the real one (id 1) and one other (id 2)."""
    segs = []
    for name, lp in lps.items():
        tops = top[name] if top else [((1, x), (2, math.log(max(1e-9, 1 - math.exp(x))))) for x in lp]
        segs.append(scoring.Scores(name, first, tuple(lp), tuple(tuple(sorted(t, key=lambda p: -p[1])) for t in tops)))
    return scoring.Score("v", text_hash, ids_hash, tuple(segs))


def noisy(n, seed, scale=1.0):
    rng = random.Random(seed)
    return [-rng.uniform(0, 4) * scale for _ in range(n)]


def test_identical_scores_hold_with_margin_zero():
    lp = {"code": noisy(400, 1), "deep": noisy(256, 2)}
    c = scoring.compare(scores(lp), scores(lp))
    assert (c.difference, c.margin, c.n, c.changed, c.kl) == (0, 0, 656, 0, 0)
    assert c.reference == c.candidate == pytest.approx(-sum(sum(v) for v in lp.values()) / 656)


def test_a_constant_loss_is_worse_beyond_the_margin():
    ref = {"code": noisy(400, 1), "docs": noisy(400, 2)}
    rng = random.Random(3)
    cand = {k: [x - 0.1 + rng.gauss(0, 0.05) for x in v] for k, v in ref.items()}
    c = scoring.compare(scores(ref), scores(cand))
    assert c.difference == pytest.approx(0.1, abs=0.01)
    assert 0 < c.margin < c.difference
    better = scoring.compare(scores(cand), scores(ref))
    assert better.difference == pytest.approx(-c.difference) and better.margin == pytest.approx(c.margin)


def test_noise_on_few_positions_gives_a_wide_margin():
    ref = {"code": noisy(60, 1)}
    cand = {"code": [x + d for x, d in zip(ref["code"], noisy(60, 2, scale=0.5))]}
    c = scoring.compare(scores(ref), scores(cand))
    assert c.margin > 0.2 and c.n == 60
    assert scoring.compare(scores({"code": [-1.0] * 30}), scores({"code": [-1.5] * 30})).margin == math.inf   # one block


def test_the_margin_comes_from_block_means_of_twenty_inside_each_segment():
    """Block means, not positions: neighbours are not independent. 50 positions make two blocks (25 each)."""
    ref = scores({"a": [-1.0] * 50})
    cand = scores({"a": [-1.0] * 25 + [-2.0] * 25})
    c = scoring.compare(ref, cand)
    assert c.difference == pytest.approx(0.5)
    assert c.margin == pytest.approx(1.96 * math.sqrt(0.5) / math.sqrt(2))   # block means 0 and 1


def test_minus_log_p_is_capped():
    c = scoring.compare(scores({"a": [-12.0, -1.0] * 30}), scores({"a": [-50.0, -1.0] * 30}))
    assert c.difference == 0 and c.reference == pytest.approx((scoring.CLAMP + 1) / 2)
    assert scores({"a": [-50.0, -1.0]}).mean() == pytest.approx((scoring.CLAMP + 1) / 2)


@pytest.mark.parametrize("other, says", [({"text_hash": "other"}, "different texts"),
                                         ({"ids_hash": "other"}, "token ids")])
def test_different_texts_or_token_ids_refuse_to_compare(other, says):
    lp = {"a": noisy(100, 1)}
    with pytest.raises(scoring.NotComparable, match=says):
        scoring.compare(scores(lp), scores(lp, **other))


def test_no_position_in_common_refuses_to_compare():
    with pytest.raises(scoring.NotComparable):
        scoring.compare(scores({"a": noisy(40, 1)}), scores({"b": noisy(40, 1)}))


def test_a_comparison_uses_the_positions_both_have():
    """llama.cpp scores the text's few positions, Strata its many: they compare on the few."""
    many = {"code": noisy(2000, 1), "deep": noisy(2048, 2)}
    few = {"code": many["code"][:400], "deep": many["deep"][:256]}
    c = scoring.compare(scores(few), scores(many))
    assert (c.n, c.difference, c.margin) == (656, 0, 0)


def test_changed_predictions_count_only_where_the_reference_was_sure():
    sure, unsure = ((1, -0.1), (2, -2.5)), ((1, -0.6), (2, -0.9))
    ref = scores({"a": [-0.1, -0.6] * 20}, top={"a": [sure, unsure] * 20})
    flipped = scores({"a": [-0.9, -0.9] * 20}, top={"a": [((2, -0.5), (1, -0.9))] * 40})
    c = scoring.compare(ref, flipped)
    assert (c.sure, c.changed) == (20, 20)
    assert c.kl > 0


def test_kl_of_two_top_lists():
    p, q = ((1, math.log(.5)), (2, math.log(.3))), ((2, math.log(.5)), (1, math.log(.3)))
    assert scoring.kl(p, q) == pytest.approx(.5 * math.log(.5 / .3) + .3 * math.log(.3 / .5))
    assert scoring.kl(p, p) == 0
    # a token the candidate does not list gets the candidate's last listed value
    assert scoring.kl(((1, math.log(.5)), (3, math.log(.1))), ((1, math.log(.5)), (2, math.log(.2)))) == pytest.approx(
        .1 * math.log(.1 / .2) + .4 * math.log(.4 / .3))


def test_a_score_survives_its_stored_form():
    s = scores({"code": noisy(30, 1), "deep": noisy(10, 2)})
    stored = json.loads(json.dumps(s.extra()))
    assert scoring.Score.from_extra(stored) == s
    assert stored["segments"][0]["top"][0] == [x for pair in s.segments[0].top[0] for x in pair]
    assert s.positions == 40


# ---------- the text ----------

def write_text(root, version="t", **segments):
    d = root / "explore" / "text" / version
    d.mkdir(parents=True, exist_ok=True)
    lines = ["segments:"]
    for name, (body, first, few, many) in segments.items():
        (d / f"{name}.txt").write_text(body)
        lines.append(f"  - {{name: {name}, file: {name}.txt, first: {first}, few: {few}, many: {many}}}")
    (d / "text.yaml").write_text("\n".join(lines) + "\n")
    return d


def test_the_repos_text_loads_and_says_what_each_engine_scores():
    text = scoring.load()
    assert text.version == scoring.VERSION
    assert [s.name for s in text.segments] == ["code", "docs", "english", "multilingual", "agent", "deep"]
    assert sum(s.few for s in text.segments) == 2256
    assert all(s.text for s in text.segments) and text.segments[-1].first > 16000
    assert engines.get("llama-server").score_positions == "few"
    assert engines.get("strata").score_positions == engines.get("qengine").score_positions == "many"
    assert not (engines.get("command").scores or engines.get("external").scores)


def test_changing_any_file_of_the_text_changes_its_hash(tmp_path):
    d = write_text(tmp_path, a=("x" * 100, 8, 4, 20))
    before = scoring.load("t", tmp_path).hash
    assert scoring.load("t", tmp_path).hash == before
    (d / "a.txt").write_text("y" * 100)
    assert scoring.load("t", tmp_path).hash != before
    (d / "a.txt").write_text("x" * 100)
    (d / "text.yaml").write_text((d / "text.yaml").read_text().replace("many: 20", "many: 21"))
    assert scoring.load("t", tmp_path).hash != before


def test_a_text_with_two_segments_of_one_name_is_refused(tmp_path):
    d = write_text(tmp_path, a=("x" * 100, 8, 4, 20))
    (d / "text.yaml").write_text((d / "text.yaml").read_text() + "  - {name: a, file: a.txt, first: 8, few: 4, many: 20}\n")
    with pytest.raises(ValueError, match="differ"):
        scoring.load("t", tmp_path)


def test_a_segment_scores_fewer_positions_when_its_tokens_end_first():
    seg = scoring.Segment("a", "", first=8, few=4, many=20)
    assert scoring.scored(seg, list(range(100)), "few") == 4
    assert scoring.scored(seg, list(range(100)), "many") == 20
    assert scoring.scored(seg, list(range(18)), "many") == 10   # targets ids[8] ... ids[17]


def test_token_ids_are_cut_to_the_many_positions_and_too_few_are_an_error(tmp_path, monkeypatch):
    write_text(tmp_path, a=("x" * 100, 8, 4, 20), b=("x" * 5, 8, 4, 20))
    text = scoring.load("t", tmp_path)
    eng = engines.get("llama-server")
    monkeypatch.setattr(eng, "tokenize", lambda cfg, texts, base=None: [list(range(len(t))) for t in texts])
    cfg = {"name": "c", "engine": "llama-server"}
    with pytest.raises(scoring.ScoreError, match="segment b"):
        scoring.token_ids(cfg, text)
    write_text(tmp_path, a=("x" * 100, 8, 4, 20), b=("x" * 9, 8, 4, 20))
    ids = scoring.token_ids(cfg, scoring.load("t", tmp_path))
    assert [len(i) for i in ids] == [28, 9]
