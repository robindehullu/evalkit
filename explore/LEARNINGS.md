# What exploration studies have taught us

Read this before writing a study (`explore/<name>.yaml`, see DESIGN.md and `evalkit/explore.py`). Add to it when a
study finishes: what mattered, what did not, and what the measurement got wrong.

The numbers come from one machine with an RTX 3090 (24 GB) and 64 GB of RAM. On other hardware, expect the reasoning to
hold and the numbers to differ.

## Before you sweep an option

- **Ask whether the option can matter on this setup, and check the reference first.** Every candidate costs a cold
  server start (2-7 min). An option with nothing to act on only adds starts.
- **MoE expert cache (`--moe-cache-mib`) only matters when experts live in RAM.** It caches CPU-side experts on the
  GPU. When `-ngl auto` fits every expert in VRAM, there is nothing to cache: Qwen4-35B-A3B IQ4_XS (`-c 110592`,
  vision projector on CPU) gave the same speed, VRAM and greedy answers with 0, 2 and 4 GiB (2026-12-14). Sweep it
  only for setups that spill experts, like Q4_K_XL (+15% with 2 GiB in the 2026-12-13 quick test). Use a per-group
  exclusion (`exclude: [{group: iq4xs, moe_cache: 2g}]`) when an axis matters for one size only.
- **Greedy answers cannot tell rounding from a real change: compare next-token distributions or a score.** Greedy
  decoding amplifies the smallest difference: one token flips and every word after it differs. Options that only
  move data (where the n-gram table lives, RAM or SSD) gave identical answers, but the MoE expert cache on Q4_K_XL,
  which runs some expert matmuls on the GPU instead of the CPU (same weights, other rounding), gave other answers
  for all 7 prompts, exactly like the Q8_0 n-gram table, which does change the weights. Judged on greedy answers,
  both were "DIFFER" and the study picked the slowest setup. The quality check (on by default, `kl_*` probe
  settings, llama.cpp) feeds every candidate the same text and compares its next-token distributions with the
  reference's: mean KL divergence and how often the most likely token is the same. A KL within the study's
  `kl_max` settles a candidate as the same; a higher one leaves the decision to the score on a fixed text
  (DESIGN.md, "Quality: scoring a fixed text"). The greedy answers stay in the report as illustration.
- **The KL default was calibrated against the reference's own noise floor,** which the report shows (the
  reference measured twice, in fresh servers). Rough scale from llama.cpp quant studies: rounding noise ~1e-4,
  Q8_0 vs BF16 ~1e-3, a 4-bit quant vs BF16 ~1e-2.

## How to run a study

