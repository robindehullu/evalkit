"""`evalkit explore NAME --adopt GROUP` (evalkit/adopt.py): the pick's config change and its evidence. A temporary
repo and database with made-up measurements and scores; no model and no server."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from conftest import new_db
from evalkit import adopt, cli, configs, db, explore, explore_plan, scoring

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

STUDY = {"description": "d", "groups": {"g": {"base": "base"}}, "consider": ["moe_cache"], "rounds": 1}
FACTS = {"spill_mib": 4096, "experts_mib": 8192, "context": 8192}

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
    for d in ("configs", "explore", "explore/options", "data"):
        (root / d).mkdir(parents=True)
    (root / "configs" / "base.yaml").write_text(CONFIG.format(build=tmp_path / "files" / "llama-server", model=model))
    (root / "explore" / "s.yaml").write_text(yaml.safe_dump(STUDY))
    (root / "explore" / "options" / "llama-server.yaml").write_text(
        (Path(__file__).resolve().parents[1] / "explore" / "options" / "llama-server.yaml").read_text())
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
        self.con = new_db(root / "data" / "evalkit.sqlite")
        st = explore.load_all(root)["s"]
        cfgs = configs.load_all(root)
        facts = {g: {**dict.fromkeys(explore_plan.FACTS), **FACTS} for g in st["groups"]}
        spec = {**st, "probe": {**explore.PROBE, **(st.get("probe") or {})}, "facts": facts}
        self.run_id = self.con.execute(
            "INSERT INTO explore_run(study, study_hash, spec, rounds, started_at, status) VALUES ('s','h',?,1,0,?)",
            (db.jdump(spec), status)).lastrowid
        cands = explore_plan.plan(st, cfgs, facts, root)["candidates"]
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

    def adopt(self, run_id=None, group="g"):
        out = []
        adopt.adopt(self.con, self.root, "s", group, run_id, log=out.append)
        return "\n".join(out)


@pytest.fixture
def study(repo):
    s = Study(repo)
    s.rounds("reference", 100)
    s.rounds("moe_cache=4g", 130)
    return s


def config_text(repo):
    return (repo / "configs" / "base.yaml").read_text()


# ---------- what it prints ----------

def test_it_prints_the_change_and_its_evidence_and_writes_nothing(study, repo):
    before = config_text(repo)
    out = study.adopt()
    assert "pick: moe_cache=4g" in out
    lines = out.splitlines()
    first = next(i for i, x in enumerate(lines) if "new config version" in x)
    assert first < next(i for i, x in enumerate(lines) if x.startswith("change to configs/base.yaml"))
    assert "out of date" in lines[first]
    assert 'args: ["-ngl", "auto", "--jinja"] → ["-ngl", "auto", "--jinja", "--moe-cache-mib", "4096"]' in out
    assert "preferred:" in out
    assert "quality: holds: no loss found" in out and "text loss: +0.000 ± 0.000 on 200 positions" in out
    assert "against the reference (reference): 30.0% faster" in out and "RAM held: 9.8 GiB" in out
    assert "nothing written" in out
    assert config_text(repo) == before


def test_the_pick_being_the_reference_changes_nothing(repo):
    s = Study(repo)
    s.rounds("reference", 130)
    s.rounds("moe_cache=4g", 100)
    out = s.adopt()
    assert "the pick is the group's reference" in out and "nothing to change" in out and "change to" not in out


def test_a_group_without_a_pick_is_refused(repo):
    s = Study(repo)
    with pytest.raises(adopt.Refused, match="no pick"):
        s.adopt()


def test_an_unknown_group_or_study_is_refused(study):
    with pytest.raises(adopt.Refused, match="no group x"):
        study.adopt(group="x")
    with pytest.raises(adopt.Refused, match="no run of study"):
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
        study.adopt()


def test_a_config_changed_since_the_run_is_refused(study, repo):
    p = repo / "configs" / "base.yaml"
    p.write_text(config_text(repo).replace("context: 8192", "context: 4096"))
    git(repo, "commit", "-qam", "edit")
    with pytest.raises(adopt.Refused, match="no longer the setup run .* measured .*settings"):
        study.adopt()


def test_the_group_change_is_part_of_the_change_and_said_to_be_unjudged(repo):
    s = Study(repo, {**STUDY, "groups": {"g": {"base": "base", "change": {"settings": {"context": 16384}}}}})
    s.rounds("reference", 100)
    s.rounds("moe_cache=4g", 130)
    out = s.adopt()
    assert "settings.context: 8192 → 16384" in out and "args:" in out
    assert "the group's reference differs from configs/base.yaml in settings" in out


def test_with_an_anchor_the_pick_is_compared_with_the_anchors_pick(repo):
    s = Study(repo, {**STUDY, "groups": {"g": {"base": "base"}, "h": {"base": "base", "change": {"settings": {"kv": "f16"}}}},
                     "anchor": "h"})
    for g, fast in (("g", 130), ("h", 104)):
        s.rounds("reference", 100, group=g)
        s.rounds("moe_cache=4g", fast, group=g)
    out = s.adopt()
    assert "anchor (h's pick moe_cache=4g): text loss +0.000 ± 0.000 on 200 positions; 1.25x its speed; +0.0 GiB RAM held" in out
    assert "anchor: this group is the study's anchor" in s.adopt(group="h")



def test_adopt_writes_nothing(study, repo):
    before = config_text(repo)
    out = study.adopt()
    assert "nothing written" in out
    assert config_text(repo) == before


def test_write_is_refused(study):
    with pytest.raises(adopt.Refused, match="--write is gone"):
        adopt.adopt(study.con, study.root, "s", "g", write=True, log=lambda *a: None)


# ---------- [files] dir: the config in a folder outside the repo ----------

def test_a_config_in_the_files_folder_is_adopted_and_named_by_its_full_path(repo, tmp_path, monkeypatch, capsys):
    own = tmp_path / "own"
    shutil.copytree(repo / "configs", own / "configs")
    (own / "explore").mkdir()
    (repo / "explore" / "s.yaml").rename(own / "explore" / "s.yaml")
    example = repo / "configs" / "base.yaml"   # the repo's example of the same name is not the one to edit
    example.write_text(config_text(repo).replace("context: 8192", "context: 4096"))
    shutil.copy(Path(__file__).resolve().parents[1] / "site.toml", repo)
    (repo / "site.local.toml").write_text(f'[files]\ndir = "{own}"\n')
    s = Study(repo)
    s.rounds("reference", 100)
    s.rounds("moe_cache=4g", 130)
    s.con.close()
    monkeypatch.setenv("EVALKIT_ROOT", str(repo))
    cli.main(["explore", "s", "--adopt", "g"])
    out = capsys.readouterr().out
    assert f"change to {own / 'configs' / 'base.yaml'}:" in out
    assert '"--jinja"] → ["-ngl", "auto", "--jinja", "--moe-cache-mib", "4096"]' in out


# ---------- the command line ----------

def test_the_command_line_reads_the_database_only_and_exits_1_when_refused(study, repo, monkeypatch, capsys):
    monkeypatch.setenv("EVALKIT_ROOT", str(repo))
    study.con.close()
    cli.main(["explore", "s", "--adopt", "g"])
    assert "change to configs/base.yaml" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="refused: .*no group x"):
        cli.main(["explore", "s", "--adopt", "x"])
    with pytest.raises(SystemExit):
        cli.main(["explore", "s", "--write"])
