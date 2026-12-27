"""site.toml (defaults), site.local.toml (this machine's values) and the one module that reads them
(evalkit/site_config.py)."""
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from dashboard import queue_api
from evalkit import adopt, configs, db, explore, parallel, paths, runqueue, site_config, sync
from evalkit.code_state import code_state

CHECKOUT = Path(__file__).resolve().parents[1]
REPO_SITE = (CHECKOUT / "site.toml").read_text()


def site_at(root: Path, **replace) -> Path:
    """A root with the repo's site.toml, each `old` text of `replace` swapped for its new one."""
    text = REPO_SITE
    for old, new in replace.items():
        assert old in text, old
        text = text.replace(old, new)
    root.mkdir(parents=True, exist_ok=True)
    (root / "site.toml").write_text(text)
    return root


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("EVALKIT_ROOT", str(tmp_path / "root"))
    return tmp_path / "root"


def test_the_repo_site_toml_holds_defaults_for_any_machine():
    s = site_config.parse(REPO_SITE)
    assert (s.server_host, s.server_port) == ("127.0.0.1", 5910)
    assert (s.dashboard_port, s.disks) == (8002, ("/",))
    assert (s.hwmon_cpu, s.hwmon_ssd, s.hwmon_ram) == ("coretemp", "nvme", "jc42")
    assert s.telemetry_url == "http://127.0.0.1:8428"
    assert s.model_hash_lists == ()
    assert s.cuda_home == "/usr/local/cuda"
    assert s.backup_dir == ""
    assert s.files_dir == ""


def test_a_root_without_site_toml_uses_the_checkouts(root):
    assert site_config.path() == CHECKOUT / "site.toml"


def test_site_local_toml_replaces_only_the_keys_it_names(root):
    site_at(root)
    (root / "site.local.toml").write_text('[dashboard]\ndisks = ["/", "/data"]\n')
    s = site_config.get()
    assert (s.disks, s.dashboard_port, s.server_port) == (("/", "/data"), 8002, 5910)


def test_an_edited_or_removed_site_local_toml_is_read_again(root):
    site_at(root)
    local = root / "site.local.toml"
    local.write_text("[dashboard]\nport = 8003\n")
    assert site_config.get().dashboard_port == 8003
    local.write_text("[dashboard]\nport = 18004\n")
    assert site_config.get().dashboard_port == 18004
    local.unlink()
    assert site_config.get().dashboard_port == 8002


@pytest.mark.parametrize("text,message", [
    ("[dashboard]\nprot = 8003", r"site.local.toml: \[dashboard\] unknown key prot"),
    ("[dashbord]\nport = 8003", r"site.local.toml: unknown table \[dashbord\]"),
    ('[dashboard]\nport = "8003"', r"site.local.toml: \[dashboard\] port must be a int"),
    ("dashboard = 1", r"site.local.toml: missing table \[dashboard\]"),
])
def test_a_wrong_site_local_toml_is_a_site_error_not_a_default(root, text, message):
    site_at(root)
    (root / "site.local.toml").write_text(text)
    with pytest.raises(site_config.SiteError, match=message):
        site_config.get()


def test_git_ignores_site_local_toml():
    assert "site.local.toml" in (CHECKOUT / ".gitignore").read_text().split()


def test_the_roots_site_toml_wins_over_the_checkouts(root):
    site_at(root, **{"default_port = 5910": "default_port = 7001"})
    assert site_config.path() == root / "site.toml"
    assert site_config.get().server_port == 7001


def test_no_site_toml_anywhere_is_an_error(root, monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "CHECKOUT", tmp_path / "no-checkout")
    with pytest.raises(site_config.SiteError, match="no site.toml"):
        site_config.get()


def test_an_edited_file_is_read_again(root):
    site_at(root)
    assert site_config.get().dashboard_port == 8002
    site_at(root, **{"port = 8002": "port = 8003"})
    assert site_config.get().dashboard_port == 8003


