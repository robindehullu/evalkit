"""Read-only commands and --dry-run change nothing: not a row, not a view, not a migration. The database file is in
DELETE journal mode here, so any write would change its bytes."""
import hashlib
import shutil
from pathlib import Path

import pytest
import yaml

from evalkit import cli, db, migrations, sync
from test_ledger_fixture import build

READ_ONLY = [
    ["lint"],
    ["list", "tasks"], ["list", "suites"], ["list", "configs"], ["list", "runs"],
    ["report", "-s", "core"], ["report", "-s", "both", "--by", "task"], ["report", "-s", "core", "--all-versions"],
    ["show", "1"],
    ["run", "-s", "core", "-c", "alpha", "--dry-run"],
    ["run", "-s", "core", "-c", "alpha", "--dry-run", "--reps", "3"],   # a suite version the database does not have
    ["run", "-s", "both", "-c", "gamma", "--dry-run"],
    ["run", "-s", "both", "-c", "alpha", "--dry-run", "--reps", "3"],   # two members need a new suite version
    ["grade", "--dry-run"],
    ["judge", "status"],
    ["corrections"],
    ["explore", "grid", "--dry-run"],
    ["explore", "--report"],
    ["migrate", "--status"],
]


@pytest.fixture(scope="module")
def frozen(tmp_path_factory):
    root, path = build(tmp_path_factory.mktemp("ro"))
    (root / "configs" / "base.yaml").write_text(yaml.safe_dump(
        {"engine": "llama-server", "build": "/none/llama-server", "model": {"file": "/none/m.gguf"}}))
    for name in ("SKILL.md", "RULES.md"):
        shutil.copy(Path(__file__).parents[1] / "judging" / name, root / "judging" / name)
    (root / "explore").mkdir()
    (root / "explore" / "grid.yaml").write_text(yaml.safe_dump(
        {"description": "a grid", "groups": {"g": {"base": "base"}},
         "axes": {"kv": {"f16": None, "q8": {"settings": {"kv": "q8_0"}}}}}))
    con = migrations.migrated(path)
    sync.run(con, root, log=lambda *a: None)
    con.execute("PRAGMA journal_mode=DELETE")
    con.close()
    return root, path


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest(), sorted(p.name for p in path.parent.iterdir())


@pytest.mark.parametrize("argv", READ_ONLY, ids=" ".join)
def test_a_read_only_command_changes_nothing(frozen, argv, monkeypatch, capsys):
    root, path = frozen
    monkeypatch.setenv("EVALKIT_ROOT", str(root))
    before = digest(path)
    try:
        cli.main(argv)
    except SystemExit as e:   # lint exits nonzero on the fixture's names; that is not this test's business
        assert argv == ["lint"], (argv, e)
    assert digest(path) == before
    capsys.readouterr()


def test_a_dry_run_works_while_a_sync_is_due_and_changes_nothing(frozen, monkeypatch, capsys):
    root, path = frozen
    cfg = root / "configs" / "alpha.yaml"
    text = cfg.read_text()
    cfg.write_text(yaml.safe_dump({**yaml.safe_load(text), "sampling": {"temperature": 0.3}}))
    monkeypatch.setenv("EVALKIT_ROOT", str(root))
    before = digest(path)
    try:
        con = db.connect(path, readonly=True)
        assert sync.due(con, root) == ["configs"]
        con.close()
        cli.main(["run", "-s", "core", "-c", "alpha", "--dry-run"])
        out = capsys.readouterr().out
        assert "a sync is due" in out and "a new version, stored when it runs" in out
    finally:
        cfg.write_text(text)
    assert digest(path) == before


def test_a_read_only_command_on_a_database_behind_the_code_says_to_migrate(tmp_path, monkeypatch):
    root, path = build(tmp_path)
    raw = __import__("sqlite3").connect(path)
    raw.execute("PRAGMA journal_mode=DELETE")
    raw.execute("UPDATE meta SET value = '11' WHERE key = 'schema_version'")
    raw.commit()
    raw.close()
    monkeypatch.setenv("EVALKIT_ROOT", str(root))
    before = digest(path)
    with pytest.raises(SystemExit, match="schema 11.*evalkit migrate"):
        cli.main(["report", "-s", "core"])
    with pytest.raises(SystemExit, match="schema 11.*evalkit migrate"):
        cli.main(["run", "-s", "core", "-c", "alpha", "--dry-run"])
    assert digest(path) == before
