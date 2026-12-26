"""A small evalkit history for the ledger tests: a repo root and a database at this code's schema.

`build(tmp_path)` returns (root, db path); `synced(tmp_path)` the same after `evalkit sync`. Each test process makes
each of the two once and copies it for every further call. The database holds answers that are superseded (by a
newer config version and by a later rerun), invalid, made by an older config version or task version, n/a for
their config, failed, imported, and graded, waiting for the judge or never graded. The ids below are the sample ids.
Other ledger tests import this module; the test at the end checks that the fixture has the shapes it promises.
"""
import json
import shutil
import sqlite3

import pytest
import yaml

import conftest
from evalkit import catalog, configs, db, migrations, structured, sync, tasks

MODELS = {"developers": {"lab": {"country": "BE"}},
          "models": {"textm": {"developer": "lab", "context_max": 8192, "modalities": ["text"]},
                     "visionm": {"developer": "lab", "context_max": 131072, "modalities": ["text", "image"]}}}
CONFIGS = {
    "alpha": {"engine": "external", "url": "http://127.0.0.1:9/v1", "served_model": "a",
              "info": {"model": "textm", "quant": "Q4", "context": 4096}, "sampling": {"temperature": 0.5}},
    "beta": {"engine": "external", "url": "http://127.0.0.1:9/v1", "served_model": "b",
             "info": {"model": "visionm", "quant": "Q8", "context": 32768}},
    "gamma": {"engine": "external", "url": "http://127.0.0.1:9/v1", "served_model": "g",
              "info": {"model": "textm", "quant": "Q2", "context": 8192}},
}
RUBRIC = "1. Mentions the moon.\nPass bar: item 1 met."
TASKS = {
    "math.add": {"prompt": "What is 2+2?", "answer_format": "answer_line", "expected": 4, "grader": {"type": "exact"}},
    "math.mul": {"prompt": "What is 2*3?", "answer_format": "answer_line", "expected": 6, "grader": {"type": "exact"}},
    "writing.essay": {"prompt": "Write about tides.", "grader": {"type": "judge", "rubric": RUBRIC}},
    "knowledge.capital": {"prompt": "Name the capital of France.", "reference": "Paris",
                          "grader": [{"type": "judge", "rubric": RUBRIC}, {"type": "regex", "pattern": "Paris"}]},
    "vision.count": {"prompt": "How many squares?", "image": "img.png", "answer_format": "answer_line",
                     "expected": 3, "grader": {"type": "exact"}},
    # 12,000 characters = 5,106 tokens + 1,000 for the reply: more than alpha's 4096-token context
    "long_context.doc": {"prompt": "x " * 6000 + "What is the code?", "answer_format": "answer_line",
                         "expected": 7, "grader": {"type": "exact"}},
    "math.old": {"prompt": "What is 1+1?", "answer_format": "answer_line", "expected": 2, "grader": {"type": "exact"}},
    "speed.probe": {"prompt": "Count to ten.", "grader": {"type": "regex", "pattern": "."}},
}
SUITES = {
    "core": {"tasks": ["math.add", "math.mul", "writing.essay", "knowledge.capital", "vision.count",
                       "long_context.doc", "math.old"], "reps": 2, "params": {"max_tokens": 100}},
    # the same params as core: its answers are core's answers
    "extra": {"tasks": ["math.add", "math.mul"], "reps": 1, "params": {"max_tokens": 100}},
    "speed": {"tasks": ["speed.probe"], "reps": 1, "grade": False, "params": {"max_tokens": 50}},
    "both": {"collection": ["core", "extra"]},
    "everything": {"collection": ["both", "speed"]},
}
URLERROR = "URLError: <urlopen error [Errno 111] Connection refused>"
HTTP500 = "HTTPError: HTTP Error 500: Internal Server Error"
HARNESS_DOWN = "error: <urlopen error [Errno 111] Connection refused>"
INVALID_SEED = "rep>1 ran with the rep-1 seed (fixed in evalkit 2026-12-13)"
IMPORTED = "imported:h2h-rounds-2-3"


