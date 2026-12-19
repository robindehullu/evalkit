# Plan: exploration on every engine, with a quality check on fixed text

Written 2026-12-18, rewritten the same day after a trial on all three engines. Status: **waves 1, 2 and 3 built (section 7), merged into main (68cd814) and synced on 2026-12-18.** Phase A ran on Strata
and QEngine (2026-12-18/19). Next: section 10, step 3 (phase A on llama.cpp), then phase B per model variant.
Step 0 is done (2026-12-18, section 7): the recall check failed, so KV and context options use the 64k recall task
as pass or fail (decided). Section 9 lists the other open decisions.

## 1. Why

A study picks the fastest setup of a model. Today it can judge quality on llama.cpp only:

- `Engine.distributions` is true for llama.cpp alone, so a Strata or QEngine option that changes numerics (KV type,
  expert cache) ends as "quality not measured". It can't win or be combined (`explore.trusted`), so studies measure
  those engines but can't tune them.
- KL against a reference says that predictions changed, not whether they got worse.
- The text it reads is the start of a made-up contract, about 290 tokens deep. Much of it is random numbers, with no
  code or prose, and nothing tests a long context.

**Goal:** tune any engine, and compare engines, with one quality check that takes about a minute per setup.

**Constraints**
- No generated answers as evidence. One different token changes everything after it, so a short task set is noisy,
  and easy tasks are passed by every setup.
- A study stays near today's 20–30 minutes.

## 2. The idea: score a fixed text

Feed every setup the same tokens and read the probability it gives the real next token at each position. The
**score** is the mean of -log p: lower is better. The model writes nothing, so answers can't drift apart.

- It has a direction: better or worse, not only different.
- It compares across engines and quantisations of one model, because the text is the judge. No BF16 reference needed.
- The absolute value means little (most of it is the text). Only differences on the same tokens count.

## 3. What the trial showed (2026-12-18, Qwen4-35B-A3B, RTX 3090)

2,256 positions: five texts of 400 (code, docs, English, multilingual, agent transcript) and 256 positions after a
16,384-token prompt. Differences with a 95% margin; positive is worse.

| Setup | Against | Score difference | KL, short texts |
|---|---|---|---|
| the same setup in a fresh server, one per engine | itself | 0.000 | 0 |
| Q4_K_XL requantised to Q3_K_S | Q4_K_XL | **+1.070 ± 0.177** | 1.31 |
| Q4_K_XL requantised to Q2_K | Q4_K_XL | **+1.642 ± 0.208** | 1.80 |
| QEngine, 4-bit KV | QEngine, fp8 KV | +0.024 ± 0.018 | 0.055 |
| llama.cpp IQ4_XS, q4_0 KV | default KV | -0.018 ± 0.020 | 0.059 |
| Strata IQ4_XS, q4_0 KV | int8 KV | +0.002 ± 0.017 | 0.051 |
| llama.cpp IQ4_XS, Q8_0 n-gram table | IQ4_NL table | +0.006 ± 0.022 | 0.050 |
| llama.cpp IQ4_XS | Q4_K_XL | +0.001 ± 0.025 | 0.085 |
| Strata IQ4_XS | llama.cpp IQ4_XS | -0.002 ± 0.018 | 0.045 |
| QEngine A-KF | llama.cpp IQ4_XS | -0.019 ± 0.028 | 0.126 |
| llama.cpp IQ4_XS, positions scaled 0.9 / 0.5 / 0.1 | unscaled | none worse | 0.049 / 0.074 / 0.116 |

Llama.cpp's 4 GiB expert cache on Q4_K_XL gave a KL of 0.002 on the short texts, and 1 changed prediction in the
1,583 positions where the reference was sure.

**What follows**
- **It catches serious loss.** Nothing was tested between "no clear difference" and "badly broken". The Q2 and Q3
  copies were crude (made from a 4-bit file, without an importance matrix) and say nothing about good Q3 quants.
- **It can't rank close setups.** The margin is about ±0.02–0.03 at this length.
- **It missed the position damage,** at 16k too. Ordinary text can often be predicted from nearby words, so this
  score alone can't clear a KV or context option. The 64k recall task covers those (4.3).
- **KL can't be the verdict on real text.** Nearly every real change is above 0.003, including Strata's more precise
  fp16 KV (0.036). A KL near zero is still good evidence that nothing changed.