- **One study per model variant (quant).** A smaller quant is faster and less accurate, and a pick by speed
  would always take it: the trade-off is yours, from the leaderboards. The speed comparisons across quants below
  (IQ4_XS against Q4_K_XL, QEngine's KF4 against both) come from older studies that mixed them and
  pick nothing.
- **Plan, don't crawl: write planned studies (`consider:`), not grids.** The planner skips what cannot matter from
  facts measured in seconds before any start, and only combines options that helped alone. For Qwen4 it plans what
  took us a 32-candidate grid and two corrections to learn: IQ4_XS fits on the GPU, so only the table's place is a
  question; Q4_K_XL spills ~3.9 GiB, so cache, q8 KV and context are. Put what a study teaches about an option into
  its `when`/`why` in explore/options/<engine>.yaml, not only here.
- **The fit estimate needs calibration against a measured case.** `llama-fit-params --fit-print on` leaves out the
  CUDA context, the MTP draft and allocator slack (~1.5 GiB here) and does not count the vision projector (its file
  + ~0.4 GiB on GPU). Calibrated on two Qwen4 IQ4_XS loads (2026-12-14); a predicted spill under 0.5 GiB counts as
  "fits". Recheck the overhead when the server build, the GPU or the draft setup changes: a study that surveys
  "everything fits" while its reference shows experts in RAM (VRAM full, cache helps) means the overhead is low.

- **Race (the default).** Round 1 runs every candidate; after each round, duplicates (same speed within noise,
  same answers) and candidates another clearly beats on speed stop. RAM is reported and never decides. On Qwen4
  IQ4_XS it left 2 of 8 candidates for round 2.
- **Round-to-round noise is not always small.** Identical llama.cpp setups once agreed within ~0.3% decode; later
  Strata rounds of one candidate moved by up to 31%. The tie margin is DESIGN.md, "Picking a winner".
- **Change the study file freely while it runs.** A run is identified by its probe settings and group bases;
  candidates are matched by setup (config hash), so dropping or renaming an axis keeps every measurement. Setups
  no longer in the file show as "dropped". Changing the probe settings or a group's base starts a new run.
- **Stop the queue to change a running study** (`evalkit queue stop`). It goes back in line; resume the queue and it
  continues with what it has not measured. A pause of the queue lets the study finish first.

## What the measurements mean (and where they mislead)

- **Cold starts are real.** `posix_fadvise(DONTNEED)` empties the page cache of the model files without root:
  0 MiB resident before each start. Load times therefore include reading the files from the NVMe.
- **"RAM held" is the server's resident memory after the probes:** its own memory plus mapped model files it keeps
  in RAM. The n-gram table loaded into RAM counts here; read from SSD on demand it does not. "Files in RAM" is the
  page cache (reclaimable, shared with the rest of the system).
- **RAM held changes between rounds of the same setup.** QEngine held 33 GiB in one round and 38 GiB in another.
  The report compares two candidates' RAM over the rounds both ran.
- **Prefill depths are token counts.** The adapter cuts the probe text by tokens, so a depth named 16384 is 16384
  tokens. Keep the largest depth well under the context size (`-c`).
- **The GPU/CPU weight split is not in the server log at its default log level.** The `buffers` field stays empty;
  check VRAM and RAM held instead, or raise the log level in a study that needs the split.

- **A draft length can win on another text, not on speed.** Decode speed with a drafter depends on what is written, and
  greedy replies change with the draft length. In `qwen3.8-27b-w4a16-vllm-tune` (2026-12-22) 4 drafted tokens were
  picked (1.05x), because their reply to the Dutch history question counted its own words up to the token limit, at 82
  tokens/s against 74 for the reference's ordinary prose; with three questions that reply was the median. Read the
  speed per question and the replies before you adopt a draft length. The race's noise does not show this: a second
  round writes the same text again. The probes are greedy, so they also say nothing about sampling at temperature 1.0.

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
  quant, at the level of Q8_0 vs BF16; the default `kl_max` sits between the two (DESIGN.md).
- **Q4_K_XL (experts partly in RAM):** the expert cache is the big lever: 2 GiB +12%, 4 GiB +16% (decode 113 and
  4k-answer 118 tok/s vs 98 and 95), prompt processing unchanged (~1,300 tok/s, about a third of IQ4_XS). Cost:
  ~10 GiB more RAM held, and VRAM to 23.3 of 24 GB. Pick: table in RAM + 4 GiB cache (116 tok/s, 37 GiB RAM held);
  trade-off: table on SSD + 4 GiB cache, 3% slower and 10 GiB less RAM. Without the cache, SSD vs RAM: 3% slower,
  10 GiB less, the same trade as IQ4_XS.
- **Q4_K_XL vs IQ4_XS:** even with the cache, Q4_K_XL decodes at ~2/3 of IQ4_XS and prefills at ~1/3; its gain is
  quality, not speed.

### QEngine 2.4.0 (A-KF checkpoint)

**Study `qwen4-35b-a3b-qengine` (2026-12-18, run 5, two rounds, cold starts, 110,592 context), against the
llama.cpp configs in the same session.** Speed and memory only: quality is for the suites. The A-KF checkpoint is
a different quantisation (KF4 experts, INT8 dense), not the IQ4_XS or Q4_K_XL weights, so a speed gap is not a
like-for-like gap. The report's `decode tok/s` column is empty; the figures below are the 4k-token answer.

| group | 4k answer tok/s | first answer | prompt tok/s at 6k / 96k | RAM held | VRAM |
|---|---|---|---|---|---|
| QEngine A-KF, DFlash2 drafter (configured) | 312.2 | 398.2 | 10,490 / 9,443 | 40.4 GiB | 22.7 GB |
| QEngine A-KF, 4-bit KV cache | 300.6 | 312.7 | 10,464 / 9,578 | 38.0 GiB | 22.2 GB |
| llama.cpp IQ4_XS (n-gram table in RAM, MTP 2) | 174.2 | 129.6 | 3,835 / 3,529 | 15.9 GiB | 23.0 GB |
| llama.cpp Q4_K_XL (table in RAM, 4 GiB expert cache) | 120.6 | 59.0 | 1,433 / 1,301 | 28.9 GiB | 23.3 GB |

- **QEngine is the fastest engine measured:** +79% decode over llama.cpp IQ4_XS and 2.6x Q4_K_XL (Strata IQ4_XS
  with its MTP drafter: +22% below it). Prompts run at ~10,000 tok/s, 2.7x llama.cpp IQ4_XS, and hold within 10%
  out to a 96k-token prompt.
- **Drafter:** the configured adaptive DFlash2 beats the checkpoint's MTP head by 5.0% and fixed 5-token
  DFlash2 drafts (`FLASH_DFLASH_ADAPT=0`) by 6.5%, at the same RAM. Both ran one round only (they were out after
  round 1), and their greedy answers differed from the reference's; without KL that says nothing about quality.
- **4-bit KV cache (`kv: q4`):** 4% slower decode than `fp8` KV, about 2 GiB less RAM and 0.5 GB less VRAM, long
  prompts unchanged. Worth it only if RAM or VRAM is the limit.
- **Every expert fits on the GPU at 110,592 context with `fp8` KV** (40,960 of 40,960 groups). One card keeps a KV pool of
  one whole context, so on QEngine the context decides the placement; its start-up log says how many groups are on the
  device.
- **It costs RAM:** 38-40 GiB held (36-37 GiB of it the server's own), against 15.9 GiB for llama.cpp IQ4_XS.
  VRAM is the same ~22-23 GB for every engine, so the speed is the engine's, not more GPU memory. Loads took
  30-39 s cold, against 18-22 s on llama.cpp. The RAM is pinned, not page cache: the n-gram table (20.8 GB), an archive
  of the KV of earlier prompts (13.2 GB, sized from the RAM free at start) and system prefixes (2.2 GB).
- **Greedy answers repeat:** the reference gave the same ones in two fresh servers. Another drafter or draft length
  changed the long one, because other verify widths round differently, so a drafter change is not "data only" here.
- **The llama.cpp reference repeats across sessions:** IQ4_XS 174.2 tok/s in this study and in the Strata one,
  Q4_K_XL 120.6 and 121.6. Figures from the two studies are comparable.
- **Not compared:** KL (QEngine gives no next-token distributions) and quality. No suite has run on a QEngine
  config.

**Across engines (QEngine, Strata, llama.cpp; same probes, same session day).** Ranking by 4k-answer decode:
QEngine 312 > Strata IQ4_XS 255 > Strata Q4_K_XL 195 > llama.cpp IQ4_XS 174 > llama.cpp Q4_K_XL 122. RAM runs the
other way: llama.cpp 15 GiB, Strata 33-37 GiB, QEngine 38-40 GiB. Before either engine becomes a top config, run the
hard-coding suites on QEngine A-KF and Strata IQ4_XS and compare them with the llama.cpp configs.

### Strata (v0.2.34, engine 0.1.84; read from the source, and one start by hand on 2026-12-18)

**Study `qwen4-35b-a3b-strata` (2026-12-18, run 6, two rounds, cold starts, 110,592 context), against the
llama.cpp configs in the same session.** Speed and memory only: quality is for the suites.

| group | 4k answer tok/s | first answer | prompt tok/s at 6k / 96k | RAM held | VRAM |
|---|---|---|---|---|---|
| Strata IQ4_XS, MTP drafter (3) | 254.9 | 232.2 | 4,784 / 5,047 | 33.3 GiB | 22.6 GB |
| Strata IQ4_XS, lookup drafting (2) | 186.3 | 185.1 | 4,952 / 5,111 | 33.2 GiB | 21.4 GB |
| llama.cpp IQ4_XS (n-gram table in RAM, MTP 2) | 174.2 | 128.9 | 3,835 / 3,525 | 15.0 GiB | 23.0 GB |
| Strata Q4_K_XL, MTP drafter (3) | 195.0 | 140.4 | 3,685 / 4,846 | 36.9 GiB | 23.6 GB |
| llama.cpp Q4_K_XL (table in RAM, 4 GiB expert cache) | 121.6 | 59.8 | 1,435 / 1,304 | 29.8 GiB | 23.3 GB |

- **Strata is faster on both quants:** +46% decode on IQ4_XS, +60% on Q4_K_XL, and prompts 1.2-1.4x (IQ4_XS) and
  2.6-3.7x (Q4_K_XL) as fast, holding up to a 98k-token prompt. Its MTP drafter is worth +37% over lookup
  drafting alone; lookup alone is still a little faster than llama.cpp with its MTP drafter.
- **It costs RAM:** Strata holds 33-37 GiB (about 21-25 GiB of it its own, the rest mapped model files), where
  llama.cpp IQ4_XS holds 15 GiB. Loads were 14-20 s from a cold page cache, not the 80 s of the first hand start.
- **Strata Q4_K_XL's greedy answers changed between rounds** (the report's note): without `--deterministic` a
  greedy reply is not repeatable on it, so answer differences say nothing about a setting there.
- **Not compared then:** quality (the study predates scoring on a fixed text, see "Scoring a fixed text"). Run the
  hard-coding suites on both before a Strata config becomes a top config.

One start of Qwen4 UD-IQ4_XS at 8K context, without the MTP drafter, outside evalkit. No study has run yet.
- **Start:** ready after about 80 s. The log names two long parts: reading the experts into RAM (16.25 GiB at
  0.35 GiB/s, done 57 s in) and warming the GEMM libraries (47 s). All 10,240 experts fit the GPU cache (16.25 GiB), and the card held
  20.3 GiB in all. `ps` shows the engine as `strata-host`, with 33 GB resident (mapped GGUF pages).
- **Speed:** a 400-token reply decoded at 211 tok/s (llama.cpp's pick for this quant, with its MTP drafter: 171). That figure already includes
  drafting: **without `--mtp`, `--spec 2` still drafts** from the text seen so far (78 of 133 drafts accepted). So a
  Strata setup always drafts, and a speed comparison with llama.cpp has to say how each one drafts.
- **Replies:** each one has llama.cpp's `timings` (with `draft_n` and `draft_n_accepted`), and
  `usage.completion_tokens_details.reasoning_tokens`. `/v1/messages/count_tokens` gave 37, the same as
  `prompt_tokens`: it is exact (the template is rendered and tokenized; the model does not run).
- **Readiness:** the port opens only once the model is loaded, and `/health` then says `loaded: true` and
  `max_context`. `/props.build_info` is "Strata 0.1.84", the engine's version, not the release's.
- **Processes:** the server is its own session and group, and the engine has a group of its own in that session.
  SIGTERM to the server's group ended both within 4 s and freed the GPU: the engine follows its server by PDEATHSIG.
  evalkit matches and stops a server by its session as well as its group (DESIGN.md, Configs).
- **What the server decides by itself** (`terminal/serve/server.py`, `engine_args`). It sized a conversation cache
  from the free RAM at start (`--conversation-cache-mib 13056`, another run 13312): the engine's flags then depend on
  the moment, so evalkit sets `STRATA_NO_AUTO_CONVERSATION_CACHE=1`. Its default `max_tokens` handling
  shortens a reply budget to the room the prompt leaves, as llama.cpp and vLLM do; with `--no-fit-max-tokens`, which
  evalkit passed until 2026-12-26, it answers 400, and that ended agent tasks early with context to spare.
  With evalkit's run config (engine program named `strata`, no `arch` key) it adds no other flag: checked by calling
  `engine_args` on both configs' run configs.
- **No network by itself:** neither the server nor the engine downloads or updates on start. `STRATA_NO_ACQUIRE=1`,
  `STRATA_UPDATE_CHECK=0` and `--offline` (no image URLs, no MCP children) make that explicit.
- **Rounding:** the engine's log says the GPU computes the experts in its cache and "rounds differently from the CPU,
  so a reply can differ slightly". A different `--expert-cache` size is therefore `numerics`, not `data`.
  `--deterministic` (or `STRATA_DETERMINISTIC=1`) computes every missed expert on the GPU, so the same prompt gives
  the same answer; without it, sampled answers cannot be repeated.
- **Preparing:** a pack is per model and per Strata version (README, "A model on Strata"). The MTP blocks inside the
  Unsloth Qwen4 shards have Q5_K experts, which `mtp_qwen4_rt.py` does not take; Strata's route builds the drafter
  from Qwen's BF16 MTP tensors (a 1.72 GB download for Qwen4, 5.21 GB for Flash-Next; its drafter, experts packed
  q2_0, is 787 MB). Flash-Next GSQ-RCO Q2_0
  packed in 5 s with no conversions; Qwen4's `--compat-bf16` rounds 302 tensors to BF16 (largest error 0.0156 for
  IQ4_XS, 0.0078 for Q4_K_XL). Q4_K_XL took 29 s: a 24.1 GB trunk and a 0.8 GB pack.
