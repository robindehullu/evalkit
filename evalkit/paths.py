"""Where evalkit's files are, found here and nowhere else. CHECKOUT is the code that runs (PACKAGE is its evalkit
folder); root() is where the repo files (tasks, suites, configs) and the data (data/evalkit.sqlite, the run queue,
logs) are read from: EVALKIT_ROOT, else the checkout. Every module takes the root and the checkout from here.

The machine's own values (ports, disks, sensor names) are in site.toml, read by evalkit/site_config.py."""
import os
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
CHECKOUT = PACKAGE.parent


def root() -> Path:
    return Path(os.environ.get("EVALKIT_ROOT", CHECKOUT))


def db_path() -> Path:
    return root() / "data" / "evalkit.sqlite"
