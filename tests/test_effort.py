"""Reasoning effort (configs.py): `effort` says what a config file does, `efforts` makes a config for each further one."""
import json

import pytest
import yaml

import test_fixture as F
from evalkit import combined, configs, db, engines, explore, lint, migrations, runner, runqueue, specs, support, sync
from test_curve import measured, shared  # noqa: F401
from test_dashboard_http import client, dash  # noqa: F401  (fixtures)
from test_views_board import set_config

LLAMA = {"description": "d", "engine": "llama-server", "build": "/x/llama-server", "model": {"file": "/x/a.gguf"},
         "info": {"model": "m-8b", "quant": "Q4"}}


def write(root, name="m", archive=False, **extra):
    d = root / "configs" / ("archive" if archive else "")
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.yaml").write_text(yaml.safe_dump({**LLAMA, **extra}))


def errors(root):
    with pytest.raises(specs.SpecError) as e:
        configs.load_all(root)
    return str(e.value)


# ---------- the files ----------

def test_each_further_effort_is_a_config_that_asks_for_it(tmp_path):
    write(tmp_path, effort="high", efforts=["off", "low"], preferred="best", sampling={"top_k": 20},
          request_extra={"top_a": 1, "chat_template_kwargs": {"x": 1, "enable_thinking": True}})
    c = configs.load_all(tmp_path)
    assert sorted(c) == ["m", "m-low", "m-off"]
    assert c["m"]["request_extra"]["chat_template_kwargs"] == {"x": 1, "enable_thinking": True}   # the file's own: as it says
    assert c["m-low"]["request_extra"] == {"top_a": 1, "chat_template_kwargs": {"x": 1, "enable_thinking": True, "reasoning_effort": "low"}}
    # only the switch: a template can refuse both (Qwen4: "Conflicting thinking settings")
    assert c["m-off"]["request_extra"]["chat_template_kwargs"] == {"x": 1, "enable_thinking": False}
    assert [(c[n]["name"], c[n]["effort"], c[n].get("effort_of"), c[n]["status"]) for n in sorted(c)] == [
        ("m", "high", None, "preferred"), ("m-low", "low", "m", "preferred"), ("m-off", "off", "m", "preferred")]
    assert [support.thinks(c[n], {}) for n in sorted(c)] == [True, True, False]
    assert len({json.dumps(engines.of(x).server_key(x), sort_keys=True) for x in c.values()}) == 1   # one server for all


def test_the_name_says_the_effort_of_a_made_config_and_the_icon_says_off(tmp_path):
    write(tmp_path, effort="high", efforts=["off", "low"])
    c = configs.load_all(tmp_path)
    assert {n: configs.display_name(x) for n, x in c.items()} == {"m": "M-8B Q4", "m-low": "M-8B Q4 · low", "m-off": "M-8B Q4"}
    assert len({configs.variant(x, {}) for x in c.values()}) == 3   # so each heads a variant of its own


def test_archiving_the_file_archives_its_efforts(tmp_path):
    write(tmp_path, archive=True, archived="why", effort="high", efforts=["low"])
    assert {c["status"] for c in configs.load_all(tmp_path).values()} == {"archived"}
    assert configs.load_all(tmp_path, archived=False) == {}


def test_stating_the_effort_leaves_the_identity_as_it_was(tmp_path, monkeypatch):
    monkeypatch.setattr(configs, "file_sha256", lambda con, path, store=True: {"path": path, "size": 1, "sha256": "s", "hash_source": "t"})
    monkeypatch.setattr(engines.of(LLAMA).__class__, "files", lambda self, cfg: [("model", "/x/a.gguf")])
    write(tmp_path)
    before = db.config_hash("m", configs.resolve(None, configs.load_all(tmp_path)["m"]))
    write(tmp_path, effort="high", efforts=["low"])
    c = configs.load_all(tmp_path)
    assert db.config_hash("m", configs.resolve(None, c["m"])) == before
    assert db.setup_hash(configs.resolve(None, c["m-low"])) != db.setup_hash(configs.resolve(None, c["m"]))


