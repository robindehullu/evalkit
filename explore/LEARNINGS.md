# What exploration studies have taught us

Read this before writing a study (`explore/<name>.yaml`, see DESIGN.md and `evalkit/explore.py`). Add to it when a
study finishes: what mattered, what did not, and what the measurement got wrong.

## Before you sweep an option

- **Ask whether the option can matter on this setup, and check the reference first.** Every candidate costs a cold
  server start (2-7 min). An option with nothing to act on only adds starts.
- **MoE expert cache (`--moe-cache-mib`) only matters when experts live in RAM.** It caches CPU-side experts on the
  GPU. When `-ngl auto` fits every expert in VRAM, there is nothing to cache: Qwen4-35B-A3B IQ4_XS (`-c 110592`,
  vision projector on CPU) gave the same speed, VRAM and greedy answers with 0, 2 and 4 GiB (2026-12-14). Sweep it
  only for setups that spill experts, like Q4_K_XL (+15% with 2 GiB in the 2026-12-13 quick test). Use a per-group
  exclusion (`exclude: [{group: iq4xs, moe_cache: 2g}]`) when an axis matters for one size only.
- **An option that changes the numbers is a quality question, not a speed question.** The Q8_0 n-gram table gave
  other greedy answers than IQ4_NL (0 of 7 the same) at the same speed and +9.5 GiB RAM. A speed study can only flag
  it (DIFFER): run a quality suite on it before choosing it.
- **Options that only move data must give identical greedy answers.** Where the n-gram table lives (RAM or read from
  SSD) and the expert cache did, every time. If such an option changes answers, suspect the setup, not the option.

## How to run a study

- **Race (the default).** Round 1 runs every candidate; after each round, duplicates (same speed and RAM within
  noise, same answers) and candidates another beats on speed or RAM without losing on the other stop. On Qwen4
  IQ4_XS it left 2 of 8 candidates for round 2.
- **Noise is small: identical setups agreed within ~0.3% decode.** The 3% tie band is conservative; a real 2-4%
  difference (like SSD vs RAM below) shows up as a trade-off, not a tie.
- **Change the study file freely while it runs.** A run is identified by its probe settings and group bases;
  candidates are matched by setup (config hash), so dropping or renaming an axis keeps every measurement. Setups
  no longer in the file show as "dropped". Changing the probe settings or a group's base starts a new run.
- **Hold the queue to change a running study.** It stops between candidates; release it and it continues.

## What the measurements mean (and where they mislead)

- **Cold starts are real.** `posix_fadvise(DONTNEED)` empties the page cache of the model files without root:
  0 MiB resident before each start. Load times therefore include reading the files from the NVMe.
- **"RAM held" is the server's resident memory after the probes:** its own memory plus mapped model files it keeps
  in RAM. The n-gram table loaded into RAM counts here; read from SSD on demand it does not. "Files in RAM" is the
  page cache (reclaimable, shared with the rest of the system).
- **Prefill depths are approximate.** The long-context text is cut at 3.6 characters a token, but the contract
  text has ~2.4: the nominal 4k/16k/32k/64k depths were really 6k/24k/48k/96k tokens. The report labels columns by
  the measured prompt length. Keep the largest depth well under the context size (`-c`), or cut by tokens instead
  (`/tokenize`) in a future version of the probe.
- **The GPU/CPU weight split is not in the server log at its default log level.** The `buffers` field stays empty;
  check VRAM and RAM held instead, or raise the log level in a study that needs the split.

## Findings so far

### Qwen4-35B-A3B (study `qwen4-35b-a3b`, 2026-12-14, round 1)

- **IQ4_XS, n-gram table IQ4_NL in RAM vs read from SSD (`--lazy-mode on`):** SSD is 3.6% slower (decode 166 vs
  171 tok/s on short answers, 163 vs 172 on a 4k-token answer), prefill the same, load faster from cold (12 vs 18 s),
  and holds 10.2 GiB less RAM (4.3 vs 14.5 GiB; model files in the page cache 21 vs 31 GiB). The SSD keeps the rows
  it uses in the page cache, which is why it is nearly as fast. Pick depends on what the RAM is for: as fast as
  possible, RAM; sharing the machine, SSD.
- **IQ4_XS, MoE cache:** no effect (see above); dropped from the study.
- **IQ4_XS, Q8_0 table:** same speed, other answers, +9.5 GiB RAM: open quality question.
- Q4_K_XL: running.