**Time**

| | Load | Scoring 2,256 positions | How |
|---|---|---|---|
| llama.cpp | 5–26 s | 77–105 s | one request per position |
| Strata | 9–16 s | 10–12 s | the engine logs them while it reads the text |
| QEngine | 12–36 s | 6–10 s | its own scoring program |

## 4. Design

### 4.1 One scoring call per engine adapter

The adapter says how it scores (`Engine.scores`), and gives log p of the real next token, plus its most likely
tokens, for a list of token ids and a range of positions. Other code never asks which engine it is.

| Engine | How | Runs |
|---|---|---|
| llama.cpp | `/completion` with token ids, `n_predict: 1`, `n_probs: 1000`, prompt cache on | on the study's server |
| Strata | `strata --serve` with the candidate's own flags plus `--short-read 500`, `STRATA_LOGPOS` and `STRATA_LOGPOS_TOPK`; `GEN 1 <ids>` on stdin | a process of its own |
| QEngine | `flash_run_q35` (Qwen4) with `FLASH_TF`, and the candidate's `FLASH_KV_BITS` and drafter variables | a process of its own |

What to know when building it:
- **Strata** logs only what its verify windows read. A long prompt goes through the batched path and logs nothing.
  So send the prefix first, without its last token, then the whole text. At most 500 tokens are then left to read.
  Its batched path is therefore covered only as the context of the scored tail.
- **QEngine** writes the whole vocabulary per position, about 1 MB. 10,000 positions is 10 GB, so reduce it
  while it is written (a named pipe, to be tried) or delete it straight after.
- **llama.cpp** returns the 1,000 most likely tokens. A real token outside them (28 of 2,256) gets the last listed
  value, which is slightly too kind. Cap -log p at 10 on every engine.
- **Not covered:** QEngine's server, every chat template, sampling, and the drafters' own code. The free checks in
  4.5 are for those.
- The scoring process takes the same GPU lease as a study, and is recorded in `model_server`, so it's stopped when
  evalkit dies.

### 4.2 The text

- It lives in the repo as plain files, `explore/text/v1/`: code, docs, English, multilingual, agent transcript, and
  one long document for depth. Strata's set (`terminal/data/quant_quality/v1`, MIT) is a start. Keep its licence
  notice.
- Token ids are made with the model's own tokenizer. Two scores compare only when their ids are identical, which the
  comparison checks. So scores never compare different model families.
- The text's hash is stored with every score. Changing the text makes a new version, and old scores don't compare.
- **Length:** about 10,000 positions on Strata and QEngine, for a margin near ±0.01 on most comparisons (the trial's
  spread needs 6,600–17,000). Estimated 30–55 s. llama.cpp keeps 2,256 positions, about 1.5 min; 10,000 would take
  6–7 min. A comparison uses the positions both setups have, so across engines the margin is the shorter one's.

### 4.3 KV and context options: the 64k recall task (the recall score failed step 0)

The text score can't clear a KV or context option (section 3). A fact-recall score was tried in step 0 and did not
work: the model recalls the facts almost perfectly (-log p 0.001-0.003), so positions scaled 0.5 and 0.1 were not
flagged at 16k or 64k, and 4-bit KV showed nothing either. Position scaling does change predictions (KL 0.017-0.027
on 256 positions), but a lookup by content survives it.

So a candidate that changes KV type, context or position handling also runs the existing `long-context-recall-64k`
task (about 17 s) as pass or fail, against the reference's result. A fail is `DIFFERS`. No recall score, no extra
probe name: section 5 has only `score`.

### 4.4 The verdict

Differences are per position against the reference. The margin comes from means of blocks of 20 positions, because
neighbours aren't independent. The text score is judged, and for KV and context options also the 64k recall task (4.3):

| State | When | Trusted |
|---|---|---|
| `SAME` | identical setup, or KL ≤ `kl_max` on today's check (llama.cpp) | yes |
| `HOLDS` (new) | not worse beyond the margin, and difference + margin ≤ `loss_max` (0.05) | yes |
| `DIFFERS` | worse by more than the margin, or a free check failed (4.5) | no |
| `NOT_MEASURED` | no score, or the margin is too wide to say | no, unless the option only moves data |

