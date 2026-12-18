#!/usr/bin/env python3
"""Stub of Strata's engine in its stdin protocol (`strata --serve ...`), for scoring tests: READY, then a request per
line, `GEN <n> <id,id,...>`, answered `T <id>` and `DONE ...`; `QUIT` ends it. Like the real one, a request whose new
tokens (those its prompt cache does not hold) number at most --short-read is read through the verify windows, which
append a row per token to the file STRATA_LOGPOS names (position, the token after it, its log p, argmax, ..., then
STRATA_LOGPOS_TOPK `id:logp` fields); a longer one goes through the batched path and writes nothing. As the real one
(engine 0.1.84), it reuses a cached prompt only when the new prompt extends it, never a part of a longer one: the
last request's prompt, or, unless `--conversation-cache-mib 0`, the longest of every earlier prompt it parked in its
conversation cache. The model is fake_model.

STUB_RECORD: a file that gets {"argv", "env"} at the start and {"gen": prompt length, "cached": tokens reused} per
request (JSON lines). STUB_DROP: a position whose row is never written."""
import json
import os
import sys

import fake_model

argv = sys.argv[1:]
short_read = int(argv[argv.index("--short-read") + 1]) if "--short-read" in argv else 64
logpos, topk = os.environ.get("STRATA_LOGPOS"), int(os.environ.get("STRATA_LOGPOS_TOPK", "0"))
drop = int(os.environ.get("STUB_DROP", "-1"))
record = os.environ.get("STUB_RECORD")


def note(x):
    if record:
        with open(record, "a") as f:
            f.write(json.dumps(x) + "\n")


note({"argv": argv, "env": {k: v for k, v in os.environ.items() if k.startswith("STRATA_")}})
print("READY 8192 stop hold holdb", flush=True)
conversations = "--conversation-cache-mib" not in argv or argv[argv.index("--conversation-cache-mib") + 1] != "0"
cache, parked = [], []
for line in sys.stdin:
    line = line.strip()
    if line == "QUIT":
        break
    _, n, ids = line.split(" ", 2)
    ids = [int(x) for x in ids.split(",")]
    cached = max((len(c) for c in [cache, *parked] if len(c) < len(ids) and ids[:len(c)] == c), default=0)
    note({"gen": len(ids), "cached": cached})
    if logpos and len(ids) - cached <= short_read:
        with open(logpos, "a") as f:
            for p in range(cached, len(ids) - 1):   # the last token's next one is not in the prompt
                if p == drop:
                    continue
                lps = fake_model.logsoftmax(ids[:p + 1])
                order = fake_model.ranked(lps)
                t, top = ids[p + 1], order[0]
                f.write(f"{p}\t{t}\t{lps[t]:.9f}\t{top}\t{lps[top]:.9f}\t{int(t == top)}\tnan\tnan"
                        + "".join(f"\t{i}:{lps[i]:.6f}" for i in order[:topk]) + "\n")
    cache = ids
    if conversations:
        parked.append(ids)
    print(f"T 1\nDONE 1 {len(ids)} 1.0 1.0 length 0 0 {cached}", flush=True)
