"""Where evalkit's files are. CHECKOUT is the code that runs; root() is where the repo files (tasks, suites,
configs) and the data (data/evalkit.sqlite, the run queue, logs) are read from: EVALKIT_ROOT, else the checkout.
Every module takes the root from here."""
import os
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[1]


def root() -> Path:
    return Path(os.environ.get("EVALKIT_ROOT", CHECKOUT))


def db_path() -> Path:
    return root() / "data" / "evalkit.sqlite"
