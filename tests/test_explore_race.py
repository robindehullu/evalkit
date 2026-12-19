"""Racing between rounds of an exploration study (`explore.eliminate`) and the per-candidate summary and pick built from
stored measurements (`explore.summary`). A temporary database holds a study's rows; nothing is measured."""
import json
import zlib

import pytest

from evalkit import explore, migrations


@pytest.fixture
def con(tmp_path):
    return migrations.migrated(tmp_path / "e.sqlite")


@pytest.fixture
def study(con):
    return Study(con)


def dist(text):
    """Next-token distributions at one position, with another most likely token for every text."""
    return {"warmup": 0, "tokens": [1], "ids": [[1 + zlib.crc32(text.encode()) % 1000, 5000]],
            "logprobs": [[-0.1, -3.0]]}


class Study:
    """Rows of one exploration run, written the way explore stores them."""

    def __init__(self, con, spec=None):
        self.con = con
        self.run_id = con.execute(
            "INSERT INTO explore_run(study, study_hash, spec, rounds, started_at, status) VALUES ('s','h',?,3,0,'running')",
            (json.dumps(spec or {}),)).lastrowid

    def add(self, name, decode=100.0, long=None, ram=10_000, rounds=(1,), axes=None, ref=False, text="same", group="g",
            errors=()):
        """A candidate with one complete round per entry of `rounds`: decode and long speeds, RAM held, an answer text,
        and next-token distributions that are the same for the same text (so the same text is the same quality)."""
        cid = self.con.execute(
            "INSERT INTO explore_candidate(explore_run_id, grp, name, axes, is_reference) VALUES (?,?,?,?,?)",
            (self.run_id, group, name, json.dumps(axes or {}), int(ref))).lastrowid
        for r in rounds:
            self.measure(cid, r, "load", load_s=5.0, vram_mib=1000)
            if decode is not None:
                self.measure(cid, r, "decode:short", gen_tps=decode, text=text)
                self.measure(cid, r, "long", gen_tps=decode if long is None else long, text=text)
                self.measure(cid, r, "dist", extra=json.dumps(dist(text)))
            self.measure(cid, r, "end", rss_mib=ram)
        for r, err in errors:
            self.measure(cid, r, "decode:short", status="error", error=err)
        return cid

    def measure(self, cid, rnd, probe, status="ok", **cols):
        keys = ["candidate_id", "round", "probe", "status", *cols]
        self.con.execute(f"INSERT INTO explore_measure({','.join(keys)}) VALUES ({','.join('?' * len(keys))})",
                         [cid, rnd, probe, status, *cols.values()])

    def out(self):
        """{candidate name: (round it stopped after, reason)} for the candidates that are out."""
        return {r["name"]: (r["out_after_round"], r["out_reason"]) for r in self.con.execute(
            "SELECT name, out_after_round, out_reason FROM explore_candidate WHERE out_after_round IS NOT NULL")}

    def race(self, after_round=1):
        explore.eliminate(self.con, self.run_id, after_round)
        return self.out()


# ---------- eliminate ----------

def test_a_candidate_without_a_complete_round_is_out_with_its_last_error(study):
    study.add("base", ref=True)
    study.add("crashes", decode=None, rounds=(), errors=[(1, "first failure"), (1, "server exited with 1")])
    out = study.race()
    assert out["crashes"] == (1, "failed: server exited with 1")


def test_a_candidate_with_no_measurements_at_all_is_out_as_having_no_complete_round(study):
    study.add("base", ref=True)
    study.add("silent", decode=None, rounds=())
    assert study.race()["silent"] == (1, "failed: no complete round")


def test_a_duplicate_of_the_reference_is_out_and_the_reference_stays(study):
    study.add("base", 100, ram=10_000, ref=True)
    study.add("twin", 101, ram=10_100)
    out = study.race()
    assert list(out) == ["twin"]
    assert out["twin"][1].startswith("same as base")


def test_of_two_duplicates_the_one_with_fewer_changed_options_stays(study):
    study.add("base", 100, ref=True, axes={"kv": "f16", "fa": "on"})
    study.add("two-changes", 130, axes={"kv": "q8", "fa": "off"})
    study.add("one-change", 130, axes={"kv": "q8", "fa": "on"})
    out = study.race()
    assert "one-change" not in out
    assert out["two-changes"][1].startswith("same as one-change")


def test_of_two_equally_simple_duplicates_the_earlier_stays(study):
    study.add("base", 100, ref=True, axes={"kv": "f16"})
    study.add("first", 130, axes={"kv": "q8"})
    study.add("second", 130, axes={"kv": "q4"})
    assert list(study.race()) == ["second"]


def test_a_candidate_clearly_beaten_on_speed_and_ram_is_out(study):
    study.add("base", 60, ram=11_000, ref=True)   # slower than "worse", so it does not beat it
    study.add("better", 150, ram=8_000)
    study.add("worse", 80, ram=12_000)
    out = study.race()
    assert "better" not in out and "base" not in out
    assert out["worse"][1].startswith("beaten by better (")


def test_the_reference_is_never_knocked_out_even_when_beaten(study):
    study.add("base", 50, ram=20_000, ref=True)
    study.add("better", 150, ram=8_000)
    assert study.race() == {}


def test_a_faster_candidate_that_changes_the_answers_beats_nobody(study):
    study.add("base", 70, ram=14_000, ref=True, text="the answer")
    study.add("fast-but-wrong", 200, ram=5_000, text="another answer")
    study.add("slow", 80, ram=12_000, text="the answer")
    assert study.race() == {}


def test_candidates_that_trade_speed_for_ram_both_stay(study):
    study.add("base", 100, ram=10_000, ref=True)
    study.add("fast", 140, ram=20_000)
    study.add("lean", 80, ram=4_000)
    assert study.race() == {}