- **KL changes role.** A low KL still settles a candidate in 7–9 s. A high KL no longer rejects it: the score
  decides. `builds.py` keeps its own stricter use of KL, unchanged.
- **The report shows numbers, not only the state:** difference, margin, changed predictions where the reference was
  sure (top two at least 0.5 apart), and "no loss found" instead of "same quality".
- **Close setups:** a statistically clear but tiny loss (QEngine's 4-bit KV: +0.024 ± 0.018) is `DIFFERS`. With many
  candidates, about 1 harmless one in 40 is rejected by chance.

### 4.5 Free checks on the speed answers

No extra runs. A candidate `DIFFERS` when, where the reference doesn't: an answer is empty, reaches its `max_tokens`
(counted, never read from `finish_reason` text), or repeats itself in a loop.

### 4.6 When it runs

1. Speed rounds as today. Scoring is never timed together with them.
2. The reference is scored once. Reruns were identical on all three engines, so its score is reused for the same
   setup hash and text hash, also by later studies. `--new` scores again.
3. Planned studies combine options that helped, even when their quality isn't known yet ("quality pending").
4. After the last stage, score in ranking order: the best candidate first, stopping at the first that holds. If a
   combination fails, score its single options, so the report names the one that costs quality.

Expected cost on Strata or QEngine: about 1–1.5 min per scored setup, 1–3 setups per group. `estimate_starts` and
`eta_s` count it.

### 4.7 Choosing the winner

- `objective:` weighs speeds: `{decode: 1.0, prefill: {16384: 0.5}}`. The result is the weighted geometric mean
  against the reference. Without it, the choice is today's.
- Limits use the existing keys `min_context` and `ram_budget_gib`, which planned studies have and grid studies get.
  A base config below `min_context` is an error in the dry run.
- Among candidates within `TIE`, least RAM wins, as today. The score never breaks a tie: it isn't precise enough.
- Axes for one engine: `axes:` inside a group, merged with the study's. It replaces the six `exclude:` lines of the
  QEngine study.

### 4.8 Comparing engines, and adopting the pick

- `anchor: <group>` compares each group's pick with that group by score. Phase A tunes each engine, phase B compares
  the picks, once per model variant (a study covers one, see DESIGN). Phase B reuses phase A's scores and adds only
  speed rounds, about 20 min per variant.
- QEngine's A-KF has weights of its own (KF4 experts): it is its own variant, compared with IQ4_XS only on the
  leaderboards, never by a study's anchor.
- `evalkit explore <name> --adopt <group>` prints the config change for the pick, with its evidence. `--write`
  applies it, and refuses a file with uncommitted changes. It makes a new config version, so the command first says
  that earlier answers go out of date.
- Full suites stay the judgement of the chosen config, queued separately. They are never used to choose between setups.

## 5. Storage: no new tables

A score is a probe of a candidate, so it is a row in `explore_measure`: `probe` is `score`,
`prompt_tokens` the positions, `wall_s` the time, and `extra` the text hash and the log p per position (as `dist`
keeps its distributions there). No migration. SCHEMA.md gets the probe name.

## 6. What this replaces

From the first version of this plan: the task probe, its task list, misses and critical tasks, the tables
`explore_answer` and `explore_answer_grade`, and the change to `grade_sample`. Short tasks were passed by nearly every
setup, so they cost minutes and showed only breakage, which the score shows in seconds.

Also wrong today, and fixed in this work: the docstrings of `engines/strata.py` and `engines/qengine.py`, and
`explore/LEARNINGS.md`, say these engines give no next-token distributions.

## 7. Work

**Step 0: does the recall check work? Done 2026-12-18: no.** llama.cpp, 40 facts, 16k and 64k, 8 setups, 8 minutes.
Rerun and 4 GiB expert cache were not flagged (right), but positions scaled 0.5 and 0.1 were not flagged either
(wrong). The flag works (KL 0.017 / 0.023 / 0.027 for 0.9 / 0.5 / 0.1). Decision: the 64k recall task is the
fallback (4.3). The script is `tools/history/2026-12-18-recall-check.py`. Strata and QEngine were not run.

**Wave 1** (parallel, one owner per file)

| Session | Owns | Done when |
|---|---|---|
| 1a scoring | `evalkit/scoring.py` (new: text, ids, comparison, margin), `evalkit/engines/*`, `explore/text/`, `tests/test_scoring.py`, `tests/test_engines.py` | each adapter scores a list of ids; the trial's table comes out within its margins |
| 1b study spec | `evalkit/specs.py`, `tests/test_specs_study.py` | `objective`, group `axes`, `anchor`, the new probe keys and the two limits on grid studies parse; unknown keys fail |

**Wave 1 record (2026-12-18).** Integrated on branch `quality-wave1-integration` (from main 69774b6), not merged
into main. 1a: `worktree-agent-a24ee64cebebc2f78` (245123e text v1, 38c6cb5 scoring and adapters); 1b:
`worktree-agent-a0049feb7662fd491` (3f163ab, rebased from 04644e0 onto main). No integration fixes. ✔ 1,075 + 7
tests, lint. ✔ `scoring.compare` on the trial's saved scores gives section 3's differences and margins exactly.
Not run: any real engine (Strata's prefix trick, STRATA_LOGPOS and FLASH_TF rows, QEngine on a named pipe,
llama.cpp's tokenizer on v1). Choices made in wave 1:
- Text v1: Strata's five texts (MIT, `NOTICE.md`) plus `deep.txt`, a frozen copy of evalkit's README, DESIGN, SCHEMA
  and explore.py at 69774b6 (23,864 tokens, scored from 16,385). llama.cpp scores `few` (2,256), Strata and QEngine
  `many` (10,077 on Qwen4's tokenizer). Strata windows are 448 positions.
- 10 top tokens are stored per position (about 1.4 MB per 10,000 positions). This understates the KL by about 20%
  against the trial's 64; raise `scoring.TOP` if wave 2 judges on this KL.
- Scores compare when the token ids are identical, so two families with one tokenizer (Qwen3.8-Flash-Next, Qwen4)
  do compare.
- Probe keys `score_text`, `score_positions` (a cap), `loss_max`; `objective`, `anchor`, group `axes`;
  `min_context` and `ram_budget_gib` on grid studies too.
- New: `runner.gpu_process` (a scoring program recorded in `model_server`, no lease) and `runner.environment`
  (moved out of `Server._environment`).

Left for wave 2: base context against `min_context`, and prefill depths against the default `probe.depths`, in the
dry run (specs can't import `explore.PROBE`); how candidates match a `reference` on a group axis that other groups
lack; `kl_compare` calls `scoring.kl` instead of its own copy. Left for wave 3: owner table (`scoring.py`,
`runner.gpu_process`), SCHEMA's `score` probe, LEARNINGS' distributions line.

**Wave 2** (one session): `evalkit/explore.py`, `evalkit/explore_plan.py`, `tests/test_explore*.py`. The verdict, the
order of scoring, reuse, pending combinations, the objective, group axes, the anchor and the estimate.

**Wave 2 record (2026-12-18).** Branch `quality-wave2` (ee51bec, from `quality-wave1-integration`), not merged.
Outside the owned files, each a few lines: `engines/base.py` and `llama_server.py` (`Engine.position_setup`, the rope
and yarn flags; `Engine.scores_on_server`), `specs.py` (a grid may have axes in its groups only), `runqueue.add_explore`
(uses `explore.estimate`), the QEngine and Strata study files, and `tests/test_runqueue_items.py` (the estimate).
✔ 1,110 + 7 tests, lint; new `tests/test_explore_score.py` (35) covers section 8 with made-up scores.
✔ Read-only on the live database: every grid study gives the same candidates as before; the QEngine study's group
axis gives the same setups and references (three renamed configured → base, kept by hash); every live run keeps its
pick. Verdicts that change: equal or different greedy answers decide nothing now (iq4xs's four dropped moe-cache
candidates, QEngine's mtp and fixed: not measured), and a KL above `kl_max` leaves it to the score (flash-next 8g,
q8 tables: pending or not measured). Not run: any real scoring or recall on the GPU. Choices made in wave 2:
- The recall task's pass or fail is stored as probe `recall` (round 1, after the end snapshot, so its 64k prompt does
  not count in the RAM held). Section 5 said no new probe name; the answer needs a row of its own.
- A position change is `kv`, `context` or `Engine.position_setup` (llama.cpp's rope and yarn flags) against the
  reference's. A KV change with a low KL is still `not measured` until the recall task passed.
- Free checks: `max_tokens` counts only where the reference's same answer ended before half its limit (live runs:
  decode answers reach 1,024 about half the time, the long answer nearly always). `empty` ignores an answer cut
  while thinking. A loop is the last 600 characters repeating one block 4 times or more.
- `--new` is stored in the run (`score_fresh`): only its own scores count, also when it is resumed.
- An axis `reference` does not name is at its first level (no study used the old "any level" rule). A group without
  axes has its base as reference when the study names one.
- The objective also drives the race (dominates, duplicates); a candidate missing a weighted depth cannot win.
- Estimate: ~90 s per scored setup, 2 per group with candidates (none for a group of only its reference, unless an
  anchor). The recall task is not counted.

Left for wave 3, besides the list above: SCHEMA gets probes `score` and `recall`; README for `objective`, `anchor`,
group `axes`, `loss_max`, `score_text`, `score_positions`; the dashboard shows `quality`, `quality_why`, `score`,
`pending`, `recall`, `merit` and `summary()["anchor"]`. `evalkit explore --quality` still measures only distributions.

**GPU check (2026-12-18), wave 1 + 2 code, Qwen4-35B-A3B, text v1.** A script held the GPU lease and registered its
processes like a study, but wrote no study rows. ✔ llama.cpp IQ4_XS: 2,256 positions in 91 s (load 4 s); the 64k
recall task passed 6 of 6 in 17 s (45,225-token prompt). ✔ Strata IQ4_XS: 10,077 positions in 59 s with its load.
✔ QEngine A-KF: 10,077 in 87 s with its load, through its pipe. The three tokenizers give identical ids.
Strata against llama.cpp: -0.0021 ± 0.0178; QEngine against llama.cpp: -0.0190 ± 0.0275; QEngine against Strata
(10,077 positions): -0.0185 ± 0.0121. The first two match section 3. KL is about 25% under the trial's (top 10
stored, not 64): 0.033 and 0.093. Found and fixed (7ce30bf): Strata's conversation cache restored the previous
window's prompt, so the second window of a segment lost its first position; scoring now runs it with
`--conversation-cache-mib 0`. Each window's prefix is then read again whole (Strata reuses a prompt only when the new
one extends it). Not run: a whole study, or the recall task on Strata and QEngine.

**Wave 3** (parallel): `--adopt` (`evalkit/cli.py`, `evalkit/adopt.py`, its test); the dashboard's study tab, which
shows what `explore.summary` gives; docs (README, DESIGN, SCHEMA, LEARNINGS, and `evalkit/scoring.py` in CLAUDE.md's
owner table).

**Wave 3 record (2026-12-18).** Integrated on branch `quality-wave3` (b211e2f, from `quality-wave2`), not merged
into main. 3a adopt: `quality-w3-adopt` (3d8fb86: `evalkit/adopt.py`, `tests/test_adopt.py`, the `explore` parser
and dispatch in `cli.py`). 3b dashboard: `quality-w3-dashboard` (9f77fc9 Studies tab, `/api/studies`,
`/api/study?run=N`; e3e3d4e non-finite numbers as null). 3c docs: `quality-w3-docs` (e0ec42c: README, DESIGN,
SCHEMA probes `dist`/`score`/`recall`, LEARNINGS, CLAUDE.md rows for `scoring.py` and `runner.gpu_process`).
Integration fix (b211e2f): README's `--adopt` paragraph as built, the Studies tab in the dashboard paragraph, the
README example's kv level; `client/SKILL.md` lists `--adopt` (free without `--write`). ✔ 1,138 + 7 tests, lint.
✔ `--adopt` read-only on the live database (run 4, flashnext: adds `--moe-cache-mib 6144`, quality same): the
database's hash and main's git status unchanged. ✔ The dashboard's routes on a read-only copy (run 6; 99 is 404).
Review: a margin of `inf` was thought to break the tab's JSON; `_Scores.compare` already makes it None, the
dashboard's guard stays for NaN. Not run: the Studies tab in a browser (no browser or node), `--adopt --write` on a
real config, `--adopt` on a planned study (none exists; `explore_plan.combine` rebuilds stage 2 from the final
summary and refuses rather than guess when it can't). Choices made in wave 3:
- `--adopt` takes the whole difference between the base config and the pick's setup, the group's own `change`
  included (every candidate ran with it), and says when the reference differs from the base file: that part is not
  judged. It rebuilds the pick from the run's stored study and today's configs and refuses when that no longer
  resolves to the measured setup hash (a new build, a changed file): run the study again.
- `--write` edits only the changed setup lines, keeps comments, and checks the written file resolves to the pick.
  It replaces a config's existing `preferred:` note with the new evidence and adds none where there is none.
- The tab labels prefill by nominal depth (`@16k`), not the measured length the CLI shows (`explore._depth_label`
  is private), and shows no planned-study notes (`explore_plan.describe`).

## 8. Tests

On temporary databases, with made-up scores and small fake scoring programs. No model.

- **Comparison:** identical scores hold with margin 0; a constant loss above the margin is `DIFFERS`; a wide margin
  is `NOT_MEASURED`; different ids or text hashes refuse to compare.
- **Adapters:** Strata's prefix is sent first and one token short; a missing position is an error, never skipped;
  QEngine's output file is gone afterwards, also after a failure.
- **Order:** scoring stops at the first candidate that holds; a failed combination scores its single options; a
  reference with a stored score starts nothing; `--new` scores again.
- **KL:** a low KL needs no score; a high KL asks for one; `builds.py` gives the same verdicts as before.
- **Winner:** without `objective`, the fixture runs pick what they pick today; a base below `min_context` fails the
  dry run and starts no server.
- **Dry run** writes nothing and starts nothing.

## 9. Decisions

1. **`loss_max` 0.05.** The largest loss we accept not being able to rule out: about 5% less probability on the real
   token. The trial doesn't say what that costs in real use; only the smallest clear damage (+1.07) is known.
2. **A tiny but clear loss is rejected** (proposed). The alternative is to accept losses below a set size, which
   would let QEngine's 4-bit KV through.
3. **llama.cpp at 2,256 positions** (proposed), or 6–7 min per setup for the smaller margin.
4. **Recall check failed step 0: decided** (2026-12-18). The 64k recall task, as pass or fail, is used for KV and
   context options.

## 10. First use

Rewritten 2026-12-19. Studies are split by **model variant** (the weights: IQ4_XS, Q4_K_M, Q4_K_XL, A-KF), and each
variant is measured on every engine that runs it: the engine is a hyperparameter of the variant, like a cache size.
A study covers one variant (`evalkit lint` checks it), so a quant's speed is never weighed against another's
accuracy: choosing the size is yours, from the leaderboards. Phase A tunes each engine on each variant. Phase B
compares engines on the same weights, with llama.cpp as the anchor. The top pick of each variant becomes its
preferred config, and only that one runs the full suites. Every study uses `min_context: 110592` and
`objective: {decode: 1.0, prefill: {16384: 0.5}}`. Each one takes the GPU, so it is queued only with your OK.

**Only speed and quality count (decided 2026-12-19).** RAM and VRAM use don't matter: more RAM for more speed is
fine. Studies from step 3 on set `ignore_ram: true`. RAM then counts in neither the race nor the pick, and within 3%
the candidate changing the fewest options wins, so a config changes only for a clear speed gain. This replaces 4.7's
"least RAM wins" for these studies. The Strata and QEngine picks of phase A stay the same under it: Strata Q4_K_XL
`resident_budget=g16` was clearly faster (1.032x), and the others were within 3% of their reference.

| Variant | llama.cpp | Strata | QEngine |
|---|---|---|---|
| IQ4_XS | `qwen4-35b-a3b-iq4xs-ngram-iq4nl-ram` | `qwen4-35b-a3b-iq4xs-strata` | none |
| Q4_K_M | `qwen4-35b-a3b-q4km-ngram-iq4nl-ram` | `qwen4-35b-a3b-q4km-strata` | none |
| Q4_K_XL | `qwen4-35b-a3b-q4kxl-ngram-iq4nl-ram` | `qwen4-35b-a3b-q4kxl-strata` | none |
| A-KF | none | none | `qwen4-35b-a3b-qengine-akf` |

**1. Merge and sync.** Done 2026-12-18 (68cd814).

**2. Phase A: tune each engine on each variant.**

| Engine | Study | State | Pick |
|---|---|---|---|
| Strata | `qwen4-35b-a3b-strata-tune` (now in `explore/history/`, it held both quants), run 9 (2026-12-19) | done; Q4_K_XL's pick adopted 2026-12-19 | IQ4_XS: the config as it is (262.7 tok/s on the 4k answer). Q4_K_XL: `resident_budget=g16`, 3% faster (5.3 GiB more RAM held, which does not matter); a data option, so trusted without a score |
| QEngine | `qwen4-35b-a3b-qengine-tune`, run 7 (2026-12-18) | done (run 8 interrupted, not needed) | A-KF: the config as it is (312.6 tok/s, 40.3 GiB) |
| llama.cpp | `qwen4-35b-a3b`, run 1 (2026-12-14) | **partly done** | only the n-gram table and the expert cache were tuned. The drafter length (MTP 2, where Strata's pick drafts 3) and the drafter type were never measured |

What phase A showed:
- On Strata and QEngine nothing beat the config. The KV options (`kv_q4`, `kv_k8v4`, QEngine `kv: q4`) were 2–9%
  slower and saved no RAM worth having. Each one passed the 64k recall task. None was scored, because the order of
  scoring (4.6) scores only candidates ranked above the reference.
- QEngine's MTP drafter `holds` with +0.000 ± 0.000 and KL 0. That is expected: a drafter does not change what the
  text score reads (4.1, "Not covered").
- **Bug:** Strata's `drafter_spec=s1` did not start, on both packs. A native pack needs `--spec` of at least 2. Fix
  `explore/options/strata.yaml` (drop `s1`, or limit it to packs that are not native) before Strata is tuned again.
- No reference score exists yet for any engine, so phase B scores every pick for the first time: about 1.5 min on
  llama.cpp and about 1 min on Strata and QEngine.

**3. Next: finish phase A on llama.cpp** with two planned studies, one per variant:
`explore/qwen4-35b-a3b-iq4xs-llamacpp-tune.yaml` and `-q4kxl-llamacpp-tune.yaml` (group `llama` on today's configs;
written as one study with both groups, split when studies came to cover one variant, with the same candidates). Options: `drafter_length` (d1, d3, d4), `drafter_type` (none), and `kv_q8`
where the planner finds a spill (Q4_K_XL). `context` is left out: `min_context` is the configs' context. It is
needed first, because llama.cpp is the anchor of phase B: an untuned anchor makes the other engines look better than
they are. Written 2026-12-19; `--dry-run` and lint pass. `--survey` (2026-12-19, GPU idle): IQ4_XS fits the GPU
whole (21.4 of 21.5 GiB), so no `kv_q8`; Q4_K_XL runs ~3.9 GiB from RAM, so `kv_q8` (frees 1,261 MiB, with the recall
task). 11 candidates: d1, d3, d4 and no drafter in each group, plus `kv_q8` on Q4_K_XL. The estimate is ~94 min if
every candidate runs both rounds; the race drops most after round 1 (Strata's 14 took 20 min). Not queued.

**4. Phase B: one study per variant, across engines.**
- `explore/qwen4-35b-a3b-iq4xs-engines.yaml` and `-q4kxl-engines.yaml`: groups `llama` and `strata` as their configs
  stand after phase A (adopt each phase A pick first), `anchor: llama`.
- QEngine A-KF is a variant of its own (KF4 experts, INT8 dense): QEngine is its only engine, so its phase A pick is
  its top pick. It is compared with IQ4_XS on the leaderboards, not in a study.
- Q4_K_M (downloaded 2026-12-19): `explore/qwen4-35b-a3b-q4km-tune.yaml` does phases A and B in one planned study
  (groups `llama` and `strata`, `anchor: llama`).
- Each study adds only speed rounds and the first scores of its picks, about 20 min.
- The engine that wins a variant gets `preferred:` (with the evidence); the other engine's config stays `active` or
  moves to `configs/archive/`. Adopting a pick makes a new config version, so earlier answers go out of date (any
  llama.cpp drafter change).

**5. Full suites** (`hard-coding`) on the preferred config of each variant only, queued separately. They judge the chosen
configs and feed the leaderboard. They are never used to choose between setups.
