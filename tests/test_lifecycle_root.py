"""One rule for where evalkit's data and repo files are (evalkit/paths.py): EVALKIT_ROOT, else the checkout. The
queue and the time estimates follow it like the command line does."""
import os
import subprocess
import sys
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[1]


def where(env_root):
    env = {k: v for k, v in os.environ.items() if k != "EVALKIT_ROOT"}
    if env_root:
        env["EVALKIT_ROOT"] = str(env_root)
    code = ("from evalkit import cli, estimate, runqueue; "
            "print(cli.root(), estimate.ROOT, estimate.DB, runqueue.ROOT, runqueue.QFILE, runqueue.LOCK, runqueue.LOGDIR)")
    out = subprocess.run([sys.executable, "-c", code], cwd=CHECKOUT, env={**env, "PYTHONPATH": str(CHECKOUT)},
                         capture_output=True, text=True, check=True).stdout.split()
    return [Path(p) for p in out]


def test_the_queue_and_the_estimates_use_evalkit_root(tmp_path):
    r = tmp_path / "root"
    assert where(r) == [r, r, r / "data" / "evalkit.sqlite", r, r / "data" / "run-queue.json",
                        r / "data" / "run-queue.lock", r / "data" / "logs"]


def test_without_evalkit_root_it_is_the_checkout():
    cli_root, est_root, _, queue_root, *_ = where(None)
    assert cli_root == est_root == queue_root == CHECKOUT
