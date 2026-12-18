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
- **Greedy answers cannot tell rounding from a real change: compare next-token distributions (KL).** Greedy
  decoding amplifies the smallest difference: one token flips and every word after it differs. Options that only
  move data (where the n-gram table lives, RAM or SSD) gave identical answers, but the MoE expert cache on Q4_K_XL,
  which runs some expert matmuls on the GPU instead of the CPU (same weights, other rounding), gave other answers
  for all 7 prompts, exactly like the Q8_0 n-gram table, which does change the weights. Judged on greedy answers,
  both were "DIFFER" and the study picked the slowest setup. The quality check (on by default, `kl_*` probe
  settings) feeds every candidate the same text and compares its next-token distributions with the reference's:
  mean KL divergence and how often the most likely token is the same. The verdict comes from the KL; the greedy
  answers stay in the report as illustration. Runs from before the check: `evalkit explore <study> --quality`.
- **Calibrate the KL threshold (`kl_max`) against the reference's own noise floor,** which the report shows (the
  reference measured twice, in fresh servers). Rough scale from llama.cpp quant studies: rounding noise ~1e-4,
  Q8_0 vs BF16 ~1e-3, a 4-bit quant vs BF16 ~1e-2.

## How to run a study

- **Plan, don't crawl: write planned studies (`consider:`), not grids.** The planner skips what cannot matter from
  facts measured in seconds before any start, sizes levels from them (cache sizes around the spill) and only combines
  options that helped alone. For Qwen4 it plans what took us a 32-candidate grid and two corrections to learn: IQ4_XS
  fits on the GPU, so only the table's place is a question; Q4_K_XL spills ~3.9 GiB, so cache, q8 KV and context are.
  Put what a study teaches about an option into its `when`/`why` in explore/options/<engine>.yaml, not only here.
- **The fit estimate needs calibration against a measured case.** `llama-fit-params --fit-print on` leaves out the
  CUDA context, the MTP draft and allocator slack (~1.5 GiB here) and does not count the vision projector (its file
  + ~0.4 GiB on GPU). Calibrated on two Qwen4 IQ4_XS loads (2026-12-14); a predicted spill under 0.5 GiB counts as
  "fits". Recheck the overhead when the server build, the GPU or the draft setup changes: a study that surveys
  "everything fits" while its reference shows experts in RAM (VRAM full, cache helps) means the overhead is low.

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
- **IQ4_XS, Q8_0 table:** same speed, +9.5 GiB RAM, and a real change: KL 0.024, top-1 token the same 91% of the
  time. Whether it is better needs a quality suite; for speed it brings nothing.
- **Quality check (256 positions, 7-9 s a candidate):** the reference against itself in a fresh server: KL exactly 0
  (the server is deterministic). Table on SSD vs RAM: 0. Expert cache (Q4_K_XL): 0.0006, top-1 same 97%. Q8_0
  table: 0.010-0.024, top-1 same 91-94%. So the cache changes predictions about 20x less than a different table
  quant, at the level of Q8_0 vs BF16; `kl_max` 0.003 sits between the two.
- **Q4_K_XL (experts partly in RAM):** the expert cache is the big lever: 2 GiB +12%, 4 GiB +16% (decode 113 and
  4k-answer 118 tok/s vs 98 and 95), prompt processing unchanged (~1,300 tok/s, about a third of IQ4_XS). Cost:
  ~10 GiB more RAM held, and VRAM to 23.3 of 24 GB. Pick: table in RAM + 4 GiB cache (116 tok/s, 37 GiB RAM held);
  trade-off: table on SSD + 4 GiB cache, 3% slower and 10 GiB less RAM. Without the cache, SSD vs RAM: 3% slower,
  10 GiB less, the same trade as IQ4_XS.
- **Q4_K_XL vs IQ4_XS:** even with the cache, Q4_K_XL decodes at ~2/3 of IQ4_XS and prefills at ~1/3; its gain is
  quality, not speed.

### Qwen4-35B-A3B on QEngine 2.4.0 against llama.cpp (study `qwen4-35b-a3b-qengine`, 2026-12-18, run 5)

QEngine 2.4.0 (b6e103c, built with CUDA 13.5 and g++-13; its README asks for 13.1 but its CMake takes any toolkit),
A-KF checkpoint (4-bit "kf" experts, INT8 dense), DFlash2 drafter, one RTX 3090, context 110,592, one conversation.
Same probes in one session as the two llama.cpp configs (`iq4xs`, `q4kxl`, each as configured). Speed and memory
only: QEngine gives no next-token distributions, so its quality is for the suites to show.

- **Decode, a 4096-token greedy prose answer:** QEngine 312 tok/s, llama.cpp IQ4_XS 174, Q4_K_XL 121 (1.8x and
  2.6x). The author's one-card figure for prose (298, sampled) holds; code (author: 487) was not probed.
- **Prefill:** QEngine 10,500 tok/s at 6k tokens and 9,400 at 96k; IQ4_XS 3,800 / 3,500, Q4_K_XL 1,430 / 1,300 (2.7x
  and 7x). Decode right after a 6-96k-token prompt: QEngine 280-315 tok/s, IQ4_XS 125-190, Q4_K_XL 93-105.
- **Every expert on the GPU at 110,592 with FP8 KV** (40,960 of 40,960 groups, 22.7 GB VRAM). One card keeps a KV
  pool of one whole context, so on QEngine the context decides the placement: at its default 262,144 the author
  reports ~18% of the expert groups in host RAM. Its start-up log says how many groups sit on the device.
- **RAM: 40 GiB held, pinned, not page cache:** the n-gram table (20.8 GB), a KV archive of earlier prompts (13.2 GB,
  sized from the RAM free at start: 48 GB asked, 13.2 granted) and pinned system prefixes (2.2 GB). llama.cpp holds
  16 GiB (IQ4_XS) or 29 GiB (Q4_K_XL). Plan for it when something else needs the RAM.
- **Options:** the 4-bit KV cache is 4% slower and saves 2.4 GiB RAM, with nothing to gain once every expert fits.
  The checkpoint's MTP head is 4% slower than DFlash2, fixed 5-token DFlash2 drafts 6% slower. As configured wins.
- **QEngine is deterministic, but its drafter is not output-neutral bit for bit.** The reference gave the same greedy
  answers in two fresh servers. The MTP head and fixed drafts changed the long greedy answer: other verify widths
  round differently. Don't treat a drafter change as "data only" on QEngine.
- **Load:** 30 s cold, with the n-gram table pinned in 3 s alongside the weights (llama.cpp: 18-22 s).
- **What the adapter had to learn from the real server** (each with a test in tests/test_engines.py): `server/app.py`
  started directly assumes devices 0,1,2 when CUDA_VISIBLE_DEVICES is unset (only its `run.sh` counts cards), so the
  vision encoder went to "device 2" and every start failed; evalkit now passes `--devices 0`. A sampled request that
  sends no presence penalty gets the model card's default for its mode (1.5 without thinking; llama.cpp 0), so a
  config states `--presence-penalty`. The engine reads `token_rank.bin` and `expert_prior.bin` from the checkpoint,
  so they are hashed. `/health`, `/props` (n_ctx = the served context) and `/v1/messages/count_tokens` were as assumed.
