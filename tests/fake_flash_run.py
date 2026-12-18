#!/usr/bin/env python3
"""Stub of QEngine's flash_run_q35 in its teacher-forced mode (FLASH_TF), for scoring tests. FLASH_TF names a file
with a sequence per line, `N:id,id,...`; for each, the last N tokens are rows (at most all but the first), and each
row's log-softmax over the vocabulary (float32) goes to FLASH_TF_OUT, row after row. The model is fake_model.

STUB_RECORD: a file that gets {"argv", "env"} (JSON). STUB_FAIL_AFTER=k: exit 1 after k rows. STUB_SHORT=1: one row
fewer than asked, and exit 0."""
import json
import os
import struct
import sys

import fake_model

if os.environ.get("STUB_RECORD"):
    with open(os.environ["STUB_RECORD"], "w") as f:
        json.dump({"argv": sys.argv[1:], "env": {k: v for k, v in os.environ.items() if k.startswith(("FLASH_", "QE_"))}}, f)
fail_after = int(os.environ.get("STUB_FAIL_AFTER", "-1"))
rows = []
with open(os.environ["FLASH_TF"]) as f:
    for line in f:
        n, ids = line.strip().split(":")
        ids = [int(x) for x in ids.split(",")]
        n = min(int(n), len(ids) - 1)
        rows += [ids[:i + 1] for i in range(len(ids) - n, len(ids))]
if os.environ.get("STUB_SHORT") == "1":
    rows = rows[:-1]
with open(os.environ["FLASH_TF_OUT"], "wb") as out:
    for i, context in enumerate(rows):
        if i == fail_after:
            sys.exit(1)
        out.write(struct.pack(f"<{fake_model.VOCAB}f", *fake_model.logsoftmax(context)))
print(f"teacher-forced: 1 sequences, {len(rows)} rows in 0.1 s")
