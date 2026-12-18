"""`evalkit explore NAME --adopt GROUP` (evalkit/adopt.py): the pick's config change and its evidence, and `--write`
into a config file that keeps its comments. A temporary repo (git) and database with made-up measurements and scores;
no model and no server."""
import json
import subprocess

import pytest
import yaml

from evalkit import adopt, cli, configs, db, explore, migrations, scoring

CONFIG = """\
description: a test model
preferred: "chosen by hand, 2026-12-01"
info: {{model: m, quant: Q4}}   # descriptive only
engine: llama-server
build: {build}   # the test build
model:
  file: {model}
settings:
  # a comment about the context
  context: 8192
  kv: q8_0          # the cache type
# the arguments, as llama-swap has them
args: ["-ngl", "auto", "--jinja"]   # trailing
port: 5910
sampling: {{temperature: 1.0}}
"""

STUDY = {"description": "d", "groups": {"g": {"base": "base"}},
         "axes": {"cache": {"none": {"remove": ["--moe-cache-mib"]}, "4g": {"set": {"--moe-cache-mib": "4096"}}}},
         "reference": {"cache": "none"}, "rounds": 1}

SURE = [-1.0] * 200
WORSE = [-1.3] * 200


def git(root, *args):
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                   capture_output=True)


@pytest.fixture
def repo(tmp_path):
    """A repo with one config and one study, committed; its build and model outside it (their git state is part of a
    setup)."""
    (tmp_path / "files").mkdir()
    model = tmp_path / "files" / "m.gguf"
    model.write_bytes(b"weights")
    root = tmp_path / "repo"
    for d in ("configs", "explore", "data"):
        (root / d).mkdir(parents=True)
    (root / "configs" / "base.yaml").write_text(CONFIG.format(build=tmp_path / "files" / "llama-server", model=model))
    (root / "explore" / "s.yaml").write_text(yaml.safe_dump(STUDY))
    git(root, "init", "-q")
    git(root, "add", "configs", "explore")
    git(root, "commit", "-qm", "start")
    return root


def score(lp) -> dict:
    return scoring.Score(scoring.VERSION, "t", "i", (scoring.Scores(
        "seg", 32, tuple(lp), tuple(((1, x), (2, x - 1)) for x in lp)),)).extra()


class Study:
    """One run of study s, registered the way a study registers its candidates (explore._register)."""

    def __init__(self, root, study=None, status="done"):
        if study is not None:
            (root / "explore" / "s.yaml").write_text(yaml.safe_dump(study))
            git(root, "add", "explore")
            git(root, "commit", "-qm", "study")
        self.root = root
        self.con = migrations.migrated(root / "data" / "evalkit.sqlite")
        st = explore.load_all(root)["s"]
        self.run_id = self.con.execute(
            "INSERT INTO explore_run(study, study_hash, spec, rounds, started_at, status) VALUES ('s','h',?,1,0,?)",
            (db.jdump({**st, "probe": {**explore.PROBE, **(st.get("probe") or {})}}), status)).lastrowid
        cands = explore.candidates(st, configs.load_all(root))
        self.ids = {k: cid for k, (cid, _) in explore._register(self.con, self.run_id, st, cands, 1).items()}

    def measure(self, name, probe, rnd=1, group="g", **cols):
        keys = ["candidate_id", "round", "probe", "rep", "status", *cols]
        self.con.execute(f"INSERT INTO explore_measure({','.join(keys)}) VALUES ({','.join('?' * len(keys))})",
                         [self.ids[(group, name)], rnd, probe, 1, "ok", *cols.values()])
        self.con.commit()

    def rounds(self, name, tps, ram=10_000, lp=SURE, group="g"):
        for probe in ("decode:p", "long"):
            self.measure(name, probe, group=group, gen_tps=tps, text="an answer", gen_tokens=100)
        self.measure(name, "end", group=group, rss_mib=ram)
        self.measure(name, "score", rnd=0, group=group, prompt_tokens=len(lp), extra=json.dumps(score(lp)))

    def adopt(self, write=False, run_id=None, group="g"):
        out = []
        adopt.adopt(self.con, self.root, "s", group, run_id, write=write, log=out.append)
        return "\n".join(out)


@pytest.fixture
def study(repo):
    s = Study(repo)
    s.rounds("none", 100)
    s.rounds("4g", 130)
    return s


def config_text(repo):
    return (repo / "configs" / "base.yaml").read_text()


# ---------- what it prints ----------

def test_it_prints_the_change_and_its_evidence_and_writes_nothing(study, repo):
    before = config_text(repo)
    out = study.adopt()
    assert "pick: 4g" in out
    lines = out.splitlines()
    first = next(i for i, x in enumerate(lines) if "new config version" in x)
    assert first < next(i for i, x in enumerate(lines) if x.startswith("change to configs/base.yaml (args"))
    assert "out of date" in lines[first]
    assert '-args: ["-ngl", "auto", "--jinja"]   # trailing' in out
    assert '+args: ["-ngl", "auto", "--jinja", "--moe-cache-mib", "4096"]   # trailing' in out
    assert "quality: holds: no loss found" in out and "score: +0.000 ± 0.000 on 200 positions" in out
    assert "against the reference (none): 30.0% faster" in out and "RAM held: 9.8 GiB" in out
    assert "nothing written" in out
    assert config_text(repo) == before