def test_groups_race_separately(study):
    study.add("base", 100, ref=True, group="a")
    study.add("worse", 60, ram=20_000, group="a")
    study.add("base", 50, ref=True, group="b")
    study.add("other", 55, ram=9_000, group="b")
    assert list(study.race()) == ["worse"]


def test_a_candidate_that_is_out_keeps_its_first_round_and_reason(study):
    study.add("base", 100, ref=True, rounds=(1, 2))
    study.add("worse", 70, ram=20_000, rounds=(1, 2))
    first = study.race(after_round=1)
    study.race(after_round=2)
    assert study.out() == first


def test_only_the_rounds_up_to_the_one_just_finished_count(study):
    study.add("base", 100, ref=True, rounds=(1,))
    cid = study.add("slow-later", 100, rounds=(1,), axes={"x": 1})
    study.measure(cid, 2, "decode:short", gen_tps=10.0)   # a later round must not decide round 1
    study.measure(cid, 2, "end", rss_mib=50_000)
    assert "slow-later" in study.race(after_round=1) and "beaten" not in study.out()["slow-later"][1]


def test_racing_a_study_with_nothing_to_remove_changes_nothing(study):
    study.add("base", 100, ref=True)
    study.add("fast", 150, ram=20_000)
    study.add("lean", 80, ram=4_000)
    assert study.race() == {}


# ---------- summary ----------

def test_summary_gives_one_row_per_candidate_with_medians_over_its_rounds(study):
    cid = study.add("base", decode=100, long=60, ram=12_000, ref=True, rounds=(1, 2))
    study.measure(cid, 2, "decode:short", gen_tps=120.0)
    row = explore.summary(study.con, study.run_id)["groups"]["g"]["rows"][0]
    assert (row["name"], row["rounds"], row["stage"]) == ("base", 2, 1)
    assert row["decode_tps"] == 100 and row["long_tps"] == 60       # median of 100, 100, 120 and of 60, 60
    assert row["ram_held_mib"] == 12_000 and row["vram_mib"] == 1000


def test_summary_shows_how_many_greedy_answers_are_the_references_but_does_not_judge_by_them(study):
    study.add("base", ref=True, text="alpha")
    study.add("same", text="alpha")
    study.add("different", text="beta")
    rows = {r["name"]: r for r in explore.summary(study.con, study.run_id)["groups"]["g"]["rows"]}
    assert rows["same"]["same_answers"] == (2, 2) and rows["different"]["same_answers"] == (0, 2)
    assert rows["base"]["same_answers"] is None
    assert rows["different"]["quality"] == "not measured"   # a high KL asks for a score; answers decide nothing


def test_summary_notes_whether_the_reference_repeats_itself(study):
    cid = study.add("base", ref=True, rounds=(1, 2), text="alpha")
    assert explore.summary(study.con, study.run_id)["groups"]["g"]["reference_stable"] is True
    study.measure(cid, 3, "decode:short", gen_tps=100.0, text="gamma")
    assert explore.summary(study.con, study.run_id)["groups"]["g"]["reference_stable"] is False


def test_summary_lists_the_errors_of_a_candidate(study):
    study.add("base", ref=True, errors=[(1, "oops")])
    assert explore.summary(study.con, study.run_id)["groups"]["g"]["rows"][0]["errors"] == ["oops"]


def test_summary_picks_the_fastest_candidate_of_each_group(study):
    study.add("base", 100, ref=True)
    study.add("fast", 150, ram=11_000)
    pick = explore.summary(study.con, study.run_id)["groups"]["g"]["pick"]
    assert pick["name"] == "fast"


def test_summary_holds_the_pick_to_the_studys_ram_budget(con):
    s = Study(con, {"ram_budget_gib": 10})
    s.add("base", 100, ram=8 * 1024, ref=True)
    s.add("fast-but-big", 150, ram=30 * 1024)
    pick = explore.summary(con, s.run_id)["groups"]["g"]["pick"]
    assert pick["name"] == "base" and "within the RAM budget of 10 GiB" in pick["why"]


def test_summary_of_up_to_a_round_ignores_later_rounds(study):
    cid = study.add("base", 100, ref=True, rounds=(1,))
    study.measure(cid, 2, "end", rss_mib=1)
    s = explore.summary(study.con, study.run_id, max_round=1)["groups"]["g"]["rows"][0]
    assert s["rounds"] == 1
    assert explore.summary(study.con, study.run_id)["groups"]["g"]["rows"][0]["rounds"] == 2


# ---------- ignore_ram ----------

def test_with_ignore_ram_a_candidate_as_fast_with_less_ram_is_a_duplicate(con):
    s = Study(con, {"ignore_ram": True})
    s.add("base", 100, ram=10_000, ref=True)
    s.add("lean", 101, ram=4_000, axes={"kv": "q8"})
    out = s.race()
    assert out["lean"][1].startswith("same as base")


def test_with_ignore_ram_a_faster_candidate_holding_more_ram_beats_a_lean_one(con):
    s = Study(con, {"ignore_ram": True})
    s.add("base", 60, ram=11_000, ref=True)
    s.add("fast", 140, ram=20_000, axes={"budget": "g16"})
    s.add("lean", 80, ram=4_000, axes={"kv": "q8"})
    assert s.race()["lean"][1].startswith("beaten by fast (")


def test_summary_with_ignore_ram_keeps_the_reference_within_the_tie_margin(con):
    s = Study(con, {"ignore_ram": True})
    s.add("base", 100, ram=20_000, ref=True)
    s.add("lean", 101, ram=5_000, axes={"kv": "q8"})
    assert explore.summary(con, s.run_id)["groups"]["g"]["pick"]["name"] == "base"
