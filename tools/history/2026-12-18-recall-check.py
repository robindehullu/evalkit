#!/usr/bin/env python3
"""Step 0 of PLAN-explore-quality.md: does the recall check work? (llama.cpp part)

Facts early in a long text, filler, then questions that repeat the facts. Only the tokens of the repeated values are
scored (-log p of the real token, capped at 10). A setup is compared with its reference by the per-fact difference:
mean +- 1.96 * sd / sqrt(n). "WORSE" means mean - margin > 0.

Pass criteria (plan section 7): WORSE for positions scaled 0.5 and 0.1; not WORSE for the rerun, and for the 4 GiB
expert cache on Q4_K_XL against Q4_K_XL. The 4-bit KV setup is only reported.

Start the servers itself (one at a time, on port 5931), so ask before running: it takes the GPU.
  .venv/bin/python tools/oneoff/2026-12-18-recall-check.py --out <dir> [--depths 16384 65536] [--only name,...]
  .venv/bin/python tools/oneoff/2026-12-18-recall-check.py --out <dir> --report      # compare stored scores only
  .venv/bin/python tools/oneoff/2026-12-18-recall-check.py --self-test              # no GPU, no server
"""
import argparse
import json
import math
import os
import random
import statistics
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVER = os.path.expanduser("~/src/llama-serve/build/bin/llama-server")
MODELS = os.path.expanduser("~/models")
IQ4 = f"{MODELS}/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"
Q4K = f"{MODELS}/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"
PORT = 5931
CAP = 10.0          # -log p is capped here on every engine (plan 4.1)
N_FACTS = 40
TOP = 1000
BASE_ARGS = ["-ngl", "auto", "--parallel", "1", "--flash-attn", "auto", "--load-mode", "mmap", "--lazy-mode", "off"]

# name -> (model, extra args, reference name)
SETUPS = {
    "iq4xs": (IQ4, [], None),
    "iq4xs-rerun": (IQ4, [], "iq4xs"),
    "iq4xs-pos0.9": (IQ4, ["--rope-freq-scale", "0.9"], "iq4xs"),
    "iq4xs-pos0.5": (IQ4, ["--rope-freq-scale", "0.5"], "iq4xs"),
    "iq4xs-pos0.1": (IQ4, ["--rope-freq-scale", "0.1"], "iq4xs"),
    "iq4xs-kv-q4_0": (IQ4, ["-ctk", "q4_0", "-ctv", "q4_0"], "iq4xs"),
    "q4kxl": (Q4K, [], None),
    "q4kxl-cache4g": (Q4K, ["--moe-cache-mib", "4096"], "q4kxl"),
}
WORDS = ["quartz", "amber", "falcon", "linen", "cobalt", "ember", "willow", "garnet", "harbor", "juniper", "meadow",
         "nickel", "orchid", "pewter", "russet", "saffron", "tundra", "umber", "violet", "zephyr"]


# ---- the text -------------------------------------------------------------------------------------------------

def make_facts(seed=7):
    rng = random.Random(seed)
    names = rng.sample([f"{a}-{b}" for a in WORDS for b in range(10, 99, 7)], N_FACTS)
    return [(n, f"{rng.randrange(10000, 99999)}-{rng.choice(WORDS)}-{rng.randrange(100, 999)}") for n in names]


def filler_text():
    files = sorted(p for pat in ("*.md", "evalkit/*.py", "tests/*.py", "explore/**/*.md") for p in ROOT.glob(pat)
                   if ".claude" not in p.parts)
    seen, parts = set(), []
    for p in files:
        if p not in seen:
            seen.add(p)
            parts.append(f"\n\n=== {p.relative_to(ROOT)} ===\n" + p.read_text(errors="replace"))
    return "".join(parts)


def post(path, body, timeout=1800):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as f:
        return json.loads(f.read())


def tokenize(text, special=False):
    toks = []
    for i in range(0, len(text), 100_000):   # chunked: one request stays small
        r = post("/tokenize", {"content": text[i:i + 100_000], "add_special": special and i == 0})["tokens"]
        toks += [t["id"] if isinstance(t, dict) else t for t in r]
    return toks


def build(depth, facts):
    """(token ids, [[value token positions] per fact]). Facts first, filler up to `depth` tokens, then one question
    per fact in a different order. Segments are tokenized one by one so each value's tokens are known."""
    head = tokenize("Vault register. Remember every access code exactly.\n"
                    + "".join(f"The access code of vault {n} is {c}.\n" for n, c in facts) + "\n", special=True)
    filler = filler_text()
    ftoks = tokenize(filler)
    if len(ftoks) < depth:
        raise SystemExit(f"only {len(ftoks)} filler tokens in the repo, need {depth}")
    toks = head + ftoks[: depth - len(head)]
    toks += tokenize("\n\n=== Questions about the vault register at the start ===\n")
    order = random.Random(11).sample(range(len(facts)), len(facts))
    targets = []
    for i in order:
        n, c = facts[i]
        toks += tokenize(f"The access code of vault {n} is")
        v = tokenize(" " + c)
        targets.append(list(range(len(toks), len(toks) + len(v))))
        toks += v + tokenize(".\n")
    return toks, targets, order


# ---- scoring --------------------------------------------------------------------------------------------------

