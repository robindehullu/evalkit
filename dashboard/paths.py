"""Where the dashboard runs and which root it works on: one definition for server.py and queue_api.py.
CODE is the checkout this file is in (the evalkit package it imports); ROOT is the root whose database, configs and
queue it shows (EVALKIT_ROOT, as `evalkit` itself resolves it)."""
import os
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
ROOT = Path(os.environ.get("EVALKIT_ROOT", CODE))