def write_root(root):
    (root / "models.yaml").write_text(yaml.safe_dump(MODELS))
    (root / "configs").mkdir(parents=True)
    for name, c in CONFIGS.items():
        (root / "configs" / f"{name}.yaml").write_text(yaml.safe_dump(c))
    (root / "judging").mkdir()
    (root / "judging" / "RULES.md").write_text("the judging rules")   # judge_cc's version hashes it
    (root / "suites").mkdir()
    for name, s in SUITES.items():
        (root / "suites" / f"{name}.yaml").write_text(yaml.safe_dump({"description": f"suite {name}", **s}))
    for tid, spec in TASKS.items():
        folder = root / "tasks" / tid.replace(".", "/")
        folder.mkdir(parents=True)
        (folder / "task.yaml").write_text(yaml.safe_dump({"id": tid, **spec}))
        if spec.get("image"):
            (folder / spec["image"]).write_bytes(b"\x89PNG fake")


def _row(con, table, **cols):
    return con.execute(f"INSERT INTO {table}({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                       list(cols.values())).lastrowid


def stored_spec(name, **kw):
    """A config's resolved setup, as configs.resolve writes it."""
    c = {**CONFIGS[name], **kw, "name": name}
    return {"name": name, "engine": "external", "url": c["url"], "served_model": c["served_model"],
            "sampling": c.get("sampling", {}), "request_extra": {}}


def build(tmp_path):
    """The repo root and the database file, at this code's schema, not yet synced."""
    return _copy("built", tmp_path, _build)


def synced(tmp_path):
    """build's root and database after `evalkit sync`."""
    def make(d):
        root, path = _build(d)
        con = migrations.migrated(path)
        sync.run(con, root, log=lambda *a: None)
        con.close()
        return root, path
    return _copy("synced", tmp_path, make)


_TEMPLATES = {}   # kind: the root this test process made first; the database holds no path, so copies stay valid


def _copy(kind, tmp_path, make):
    if kind not in _TEMPLATES:
        with pytest.MonkeyPatch.context() as mp:   # made the same whatever the test that comes first has set
            mp.delenv("EVALKIT_ROOT", raising=False)
            _TEMPLATES[kind] = make(conftest.TMP.mktemp(f"ledger-{kind}"))[0]
    root = tmp_path / "root"
    shutil.copytree(_TEMPLATES[kind], root)
    return root, root / "data" / "evalkit.sqlite"


def _build(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    write_root(root)
    path = root / "data" / "evalkit.sqlite"
    path.parent.mkdir()
    con = migrations.migrated(path)

    old_yaml = root / "tasks" / "math" / "old" / "task.yaml"
    tasks.sync(con, root)
    tv_old1 = con.execute("SELECT id FROM task_version WHERE task_id='math.old'").fetchone()[0]
    old_yaml.write_text(yaml.safe_dump({"id": "math.old", **TASKS["math.old"], "prompt": "What is 1+1, exactly?"}))
    current = tasks.sync(con, root)
    all_tasks = tasks.discover(root)
    catalog.sync_models(con, root)
    catalog.sync_tasks(con, root, all_tasks)
    catalog.sync_suites(con, root, all_tasks, current, log=lambda *a: None)

    cfgs = configs.load_all(root)
    t = 1_000_000.0
    models = configs.load_models(root)
    cid = {}
    for n, c in CONFIGS.items():
        cid[n] = _row(con, "config", name=n, created_at=t, label=n)
        catalog.set_config_support(con, n, cfgs[n], models)
    model_id = dict(con.execute("SELECT name, id FROM model").fetchall())

    def version(name, v, spec, imported=False, info=None, current=False):
        info = info or CONFIGS[name]["info"]
        vid = _row(con, "config_version", config_id=cid[name], version=v, hash=db.config_hash(name, spec),
                   spec=db.jdump(spec), created_at=t + v, is_current=int(current),
                   provenance=IMPORTED if imported else db.NATIVE)
        _row(con, "config_version_info", config_version_id=vid, model_id=model_id[info["model"]],
             quant=info["quant"], engine="imported" if imported else "external",
             context=info.get("context"))
        return vid

    imported_spec = lambda name: {"name": name, "engine": "imported", "note": f"November import, {name}"}
    cv = {"alpha1": version("alpha", 1, imported_spec("alpha"), imported=True),
          "alpha2": version("alpha", 2, stored_spec("alpha", sampling={"temperature": 0.7})),
          "alpha3": version("alpha", 3, configs.resolve(con, cfgs["alpha"], store=False), current=True),
          "beta1": version("beta", 1, configs.resolve(con, cfgs["beta"], store=False), current=True),
          "gamma1": version("gamma", 1, imported_spec("gamma"), imported=True, current=True)}
    env = _row(con, "environment", hash="env", spec="{}", created_at=t)
    tv = dict(current)
    tv["math.old@1"] = tv_old1
    sv = {r["suite"]: r for r in con.execute("SELECT * FROM suite_version")}
    core, speed = sv["core"], sv["speed"]
    runs = {}

    def run(key, suite, cfg, started):
        runs[key] = _row(con, "run", suite=suite["suite"], config_version_id=cv[cfg],
                         environment_id=env, params_hash=suite["params_hash"], started_at=started,
                         finished_at=started + 50, status="done", suite_version_id=suite["id"])

    run("alpha1", core, "alpha1", t + 10)
    run("alpha2", core, "alpha2", t + 100)
    run("alpha3", core, "alpha3", t + 200)
    run("beta1", core, "beta1", t + 300)
    run("gamma1", core, "gamma1", t + 400)
    run("alpha3s", speed, "alpha3", t + 500)
    run("beta1s", speed, "beta1", t + 600)
    tvrow = {k: con.execute("SELECT * FROM task_version WHERE id=?", (v,)).fetchone() for k, v in tv.items()}
    specs = {k: configs.resolve(con, cfgs[k], store=False) for k in CONFIGS}

    def sample(sid, run_key, cfg, task, rep, status="ok", content=None, grammar=True, error_kind=None,
               error_detail=None, tokens=20, tps=40.0, wall=1.0, vram=1000, finish="stop", suite=core,
               started=None, superseded_by=None, superseded_note=None, invalid_code=None, invalid_note=None):
        req = {"messages": [{"role": "user", "content": "..."}]}
        if grammar:
            req.update(structured.for_task(root, specs[cfg[:-1]], tvrow[task]))
        _row(con, "sample", id=sid, run_id=runs[run_key], task_version_id=tv[task], config_version_id=cv[cfg],
             params_hash=suite["params_hash"], params=suite["params"], rep=rep, status=status,
             error_kind=error_kind, error_detail=error_detail, superseded_by=superseded_by,
             superseded_note=superseded_note, invalid_code=invalid_code, invalid_note=invalid_note,
             request=json.dumps(req), content=content, finish_reason=finish if status != "error" else None,
             started_at=started or (t + sid), duration_s=wall, prompt_tokens=50, gen_tokens=tokens, gen_tps=tps,
             vram_peak_mib=vram, gpu_energy_j=wall * 100 if tps and wall else None)

    def grade(sid, grader, score, passed, at=0):
        _row(con, "grade", sample_id=sid, grader=grader, grader_version=f"{grader}-v1", score=score,
             passed=passed, details="{}", created_at=t + 1000 + sid + at)

    imp = dict(tokens=None, tps=None, wall=None, vram=None)
    # alpha: an imported version (v1), an older setup (v2) and the current one (v3)
    sample(1, "alpha1", "alpha1", "vision.count", 1, content="ANSWER: 3", grammar=False, **imp)  # n/a: no vision
    grade(1, "exact", 1.0, 1)
    sample(2, "alpha1", "alpha1", "math.add", 1, content="ANSWER: 3", grammar=False, **imp)  # older than 5
    grade(2, "original_grade", 0.0, 0); grade(2, "exact", 0.0, 0, at=1)
    sample(3, "alpha2", "alpha2", "math.mul", 1, content="ANSWER: 6", tokens=30, tps=30.0)   # older config version
    grade(3, "exact", 1.0, 1)
    sample(5, "alpha3", "alpha3", "math.add", 1, content="ANSWER: 4")
    grade(5, "exact", 1.0, 1)
    sample(4, "alpha2", "alpha2", "math.add", 1, content="ANSWER: 4",
           superseded_by=5, superseded_note="superseded by sample 5: config v2 -> v3")
    grade(4, "exact", 1.0, 1)
    sample(7, "alpha3", "alpha3", "math.add", 2, content="ANSWER: 5", tokens=40, tps=50.0, vram=1200)
    grade(7, "exact", 0.0, 0)
    sample(6, "alpha3", "alpha3", "math.add", 2, content="4", grammar=False,
           superseded_by=7, superseded_note="superseded by sample 7: answer format now enforced (structured output)")
    grade(6, "exact", 0.0, 0)
    sample(8, "alpha3", "alpha3", "math.mul", 2, status="error", error_kind="server_down", error_detail=URLERROR,
           tokens=None, tps=None)
    sample(9, "alpha3", "alpha3", "math.mul", 2, content="ANSWER: 6",
           invalid_code="seed_reused", invalid_note=INVALID_SEED)
    grade(9, "exact", 1.0, 1)
    sample(10, "alpha3", "alpha3", "writing.essay", 1, content="The moon pulls.", grammar=False)  # awaits the judge
    sample(11, "alpha3", "alpha3", "writing.essay", 2, content="The moon pulls the sea.", grammar=False)
    grade(11, "judge", 0.8, 1)                                  # pass bar met, score below 1
    sample(12, "alpha3", "alpha3", "knowledge.capital", 1, content="Paris", grammar=False)
    grade(12, "regex", 1.0, 1); grade(12, "judge", 0.5, 0, at=1)   # the judge comes first in the spec
    sample(13, "alpha3", "alpha3", "knowledge.capital", 2, content="Paris", grammar=False)
    grade(13, "regex", 1.0, 1)
    sample(14, "alpha3", "alpha3", "math.old@1", 1, content="ANSWER: 2", grammar=False)   # older task version
    grade(14, "exact", 1.0, 1)
    sample(15, "alpha3", "alpha3", "math.old", 2, content="2", grammar=False)
    grade(15, "exact", 0.0, 0)
    sample(16, "alpha3", "alpha3", "math.old", 1, status="error", error_kind="server_down", error_detail=HTTP500,
           tokens=None, tps=None)
    sample(17, "alpha3s", "alpha3", "speed.probe", 1, content="1 2 3", grammar=False, suite=speed, tokens=200,
           tps=60.0, wall=4.0)
    # beta: one current version, everything answered
    for sid, task, rep, score in ((20, "math.add", 1, 1.0), (21, "math.add", 2, 1.0), (22, "math.mul", 1, 0.0),
                                  (23, "math.mul", 2, 1.0), (27, "vision.count", 1, 1.0),
                                  (28, "vision.count", 2, 0.0), (29, "long_context.doc", 1, 1.0),
                                  (31, "math.old", 1, 1.0)):
        sample(sid, "beta1", "beta1", task, rep, content=f"ANSWER: {int(score)}", tokens=100, tps=20.0, vram=3000)
        grade(sid, "exact", score, int(score))
    sample(24, "beta1", "beta1", "writing.essay", 1, content="Tides.", grammar=False, tokens=100, tps=20.0)
    grade(24, "judge", 0.6, 0)
    sample(25, "beta1", "beta1", "writing.essay", 2, content="Moon.", grammar=False, tokens=100, tps=20.0)
    grade(25, "judge", 0.9, 1)
    sample(26, "beta1", "beta1", "knowledge.capital", 1, content="Paris", grammar=False, tokens=100, tps=20.0)
    grade(26, "regex", 1.0, 1)                                  # the judge has not graded it yet
    sample(30, "beta1", "beta1", "long_context.doc", 2, status="error", error_kind="server_down",
           error_detail=HARNESS_DOWN, tokens=None, tps=None)
    sample(32, "beta1s", "beta1", "speed.probe", 1, content="1 2", grammar=False, suite=speed, tokens=100,
           tps=25.0, wall=4.0)
    # gamma: imported answers only, without measurements
    sample(40, "gamma1", "gamma1", "math.add", 1, content="ANSWER: 4", grammar=False, **imp)
    grade(40, "original_grade", 1.0, 1); grade(40, "exact", 1.0, 1, at=1)
    sample(41, "gamma1", "gamma1", "math.mul", 1, content="ANSWER: 5", grammar=False, tokens=30, tps=20.0, wall=None,
           vram=None)
    grade(41, "original_grade", 0.0, 0); grade(41, "exact", 0.0, 0, at=1)
    sample(42, "gamma1", "gamma1", "writing.essay", 1, content="Tides.", grammar=False, **imp)
    grade(42, "original_grade", 0.5, 0)
    con.commit()
    con.close()
    return root, path


def test_the_fixture_holds_the_live_shapes(tmp_path):
    root, path = build(tmp_path)
    con = sqlite3.connect(path)
    status = dict(con.execute("SELECT status, COUNT(*) FROM sample GROUP BY status").fetchall())
    assert status == {"ok": 30, "error": 3}
    notes = [r[0] for r in con.execute(
        "SELECT superseded_note FROM sample WHERE superseded_by IS NOT NULL ORDER BY id")]
    assert notes == ["superseded by sample 5: config v2 -> v3",
                     "superseded by sample 7: answer format now enforced (structured output)"]
    assert con.execute("SELECT COUNT(*) FROM task_version WHERE task_id = 'math.old'").fetchone()[0] == 2
    assert con.execute("SELECT invalid_code FROM sample WHERE id = 9").fetchone()[0] == "seed_reused"
