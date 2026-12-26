"""One rule for where the repo root and the checkout are (evalkit/paths.py), and for the machine's values
(site.toml, read by evalkit/site_config.py): nothing else finds the root from __file__ or carries a machine value."""
import ast
from pathlib import Path

import pytest

from evalkit import paths, runner, structured

CHECKOUT = Path(__file__).resolve().parents[1]
# the files whose own location matters: paths.py (the one rule) and the dashboard's start-up line that puts this
# checkout's evalkit on sys.path before evalkit.paths can be imported
FILE_ALLOWED = {"evalkit/paths.py", "dashboard/server.py"}
LIVE_CODE = [*CHECKOUT.glob("evalkit/**/*.py"), *CHECKOUT.glob("dashboard/*.py"), *CHECKOUT.glob("tools/*.py")]


def test_only_paths_py_finds_the_root_from_file():
    found = {str(p.relative_to(CHECKOUT)) for p in LIVE_CODE if "__file__" in p.read_text()}
    assert found <= FILE_ALLOWED, f"__file__ outside {sorted(FILE_ALLOWED)}: {sorted(found - FILE_ALLOWED)}"


def test_the_checkout_is_the_folder_above_the_package():
    assert paths.CHECKOUT == CHECKOUT and paths.PACKAGE == CHECKOUT / "evalkit"


def test_a_request_body_reads_the_answer_formats_from_the_root(tmp_path, monkeypatch):
    """#12: build_request without a root used the checkout, so EVALKIT_ROOT was ignored."""
    seen = []
    monkeypatch.setattr(structured, "for_task", lambda root, spec, tv: seen.append(root) or {})
    monkeypatch.setenv("EVALKIT_ROOT", str(tmp_path))
    tv = {"system": None, "spec": "{}", "prompt": "Q", "files": "{}"}
    runner.build_request(tv, {}, {"max_tokens": 10})
    assert seen == [tmp_path]


@pytest.mark.parametrize("env_root", [None, "elsewhere"])
def test_root_is_evalkit_root_else_the_checkout(tmp_path, monkeypatch, env_root):
    if env_root:
        monkeypatch.setenv("EVALKIT_ROOT", str(tmp_path / env_root))
    else:
        monkeypatch.delenv("EVALKIT_ROOT", raising=False)
    assert paths.root() == (tmp_path / env_root if env_root else CHECKOUT)
    assert paths.db_path() == paths.root() / "data" / "evalkit.sqlite"


def test_a_machine_value_is_in_site_toml_only():
    """The default port, the disks, the hwmon chip names and the CUDA folder are written once: in site.toml
    (or a machine's own site.local.toml).
    Code may mention one in a docstring (a bare string statement) or a comment, never as a value."""
    numbers, texts = {5910}, ("/mnt/", "coretemp", "jc42", "models*.txt", ":5910", "/usr/local/cuda")
    for p in LIVE_CODE:
        tree = ast.parse(p.read_text())
        prose = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and id(n) not in prose:
                bad = n.value in numbers if isinstance(n.value, int) and not isinstance(n.value, bool) else \
                    isinstance(n.value, str) and any(s in n.value for s in texts)
                assert not bad, f"{p.relative_to(CHECKOUT)}:{n.lineno} {n.value!r}"