- **The server refuses a relative `--ready-file`** (exit 2, "must be an absolute path"); a relative `log` in the
  run config is fine (the server opens it). evalkit passes no ready file: `/health` says when it is ready.
- **`strata --help` crashes** (segmentation fault) after printing about 200 lines: read the rest of the flags in
  `engine/src/program/generate.cpp`.

### Qwen3.8-27B W4A16 on vLLM 0.35.0 (study `qwen3.8-27b-w4a16-vllm-tune`, run 20, 2026-12-22)

- **The MTP head pays:** 74 tokens/s with 2 drafted tokens, 48 without. One drafted token gives 68.
- **The config drafts 4 tokens, the study's pick,** though its lead is uncertain (why: above). On identical replies 3 tokens are 6% faster than
  2 on code and 2 to 3% slower on prose; 4 look faster on code (+17%, another reply) and are 4% slower on prose.
- **No gain:** sampled drafts (at greedy decoding, which is all the study measures) and prompt chunks of 4,096 tokens
  (1,265 tokens/s at 16k, against 1,249). Chunks of 8,192 run out of memory on a 16k prompt.
- **Quality:** 4 drafted tokens score as 2 do (-0.001 ± 0.001 on 10,077 positions).

### Scoring a fixed text (trial and GPU check, 2026-12-18, Qwen4-35B-A3B, RTX 3090)