@pytest.mark.parametrize("old,new,message", [
    ("default_port = 5910", "", r"\[server\] missing key default_port"),
    ("default_port = 5910", 'default_port = "5910"', r"default_port must be a int"),
    ("default_port = 5910", "default_port = true", r"default_port must be a int"),
    ("default_port = 5910", "default_port = 5910\nport = 1", r"\[server\] unknown key port"),
    ('disks = ["/"]', 'disks = ["/", 3]', r"disks must be a list of strings"),
    ("[hwmon]", "[hwmons]", r"unknown table \[hwmons\].*missing table \[hwmon\]"),
    ("[models]", "[models]\nextra = 1\n[unknown]", r"unknown table \[unknown\]"),
    ('cpu = "coretemp"', 'cpu = coretemp', r"site.toml"),
])
def test_a_wrong_file_is_a_site_error_not_a_default(old, new, message):
    with pytest.raises(site_config.SiteError, match=message):
        site_config.parse(REPO_SITE.replace(old, new), "site.toml")


def test_a_config_without_a_port_gets_the_site_port_and_host(root):
    site_at(root, **{"default_port = 5910": "default_port = 7001", 'host = "127.0.0.1"': 'host = "10.0.0.2"'})
    cfg = {"name": "x", "engine": "command", "command": ["srv"]}
    assert configs.resolve(None, cfg)["launch"]["argv"] == ["srv", "--host", "10.0.0.2", "--port", "7001"]
    cfg["port"] = 5999
    assert configs.resolve(None, cfg)["launch"]["argv"][-1] == "5999"


def test_the_default_site_gives_this_argv(root):
    site_at(root)
    cfg = {"name": "x", "engine": "command", "command": ["srv", "-m", "x"]}
    assert configs.resolve(None, cfg)["launch"]["argv"] == ["srv", "-m", "x", "--host", "127.0.0.1", "--port", "5910"]


def test_the_known_hashes_come_from_the_lists_site_toml_names(root, tmp_path):
    (tmp_path / "lists").mkdir()
    (tmp_path / "lists" / "models-a.txt").write_text("x a.gguf 10 aaa\nnot a line\n")
    (tmp_path / "lists" / "models-b.txt").write_text("x b.gguf 20 bbb\n")
    site_at(root, **{'hash_lists = []': f'hash_lists = ["{tmp_path}/lists/models-*.txt"]'})
    assert configs._known_hashes() == {"a.gguf": (10, "aaa"), "b.gguf": (20, "bbb")}


def test_the_default_port_and_host_are_no_part_of_a_config_version(root):
    """Where a server listens changes no answer: another default port or host makes no new version and no sync due."""
    cfg = {"name": "x", "engine": "command", "command": ["srv"]}
    site_at(root)
    before, spec = sync.fingerprint(root), configs.resolve(None, cfg)
    site_at(root, **{"default_port = 5910": "default_port = 7001", 'host = "127.0.0.1"': 'host = "10.0.0.2"'})
    now = configs.resolve(None, cfg)
    assert now["launch"]["argv"] != spec["launch"]["argv"] and db.setup_hash(now) == db.setup_hash(spec)
    assert sync.fingerprint(root) == before


def test_a_sync_is_not_due_for_a_site_value_no_config_version_depends_on(root):
    """A comment, the dashboard port and disks, the hwmon names and the model lists change nothing a sync writes: a
    queued run must not fail with SyncDue for them."""
    site_at(root)
    before = sync.fingerprint(root)
    site_at(
        root,
        **{
            "[dashboard]": "# a comment\n[dashboard]",
            "port = 8002": "port = 8003",
            'cpu = "coretemp"': 'cpu = "k10temp"',
            'hash_lists = []': 'hash_lists = ["~/models/other*.txt"]',
        },
    )
    assert sync.fingerprint(root) == before