def test_the_pick_being_the_reference_changes_nothing(repo):
    s = Study(repo)
    s.rounds("none", 130)
    s.rounds("4g", 100)
    out = s.adopt(write=True)
    assert "the pick is the group's reference" in out and "nothing to change" in out and "change to" not in out


def test_a_group_without_a_pick_is_refused(repo):
    s = Study(repo)
    with pytest.raises(adopt.Refused, match="no pick"):
        s.adopt()


def test_an_unknown_group_or_study_is_refused(study):
    with pytest.raises(adopt.Refused, match="no group x"):
        study.adopt(group="x")
    with pytest.raises(adopt.Refused, match="no exploration run"):
        adopt.adopt(study.con, study.root, "other", "g", log=lambda *a: None)


def test_a_pick_whose_quality_is_not_trusted_is_refused(study, monkeypatch):
    summary = explore.summary

    def untrusted(con, run_id, max_round=None):   # as if the verdict changed under a pick
        s = summary(con, run_id, max_round)
        for r in s["groups"]["g"]["rows"]:
            if not r["is_reference"]:
                r["quality"], r["quality_why"] = explore.DIFFERS, "made up"
        return s
    monkeypatch.setattr(explore, "summary", untrusted)
    with pytest.raises(adopt.Refused, match="not trusted"):
        study.adopt(write=True)


def test_a_config_changed_since_the_run_is_refused(study, repo):
    p = repo / "configs" / "base.yaml"
    p.write_text(config_text(repo).replace("context: 8192", "context: 4096"))
    git(repo, "commit", "-qam", "edit")
    with pytest.raises(adopt.Refused, match="no longer the setup run .* measured .*settings"):
        study.adopt()


def test_the_group_change_is_part_of_the_change_and_said_to_be_unjudged(repo):
    s = Study(repo, {**STUDY, "groups": {"g": {"base": "base", "change": {"settings": {"context": 16384}}}}})
    s.rounds("none", 100)
    s.rounds("4g", 130)
    out = s.adopt()
    assert "-  context: 8192" in out and "+  context: 16384" in out and "+args:" in out
    assert "the group's reference differs from configs/base.yaml in settings" in out


def test_with_an_anchor_the_pick_is_compared_with_the_anchors_pick(repo):
    s = Study(repo, {**STUDY, "groups": {"g": {"base": "base"}, "h": {"base": "base", "change": {"settings": {"kv": "f16"}}}},
                     "anchor": "h"})
    for g, fast in (("g", 130), ("h", 104)):
        s.rounds("none", 100, group=g)
        s.rounds("4g", fast, group=g)
    out = s.adopt()
    assert "anchor (h's pick 4g): score +0.000 ± 0.000 on 200 positions; 1.25x its speed; +0.0 GiB RAM held" in out
    assert "anchor: this group is the study's anchor" in s.adopt(group="h")


# ---------- --write ----------

def test_write_applies_it_keeping_every_comment(study, repo):
    before = config_text(repo)
    out = study.adopt(write=True)
    assert "wrote configs/base.yaml" in out
    after = config_text(repo)
    changed = [(a, b) for a, b in zip(before.splitlines(), after.splitlines()) if a != b]
    assert [a.split(":")[0] for a, _ in changed] == ["preferred", "args"]
    for comment in ("# descriptive only", "# the test build", "# a comment about the context", "# the cache type",
                    "# the arguments, as llama-swap has them", "# trailing"):
        assert comment in after
    cid = study.ids[("g", "4g")]
    stored = study.con.execute("SELECT hash FROM explore_candidate WHERE id=?", (cid,)).fetchone()[0]
    assert db.setup_hash(configs.resolve(study.con, configs.load_all(repo)["base"], store=False)) == stored
    assert yaml.safe_load(after)["preferred"].startswith("explore s run 1, ")
    # adopted: once more, nothing changes
    assert "already is the pick's setup" in study.adopt(write=True)


def test_write_leaves_a_config_without_a_preferred_note_without_one(repo):
    p = repo / "configs" / "base.yaml"
    p.write_text("\n".join(x for x in config_text(repo).splitlines() if not x.startswith("preferred")) + "\n")
    git(repo, "commit", "-qam", "no note")
    s = Study(repo)
    s.rounds("none", 100)
    s.rounds("4g", 130)
    s.adopt(write=True)
    assert "preferred" not in config_text(repo) and "--moe-cache-mib" in config_text(repo)


def test_write_refuses_a_file_with_uncommitted_changes(study, repo):
    p = repo / "configs" / "base.yaml"
    p.write_text(config_text(repo) + "# a note\n")
    before = config_text(repo)
    with pytest.raises(adopt.Refused, match="uncommitted changes"):
        study.adopt(write=True)
    assert config_text(repo) == before