Every engine, including Strata and QEngine, can give next-token probabilities for a text it is fed; only the
llama.cpp-style `/completion` distributions are missing on those two. Scoring reads the same tokens on each setup and
takes the mean -log p of the real next token (`evalkit/scoring.py`; DESIGN.md, "Exploration studies").

- **What it catches:** serious loss. Q4_K_XL requantised to Q3_K_S scored +1.07 ± 0.18, to Q2_K +1.64 ± 0.21, against
  KL of 1.3 and 1.8 on short texts. Those copies were crude (made from a 4-bit file, no importance matrix) and say
  nothing about good Q3 quants. Nothing between "no clear difference" and "badly broken" was tested.
- **What it misses:** close setups (margin about ±0.02 to 0.03 at 2,256 positions, ±0.012 to 0.018 at 10,077), and
  damage to positions. Rope positions scaled 0.9, 0.5 and 0.1 were not flagged at 16k tokens, nor were they by a
  fact-recall score at 16k and 64k (the model recalls planted facts at -log p 0.001 to 0.003): ordinary text and
  lookups by content survive position damage. A KL on short text sees it (0.017 to 0.027 on 256 positions), but KL
  cannot be the verdict. So KV and context options also run the 64k recall task, scored against the reference's answer.
  A reference often misses one of its six questions, and a model that thinks may fill its whole context and answer
  none: Sage 35B did at 192k (study run 55), with a KL of 0.0001.