def test_a_run_made_with_a_changed_site_toml_is_recorded_as_dirty(tmp_path):
    repo = tmp_path / "checkout"
    (repo / "evalkit").mkdir(parents=True)
    (repo / "evalkit" / "x.py").write_text("x = 1\n")
    (repo / "site.toml").write_text(REPO_SITE)
    git = ["git", "-C", str(repo)]
    for args in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "1"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    assert code_state(repo)["dirty"] == 0
    (repo / "site.toml").write_text(REPO_SITE.replace("5910", "5911"))
    assert code_state(repo)["dirty"] == 1


# ---------- [files] dir: configs, studies and parallel tests in a folder of their own ----------

CONFIG = {"description": "d", "engine": "external", "url": "http://127.0.0.1:1/v1", "served_model": "m"}


def write(p: Path, data):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(data))


@pytest.fixture
def own_folder(root, tmp_path, monkeypatch):
    """A root with the config `example`, and site.local.toml naming a folder with `mine`, `old` (archived), a study
    and a parallel test."""
    monkeypatch.setattr(runqueue, "ROOT", root)
    site_at(root)
    write(root / "configs" / "example.yaml", CONFIG)
    d = tmp_path / "own"
    write(d / "configs" / "mine.yaml", CONFIG)
    write(d / "configs" / "archive" / "old.yaml", {**CONFIG, "archived": "beaten by mine"})
    write(d / "explore" / "tune.yaml", {"groups": {"g": {"base": "mine"}}})
    write(d / "parallel" / "pair.yaml", {"description": "d"})
    (root / "site.local.toml").write_text(f'[files]\ndir = "{d}"\n')
    return d


def test_configs_studies_and_parallel_tests_come_from_the_folder_site_local_toml_names(root, own_folder):
    assert set(configs.load_all(root)) == {"mine", "old"}
    assert set(explore.load_all(root, check=False)) == {"tune"}
    assert set(parallel.load_all(root, check=False)) == {"pair"}
    assert [runqueue.names(k) for k in ("configs", "explore", "parallel")] == [["mine"], ["tune"], ["pair"]]
    assert adopt.config_file(root, "mine") == own_folder / "configs" / "mine.yaml"
    with pytest.raises(adopt.Refused, match="config old is archived"):
        adopt.config_file(root, "old")


def test_a_config_edited_in_the_folder_makes_a_sync_and_an_estimate_due(root, own_folder):
    before, estimate = sync.fingerprint(root), queue_api.fingerprint(root, root / "none.sqlite")
    write(own_folder / "configs" / "mine.yaml", {**CONFIG, "description": "edited"})
    assert [k for k, v in sync.fingerprint(root).items() if v != before[k]] == ["configs"]
    assert queue_api.fingerprint(root, root / "none.sqlite") != estimate


def test_moving_the_files_to_a_folder_makes_no_sync_due(root, own_folder):
    before = sync.fingerprint(root)
    (root / "configs" / "example.yaml").unlink()
    shutil.copytree(own_folder, root, dirs_exist_ok=True)
    (root / "site.local.toml").unlink()
    assert sync.fingerprint(root) == before


@pytest.mark.parametrize("make", [False, True])
def test_a_folder_without_configs_is_an_error_not_an_empty_list(root, tmp_path, make):
    """An empty list would make the next sync retire every config."""
    site_at(root)
    if make:
        (tmp_path / "gone").mkdir()
    (root / "site.local.toml").write_text(f'[files]\ndir = "{tmp_path}/gone"\n')
    with pytest.raises(site_config.SiteError, match="gone"):
        configs.load_all(root)


def test_a_root_without_site_toml_reads_its_own_files_whatever_the_checkout_says(root, own_folder, tmp_path, monkeypatch):
    """The other site values fall back to the checkout's; this one must not, or a test's root reads the user's configs."""
    monkeypatch.setattr(paths, "CHECKOUT", root)
    write(tmp_path / "bare" / "configs" / "b.yaml", CONFIG)
    assert set(configs.load_all(tmp_path / "bare")) == {"b"}