@pytest.mark.parametrize("extra, says", [
    ({"efforts": ["low"]}, "needs `effort`"),
    ({"effort": "high", "efforts": ["low", "high"]}, "high is this file's own"),
    ({"effort": "high", "efforts": ["low", "low"]}, "twice"),
    ({"effort": "hard"}, "must be one of off, low, medium, high, xhigh, max"),
    ({"effort": False}, "quote it"),                       # yaml reads a bare off as no
    ({"effort": "high", "efforts": [False]}, "quote it"),
    ({"effort": "off"}, "it lets the model think"),
    ({"effort": "high", "args": ["--reasoning", "off"]}, "it answers without thinking"),
    ({"effort": "high", "request_extra": {"chat_template_kwargs": {"reasoning_effort": "low"}}}, "asks for low"),
])
def test_what_does_not_fit_is_an_error(tmp_path, extra, says):
    write(tmp_path, **extra)
    assert says in errors(tmp_path)


def test_a_config_that_does_not_think_says_off_and_makes_no_others(tmp_path):
    write(tmp_path, effort="off", args=["--reasoning", "off"])
    assert list(configs.load_all(tmp_path)) == ["m"]
    write(tmp_path, effort="off", args=["--reasoning", "off"], efforts=["low"])
    assert "answers without thinking" in errors(tmp_path)


@pytest.mark.parametrize("archive", [False, True])
def test_a_file_named_like_a_made_config_is_an_error(tmp_path, archive):
    write(tmp_path, effort="high", efforts=["low"])
    write(tmp_path, "m-low", archive=archive, **({"archived": "why"} if archive else {}))
    assert "m-low" in errors(tmp_path) and "efforts" in errors(tmp_path)


def test_a_made_off_beside_a_file_that_does_not_think_needs_one_preferred(tmp_path):
    write(tmp_path, effort="high", efforts=["off"])
    write(tmp_path, "m-nothink", args=["--reasoning", "off"])
    (tmp_path / "suites").mkdir()
    (tmp_path / "tasks").mkdir()
    assert any("m-nothink" in e and "m-off" in e and "all show as" in e for e in lint.check(tmp_path))


def test_a_study_starts_from_the_file_not_from_an_effort(tmp_path):
    write(tmp_path, effort="high", efforts=["low"])
    study = {"description": "d", "groups": {"g": {"base": "m-low"}}}
    cfgs = configs.load_all(tmp_path)
    errs = specs.check_study(study, names=(), configs=cfgs)
    assert any("m-low is an effort of m" in e for e in errs), errs
    study["groups"]["g"]["base"] = "m"
    assert not any("effort" in e for e in specs.check_study(study, names=(), configs=cfgs))
    assert "low" not in explore.variants(study, cfgs)


# ---------- the database, the queue and a run ----------

@pytest.fixture
def synced(tmp_path):
    """alpha states its effort and has one more; the database is synced."""
    root, path = F.synced(tmp_path)
    f = root / "configs" / "alpha.yaml"
    f.write_text(yaml.safe_dump({**yaml.safe_load(f.read_text()), "effort": "high", "efforts": ["low"]}))
    con = migrations.migrated(path)
    before = dict(con.execute("SELECT config, COUNT(*) FROM to_run GROUP BY config").fetchall())
    current = dict(con.execute("SELECT config, current_version_id FROM dim_config").fetchall())
    sync.run(con, root)
    yield root, con, before, current
    con.close()