def score(toks, targets):
    """-log p of the real token at each target position, capped; one request per position, prompt cache on."""
    per_fact = []
    for pos in targets:
        s = []
        for k in pos:
            r = post("/completion", {"prompt": toks[:k], "n_predict": 1, "n_probs": TOP, "temperature": 0.0,
                                     "seed": 0, "cache_prompt": True})
            tl = r["completion_probabilities"][0]["top_logprobs"]
            lp = {t["id"]: t["logprob"] for t in tl}
            s.append(min(CAP, -lp[toks[k]]) if toks[k] in lp else CAP)   # outside the top 1000: the cap
        per_fact.append(s)
    return per_fact


def compare(ref, cand):
    """Per-fact difference of summed -log p (candidate - reference): mean, margin, verdict."""
    d = [sum(c) - sum(r) for r, c in zip(ref, cand)]
    m = statistics.fmean(d)
    margin = 1.96 * statistics.stdev(d) / math.sqrt(len(d)) if len(d) > 1 else float("inf")
    return {"diff": m, "margin": margin, "n": len(d), "verdict": "WORSE" if m - margin > 0 else "no clear loss"}


# ---- running --------------------------------------------------------------------------------------------------

def serve(model, extra, ctx):
    cmd = [SERVER, "-m", model, "-c", str(ctx), "--port", str(PORT), "--host", "127.0.0.1", *BASE_ARGS, *extra]
    p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    t0 = time.time()
    while time.time() - t0 < 300:
        if p.poll() is not None:
            raise SystemExit(f"llama-server exited early (rc {p.returncode}): {' '.join(cmd)}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2) as f:
                if f.status == 200:
                    return p
        except OSError:
            time.sleep(1)
    p.terminate()
    raise SystemExit("llama-server not ready in 300 s")


def stop(p):
    p.terminate()
    try:
        p.wait(30)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()


def run(out, depths, only):
    out.mkdir(parents=True, exist_ok=True)
    facts = make_facts()
    names = [n for n in SETUPS if not only or n in only]
    for name in names:
        model, extra, _ = SETUPS[name]
        todo = [d for d in depths if not (out / f"{name}.{d}.json").exists()]
        if not todo:
            continue
        p = serve(model, extra, max(depths) + 2048)
        try:
            for d in todo:
                t0 = time.time()
                toks, targets, order = build(d, facts)
                per = score(toks, targets)
                (out / f"{name}.{d}.json").write_text(json.dumps(
                    {"setup": name, "depth": d, "n_tokens": len(toks), "order": order, "per_fact": per,
                     "wall_s": round(time.time() - t0, 1)}))
                print(f"{name} depth {d}: {len(toks)} tokens, mean -log p per value token "
                      f"{statistics.fmean(x for f in per for x in f):.3f}, {time.time() - t0:.0f} s", flush=True)
        finally:
            stop(p)


def report(out, depths):
    rows = []
    for name, (_, _, ref) in SETUPS.items():
        for d in depths:
            f, rf = out / f"{name}.{d}.json", out / f"{ref}.{d}.json"
            if ref and f.exists() and rf.exists():
                c = compare(json.loads(rf.read_text())["per_fact"], json.loads(f.read_text())["per_fact"])
                rows.append((name, ref, d, c))
    print(f"{'setup':16} {'against':8} {'depth':>6} {'diff':>8} {'margin':>8}  verdict")
    for name, ref, d, c in rows:
        print(f"{name:16} {ref:8} {d:6} {c['diff']:+8.3f} {c['margin']:8.3f}  {c['verdict']}")
    got = {(n, d): c["verdict"] for n, _, d, c in rows}
    for d in depths:
        ok = [("iq4xs-pos0.5", "WORSE"), ("iq4xs-pos0.1", "WORSE"), ("iq4xs-rerun", "no clear loss"),
              ("q4kxl-cache4g", "no clear loss")]
        for n, want in ok:
            if (n, d) in got:
                print(f"check depth {d} {n}: {'PASS' if got[(n, d)] == want else 'FAIL'} (want {want})")


def self_test():
    rng = random.Random(1)
    ref = [[rng.uniform(0, 3) for _ in range(5)] for _ in range(N_FACTS)]
    assert compare(ref, ref) == {"diff": 0.0, "margin": 0.0, "n": N_FACTS, "verdict": "no clear loss"}
    worse = [[x + 2 + rng.uniform(-.5, .5) for x in f] for f in ref]
    assert compare(ref, worse)["verdict"] == "WORSE"
    noise = [[x + rng.uniform(-.01, .01) for x in f] for f in ref]
    assert compare(ref, noise)["verdict"] == "no clear loss"
    facts = make_facts()
    assert len(facts) == N_FACTS and len({n for n, _ in facts}) == N_FACTS
    assert len(filler_text()) > 100_000
    print("self-test ok")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path)
    ap.add_argument("--depths", type=int, nargs="+", default=[16384, 65536])
    ap.add_argument("--only", default="")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        self_test()
    elif not a.out:
        sys.exit("--out is required")
    elif a.report:
        report(a.out, a.depths)
    else:
        run(a.out, a.depths, set(filter(None, a.only.split(","))))
        report(a.out, a.depths)