- **KL on real text:** nearly every real change is above 0.003, Strata's more precise fp16 KV (0.036) included. A KL
  near zero is good evidence that nothing changed; a larger one says only that predictions changed. llama.cpp's 4 GiB
  expert cache on Q4_K_XL gave 0.002 and one changed prediction in 1,583 sure positions. Keeping 10 top tokens per
  position instead of 64 understates the KL by about 20 to 25%.
- **Identical across engines:** the same setup in a fresh server scored the same (difference 0.000) on all three
  engines, so a reference's score is reused. The three tokenizers cut the text into identical ids. Strata IQ4_XS
  against llama.cpp IQ4_XS: -0.002 ± 0.018; QEngine A-KF against it: -0.019 ± 0.028 (against Strata, 10,077
  positions: -0.0185 ± 0.0121). QEngine's 4-bit KV against fp8: +0.024 ± 0.018, a small loss that is just clear.
- **Time:** llama.cpp makes one request per position, 2,256 positions in about 90 s (10,000 would take 6 to 7
  minutes). Strata read 10,077 positions in 59 s with its load, QEngine in 87 s.
- **llama.cpp lists the 1,000 most likely tokens.** A real token outside them (28 of 2,256) gets the last listed value,
  which is slightly too kind. Every engine caps -log p at 10.
- **Strata logs only what its verify windows read.** A prompt with more than `--short-read` new tokens goes through the
  batched path and logs nothing, so each scored window is two requests: the prefix without its last token, then the
  window. Its conversation cache restored the previous window's prompt, so the second window of a segment lost its first
  position: scoring runs it with `--conversation-cache-mib 0`. Each window's prefix is then read again whole, since
  Strata reuses a prompt only when the new one extends it.
- **QEngine writes the whole vocabulary per position,** about 1 MB (10,000 positions would be 10 GB). Its output goes to
  a named pipe and is reduced to the real token and the 10 most likely while it is written.
- **A scoring program is on the GPU** without being a server: it is recorded in `model_server` (`runner.gpu_process`) so
  whoever takes the GPU next stops it if evalkit dies.
- **Not covered by a score:** QEngine's server, the chat templates, sampling, and the drafters' own code. The free
  checks on the speed answers (empty, reaching `max_tokens`, a loop) are for what shows there. Not run on the GPU: a
  whole study, and the recall task on Strata and QEngine.