def test_sync_writes_the_efforts_and_the_answers_stay_valid(synced):
    root, con, before, current = synced
    assert [tuple(r) for r in con.execute("SELECT name, effort, effort_of, thinking FROM config WHERE name LIKE 'alpha%' ORDER BY name")] == [
        ("alpha", "high", None, 1), ("alpha-low", "low", "alpha", 1)]
    assert con.execute("SELECT effort FROM config WHERE name = 'beta'").fetchone()[0] is None   # not stated
    after = dict(con.execute("SELECT config, COUNT(*) FROM to_run GROUP BY config").fetchall())
    assert {k: v for k, v in after.items() if k != "alpha-low"} == before
    now = dict(con.execute("SELECT config, current_version_id FROM dim_config").fetchall())
    assert {k: v for k, v in now.items() if k != "alpha-low"} == current
    db.upsert_config_version(con, "alpha-low", {"name": "alpha-low"}, label="unused")   # as its first run does
    v = dict(con.execute("SELECT config, variant FROM config_summary").fetchall())
    assert v["alpha-low"] == v["alpha"] + " · low"
    b = dict(con.execute("SELECT config, base_variant FROM config_summary").fetchall())
    assert b["alpha-low"] == b["alpha"] == v["alpha"]


def test_an_effort_taken_out_of_the_file_is_retired(synced):
    root, con, *_ = synced
    f = root / "configs" / "alpha.yaml"
    f.write_text(yaml.safe_dump({k: v for k, v in yaml.safe_load(f.read_text()).items() if k != "efforts"}))
    sync.run(con, root)
    assert dict(con.execute("SELECT name, retired FROM config WHERE name LIKE 'alpha%'").fetchall()) == {"alpha": 0, "alpha-low": 1}


def test_a_suite_with_an_effort_of_its_own_takes_no_further_effort(synced, monkeypatch):
    """The suite's effort wins over the config's (runner.build_request), so the answers would be the file's own again."""
    root, con, *_ = synced
    s = root / "suites" / "core.yaml"
    d = yaml.safe_load(s.read_text())
    s.write_text(yaml.safe_dump({**d, "params": {**d.get("params", {}), "reasoning_effort": "low"}}))
    (root / "suites" / "both.yaml").write_text(yaml.safe_dump({"description": "d", "collection": ["core", "extra"]}))
    sync.run(con, root)
    with pytest.raises(configs.CannotRun, match="core sets its own effort"):
        runner.run(con, root, "core", "alpha-low", dry_run=True)
    monkeypatch.setattr(runqueue, "ROOT", root)
    monkeypatch.setattr(runqueue, "start_worker", lambda: None)
    for suite in ("core", "both"):
        with pytest.raises(ValueError, match="core sets its own effort"):
            runqueue.add(suite, "alpha-low")


def test_the_queue_offers_the_efforts_and_a_broken_file_hides_only_its_own(synced, monkeypatch):
    root, *_ = synced
    monkeypatch.setattr(runqueue, "ROOT", root)
    assert runqueue.names("configs") == ["alpha", "alpha-low", *[n for n in runqueue.names("configs") if not n.startswith("alpha")]]
    (root / "configs" / "beta.yaml").write_text("a: [")
    assert {"alpha-low", "beta"} <= set(runqueue.names("configs"))
    write(root, "old", archive=True, archived="why", effort="high", efforts=["low"])
    assert not {"old", "old-low"} & set(runqueue.names("configs"))


# ---------- the shared board ----------

def test_the_board_puts_the_efforts_of_a_file_under_one_variant_lowest_first(client, dash, measured):  # noqa: F811
    set_config(dash, "alpha", label="X", vision=1, thinking=1, effort="xhigh")
    set_config(dash, "beta", label="X · low", vision=1, thinking=1, effort="low", effort_of="alpha")
    v = shared(client)["by_variant"]["variants"]
    assert [(e["name"], [(s["config"], s["effort"]) for s in e["settings"]]) for e in v] == [("X", [("beta", "low"), ("alpha", "xhigh")])]


def test_the_order_is_the_efforts_and_by_duration_when_one_is_not_known():
    def order(**effort):
        infos = {c: {"variant": "X", "base_variant": "X", "vision": 1, "model": "m", "thinking": e != "off", "effort": e}
                 for c, e in effort.items()}
        seconds = {"a": 9, "b": 1, "c": 5}
        return [s["config"] for s in combined._variants(infos, {c: seconds[c] for c in infos})[0]["settings"]]
    assert order(a="low", b="max", c="medium") == ["a", "c", "b"]
    assert order(a="off", b="max", c=None) == ["a", "b", "c"]