def test_write_refuses_an_untracked_file(study, repo):
    git(repo, "rm", "-q", "--cached", "configs/base.yaml")
    git(repo, "commit", "-qm", "untrack")
    with pytest.raises(adopt.Refused, match="untracked"):
        study.adopt(write=True)


def test_write_refuses_a_run_that_is_not_done(repo):
    s = Study(repo, status="interrupted")
    s.rounds("none", 100)
    s.rounds("4g", 130)
    assert "may still change" in s.adopt()
    with pytest.raises(adopt.Refused, match="not done"):
        s.adopt(write=True)


def test_a_change_the_text_cannot_take_is_printed_for_a_hand_edit_and_not_written(repo):
    p = repo / "configs" / "base.yaml"
    p.write_text(config_text(repo).replace('args: ["-ngl", "auto", "--jinja"]   # trailing',
                                           "args:\n  - -ngl\n  # why\n  - auto\n  - --jinja"))
    git(repo, "commit", "-qam", "block list")
    s = Study(repo)
    s.rounds("none", 100)
    s.rounds("4g", 130)
    before = config_text(repo)
    out = s.adopt()
    assert "change it by hand" in out and "comments between its items" in out
    with pytest.raises(adopt.Refused, match="comments between its items"):
        s.adopt(write=True)
    assert config_text(repo) == before


# ---------- editing the text ----------

def edit(text, new, preferred=None):
    return adopt.edit_text(text, yaml.safe_load(text), new, preferred)


def test_a_mapping_changes_entry_by_entry():
    text = ("settings:\n  # about the context\n  context: 8192   # c\n  vision: cpu\n"
            "  drafter:\n    type: mtp\n    max_tokens: 2\nargs: [-ngl, auto]\n")
    out = edit(text, {"settings": {"context": 4096, "drafter": {"type": "mtp", "max_tokens": 3}, "vision": "off",
                                   "kv": "q8_0"}, "args": ["-ngl", "auto"]})
    assert out == ("settings:\n  # about the context\n  context: 4096   # c\n  vision: \"off\"\n"
                   "  drafter: {type: mtp, max_tokens: 3}\n  kv: q8_0\nargs: [-ngl, auto]\n")


def test_an_entry_set_to_null_goes_and_a_flow_mapping_is_rewritten_whole():
    text = "model: {file: a.gguf, drafter: d.gguf}   # files\nsettings:\n  context: 1\n  drafter: {type: mtp}\n"
    out = edit(text, {"model": {"file": "a.gguf"}, "settings": {"context": 1}})
    assert out == "model: {file: a.gguf}   # files\nsettings:\n  context: 1\n"


def test_a_list_keeps_its_quoting_and_bare_numbers():
    bare = "args: [--expert-cache, auto, --prefill, 4096]\n"
    assert edit(bare, {"args": ["--expert-cache", "auto", "--prefill", "4096", "--x", "off"]}) == \
        'args: [--expert-cache, auto, --prefill, 4096, --x, "off"]\n'
    quoted = 'args: ["-ngl", "auto"]\n'
    assert edit(quoted, {"args": ["-ngl", "99"]}) == 'args: ["-ngl", "99"]\n'
    block = "args:\n  - -ngl\n  - auto\nport: 1\n"
    assert edit(block, {"args": ["-ngl", "99"], "port": 1}) == "args:\n  - -ngl\n  - 99\nport: 1\n"


def test_a_key_the_file_lacks_goes_after_the_nearest_setup_key_before_it():
    text = "engine: llama-server\nbuild: b\nargs: [-x]   # args\nport: 1\n"
    assert edit(text, {"engine": "llama-server", "build": "b", "args": ["-x"], "env": {"A": "1"}}) == \
        "engine: llama-server\nbuild: b\nargs: [-x]   # args\nenv: {A: \"1\"}\nport: 1\n"


def test_the_preferred_note_is_replaced_only_when_there_is_one():
    assert edit("preferred: old   # n\nbuild: b\n", {"build": "c"}, "new") == 'preferred: "new"   # n\nbuild: c\n'
    assert edit("build: b\n", {"build": "c"}, "new") == "build: c\n"


def test_a_comment_sign_inside_quotes_is_not_a_comment():
    assert adopt.split_comment('  a: "x # y"   # z\n') == ('  a: "x # y"', "   # z")
    assert adopt.split_comment("a: b\n") == ("a: b", "")


# ---------- the command line ----------

def test_the_command_line_reads_the_database_only_and_exits_1_when_refused(study, repo, monkeypatch, capsys):
    monkeypatch.setenv("EVALKIT_ROOT", str(repo))
    study.con.close()
    cli.main(["explore", "s", "--adopt", "g"])
    assert "change to configs/base.yaml" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="refused: .*no group x"):
        cli.main(["explore", "s", "--adopt", "x"])
    with pytest.raises(SystemExit, match="--write goes with --adopt"):
        cli.main(["explore", "s", "--write"])
