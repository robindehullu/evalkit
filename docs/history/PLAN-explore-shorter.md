# Plan: shorter studies

Written 2026-12-19, rewritten the same day after replaying study run 10 (`qwen4-35b-a3b-llamacpp-tune`) against
it. Status: **steps 1 to 8 built** (section 3: `explore.cut`, checks in `tests/test_explore_cut.py`; section 4:
`explore.near_boundary`, `explore_plan.engine_noise`, checks in `tests/test_explore_rounds.py`; section 5:
`explore.deep_depths`, checks in `tests/test_explore_depths.py`; step 4: the docs; step 5: `Engine.architecture`,
checks in `tests/test_explore_architecture.py`; step 6: `explore_plan.history_priors`, checks in
`tests/test_explore_priors.py`; step 7: `explore_plan.online_priors`, checks in
`tests/test_explore_online_priors.py`; step 8: `objective: {turn: ...}`, `explore_plan.turn_mix`,
`explore.turn_probe`, checks in `tests/test_explore_turn.py`); the rest is direction. Section 8 lists the
decisions still open; step 2 took the proposals of 8.2 (the largest change, 10 candidates), step 3 the proposal of
8.1 (the reference and the pick).
Section 9 proposes seconds per agent turn in place of the weighted objective.

## 1. Goal

A study should reach its pick with as few server starts and probe seconds as it can, without changing how the pick
is made. The rules in DESIGN.md ("Picking a winner") stay as they are:
- only a measurement under the study's own probes counts for a pick;
- a candidate whose quality differs or was not measured cannot win on speed alone.

Three changes do most of the work: stop a losing candidate within its round (section 3), run a second round only
where it can change a decision (section 4), and measure deep prefill only where it is used (section 5). Priors from
earlier studies (section 6) order and explain a plan; on today's data they save little time and must not skip
options.

## 2. Where a study's time goes

Run 10, 17 rounds of a candidate (45.4 min) measured by 11:07. One round, from load to the next load:

| Part | IQ4_XS | Q4_K_XL (spills 3.9 GiB) | Used by the pick |
|---|---|---|---|
| cold load | 18 s | 22 s | no |
| `long` (4096 tokens) | 24-33 s | 34-40 s | yes: decode |
| `dist` (KL for quality) | 7 s | 8 s | quality only |
| `prefill:4096`, `prefill:16384` | 9 s | 22 s | yes: 16384 |
| `prefill:32768`, `prefill:65536` | 41 s | 112 s | no |
| `recall` (KV options, round 1) | | 31-45 s | quality only |
| one round in all | ~105 s | ~205 s | |

What the race did:
- Every losing candidate ran exactly one round, in run 10 and in runs 5, 7 and 9. Racing already gives a loser no
  second round.
- A loser still ran its whole first round. Seven of run 10's nine stage-1 options lost.
- Rounds 1 and 2 of one candidate barely differ on llama.cpp (22 candidates): `long` by 0.25% on average, 0.65% at
  most; `prefill:16384` by 0.35% on average, 1.46% at most. The tie margin, `explore.TIE`, is 3%. QEngine is as steady
  (1.84% at most, 4 candidates). Strata is not: its `long` decode moved 30.8% between rounds once (run 6).
- Prefill at 32768 and 65536 took 21.0 of the 45.4 minutes and is not part of the objective.

## 3. Cut a candidate within its round

**Probe order.** First the probes the objective reads, then the rest:
`first`, `decode:*`, `long`, `prefill:<each depth in the objective>`, **the check**, `dist`, the other depths, `end`,
`recall`.

**The check.** With the objective's probes measured, the candidate's value is already the one the race will see
after the round. It is compared with the reference's same probes in this study (its latest round), using the race's
own functions:
- With `ignore_ram: true`, in stage 1: the candidate stops when it is not clearly faster than the reference
  (`value <= reference × (1 + TIE)`). It cannot win, since a tie goes to the setup that changes fewer options, and it
  cannot be combined, since stage 2 takes only options that helped (`explore.improves`).
- With `ignore_ram: true`, in stage 2: it stops when a trusted candidate that ran the same probes is clearly faster
  (`explore.dominates`, as the race does).
- A grid study (`axes:`) has one stage but takes the stage-2 rule. Its candidates change different numbers of
  options, so one within TIE of the reference can still win a tie against a faster candidate that changes more
  (reference 1.00, one option 1.03, two options 1.06: the one-option candidate is picked).
- With RAM counted, nothing is cut before the `end` snapshot: a slower candidate that holds less RAM can still stay
  in the race.
- A candidate is never cut on decode speed alone. In run 10, `drafter_type=none` on Q4_K_XL decoded 6% slower than
  the reference, prefilled 32% faster, and won.
- No cut is made when the reference has no measurement of these probes, or one of them failed.

**Recording.** The candidate stores its `end` snapshot before it stops, so the round counts in `explore.summary`.
It leaves with `out_after_round` set to this round and a reason that names the probes it was cut after. A resumed
study keeps the decision, as it keeps the race's.

**What it costs.** A losing candidate skips `dist`, its deep prefill and `recall`: its quality was never going to
count.

**Run 10:** the seven losers would have taken ~55 s each on IQ4_XS and ~80 s on Q4_K_XL instead of ~105 s and
~205 s. That saves **9.6 min**, and every decision stays the same.

## 4. A second round only where it can change a decision

**Engine noise.** For each engine and objective probe, the largest round-to-round change seen in this machine's
earlier studies (`explore_measure`, candidates with two complete rounds, the same GPU). It is a history fact
(section 6), stored in the run's spec under `noise`, so a resumed run keeps its decisions.

**The rule.** After round 1 a candidate runs again only when its value is within the noise of a boundary:
- the reference's `× (1 + TIE)`, which decides whether an option helped;
- the group's best, which decides the pick.

Also:
- The pick of the last stage always gets a second round. Its reported numbers then come from two rounds.
- In round 2 the reference runs first. When it moved more than the noise since round 1, every surviving candidate
  runs round 2, as today. This replaces the protection that interleaving gives against drift.
- A group whose only candidate left is its reference runs no more rounds.
- An engine without enough history (decision 8.2) runs every round, as today. Strata keeps its second rounds.

**Run 10:** `drafter_type=none` (1.051) and `kv_q8=q8` (1.052) are 2.0-2.1% above the 1.03 boundary. That is
outside llama.cpp's noise, so neither needs round 2 (5.9 min). The IQ4_XS reference ran its round 2 alone (1.7 min).
That saves **7.6 min**.

## 5. Deep prefill only where it is used

`prefill:32768` and `prefill:65536` show how a setup holds up at long context. The objective does not read them. Two
ways (decision 8.1):
- **Measure them for the reference and the pick only.** They run in the reference's rounds and the pick's second
  round. In run 10, beyond the cut, this saves ~3 min (the two stage-1 survivors). Across a study it saves most of the
  21 min these depths took.
- **Add them to the objective.** Then they belong to the probes the cut reads first, and they save nothing.

## 6. Priors: what earlier studies and upstream sources say

A **prior** is what is known about an option before the study measures it. It shapes the plan and never picks the
winner.

### 6.1 What priors may and may not do

**May:**
- order the options and size their levels, as `sizes:` does today;
- give the engine noise of section 4;
- show, in `evalkit explore <name> --survey`, `--dry-run` and `--report`, what each option did in matching studies,
  including options that were clearly worse ("5.0% slower in run 5, same build").

**May not:**
- skip an option whose `when` holds, or cut it before its objective probes;
- stand in for a measurement;
- move a candidate into or out of the trusted states.

Dropping an option a prior calls useless is a person's edit to the study's `consider:`, kept in git. It is never the
planner's call. Two reasons:
- **Results flip on facts.** In run 10, `drafter_type=none` lost 18% on IQ4_XS, where nothing spills, and won 5% on
  Q4_K_XL, which spills 3.9 GiB. A 4-bit KV cache lost on Strata and QEngine, and `kv_q8` won on llama.cpp.
- **A known loser is now cheap.** With the cut, re-measuring one costs one partial round (~55-80 s here). The plan's
  earlier lever, "one round instead of all for an option near zero", saved nothing: racing already gave every loser
  only one round.

### 6.2 History priors (evidence)

Earlier `explore_*` rows measured an option on this machine:

| What | Where it is stored |
|---|---|
| The survey's facts | `explore_run.spec`, key `facts` (one dict per group) |
| The GPU | `explore_run.environment` |
| The engine and its build | the candidate's resolved spec (`explore_candidate`) |
| The option and its level | the candidate's axes, and `stage` and `rationale` for planned studies |
| The effect and the quality | `explore_measure` rows, and the verdict `explore.judge` gives |
| The model's architecture | `explore_run.spec`, `facts`, key `architecture` (step 5); absent in earlier runs |

Per option and level, a history prior gives:
- the measured effect on the objective;
- the quality state and the score difference with its margin. Not KL: KL says that predictions changed, not that
  they got worse;
- the engine build, the GPU, and how many studies stand behind it.

**What matches.** An earlier group matches when all of these hold:
- It ran on the same engine and the same GPU.
- **Whether the model spills (`spill_mib > 0`) is the same, for every option.** `drafter_type` reads no fact, so
  the earlier rule would have counted IQ4_XS's loss as evidence for Q4_K_XL.
- The option's `when` gives the same answer on the earlier facts as on today's.
- Each size fact the option's `when` and `sizes:` read is within a factor of two (decision 8.3).

A study of the same architecture ranks above one of another architecture. Facts that describe the moment rather
than the model and the machine never take part in matching: `ram_available_mib`, `gpu_other_mib`,
`gpu_servers_ignored_mib` and `estimate`.

**Run 10 had none.** It was the first llama.cpp study of `drafter_length`, `drafter_type` and `kv_q8` on this
machine. Run 7 had one match: run 5 had measured QEngine's MTP and fixed drafters 5.0% and 6.5% slower, and run 7
measured both again.

### 6.3 Online priors (hypotheses)

Release notes, upstream issues and discussions say which options exist and when they matter. The effect sizes they
quote are anecdotal, unversioned and measured on other hardware.

- **A person collects them, never the planner while it makes a plan.** The person starts the step (for example, by
  asking Claude to search) and reviews what it finds.
- **Queries may name public things only:** the engine, the option, the model family. Never this project, this
  machine or anything else private.
- **What survives review goes into the engine's catalogue** (`explore/options/<engine>.yaml`) as a `prior:` entry on
  the option: source URL and date, the claimed effect, the conditions it was seen under (hardware, engine version,
  the facts it depends on), and a confidence (`low`, `medium`, `high`). `evalkit lint` checks the format, and git
  keeps the history.

Online priors only explain options (as built, step 7: they do not order them either). They are shown apart from
history priors.

### 6.4 Reproducible plans, no automatic weighting

The priors and the noise a plan used are stored in `explore_run.spec` beside `facts`, under `priors` and `noise`. A
resumed run keeps its plan, and the report shows what the planner saw, even after later studies change the history.
The report shows each prior beside the effect measured. A person corrects a `prior:` entry or the matching rule. The
planner does not tune itself.

## 7. Owners and steps

The race's rules have one owner, `evalkit/explore.py` (`eliminate`, `dominates`, `improves`). The check in section 3
and the round rule in section 4 call one function there that `eliminate` also uses. There is no second copy of the
rule. History queries, priors and noise belong to `evalkit/explore_plan.py`. The report and the dashboard show what
these return and compute nothing.

Steps 1-3 are independent of priors and give most of the saving. Do them first.

1. **The cut within a round** (section 3): the probe order in `explore.run_candidate`, the check, the recording.
   Checks, with `tests/fake_server.py`:
   - a candidate slower than the reference stops after the objective's probes, its round counts, and its reason is
     stored;
   - a candidate slower on decode but faster on prefill is not cut;
   - with RAM counted, nothing is cut;
   - a resumed study keeps the cut.
2. **Adaptive rounds** (section 4), built: engine noise from history, the round rule in `explore._run_stage`, the
   reference first in round 2, no rounds for a reference left alone, the pick's rounds after the last stage. As
   built:
   - "Within the noise of a boundary" is tested with the race's own functions: a candidate runs again when moving its
     value by the noise either way changes a decision (`explore.decisions`: who the race stops, in stage 1 of a
     planned study the options that helped, after the last stage what the pick prefers). No boundary is written out
     a second time.
   - A speed's noise is per engine and per speed the objective reads (`decode`, `long`, `prefill:<depth>`); the
     value's noise is the largest of them. On today's data llama.cpp's is 1.46% (`prefill:16384`), as section 2 says.
   - Only with `ignore_ram: true`: with RAM counted, a decision reads RAM, which moves between rounds by GiBs.
   - Stage 2 has no reference among its candidates, so it has no drift check, as before (stage 2 was never
     interleaved with the reference).
   - The pick's round after the last stage goes to the candidate `ranking` puts first; the scoring after it can pick
     another one, which then reports one round.
   - The decision to skip a round is not stored: it is recomputed from the stored noise and measurements, which give
     the same answer on resume.
3. **Deep depths** (section 5), built with the proposal of 8.1. As built:
   - "Deep" is every depth of `probe.depths` deeper than every depth the objective reads (`explore.deep_depths`;
     every depth when it reads none). Run 10: 32768 and 65536. Shallower depths it does not read (4096) cost a few
     seconds and stay in every round.
   - In a study that races, a candidate's first round leaves them out (`explore._Rounds.skip`). The reference measures
     them in every round, a candidate in its rounds after the first: the pick's second round, and that of a candidate
     near a decision. An engine without enough history gives every survivor round 2, so every survivor measures them.
   - A study of one round measures them for the reference only; the pick has no second round to measure them in.
   - A study that does not race (`race: false`) measures every depth of every candidate, as before.
   - The probe settings are unchanged, so a resumed study keeps its run (`study_hash`). The report notes under the
     table where the deep depths were measured.
4. **Docs**, built. Steps 1-3 updated DESIGN.md ("Studies race" and the paragraphs after it) and README.md
   (`objective`, `ignore_ram`) as they landed. This step:
   - SCHEMA.md lists the keys of `explore_run.spec` under the table: `probe`, `variant`, `facts`, `plan`, `noise`,
     `score_fresh`. `priors` is not there: nothing writes it before step 6, which adds it to SCHEMA.md.
   - DESIGN.md, "Planned studies", points to that list.
   - README.md: `rounds` is the most a candidate runs; the reference runs later rounds only while another candidate
     of its group is left.
5. **Record the architecture as a survey fact**, built. It is read from the model's files through the engine's
   adapter, `Engine.architecture`. As built:
   - llama.cpp: the GGUF's `general.architecture` (`evalkit/engines/gguf.py` reads the header only); Strata: the
     same key in `model.native`; QEngine: `model_type` in the checkpoint's `config.json`. Other engines: unknown.
   - Each engine has its own names: on this machine `qwen4exp` (llama.cpp, Strata) and `qwen4_moe` (QEngine) are the
     same model. History priors match within one engine (6.2), so they never compare across engines.
   - It is one of `explore_plan.FACTS`, so a `when` may read it. Facts stored before it existed read it as unknown.
   - `--survey` and the start of a planned run show it beside the group's name.
6. **History priors** (section 6.2), built: the query over `explore_run`, `explore_candidate` and
   `explore_measure`, the matching rule and the ordering, shown in `--survey`, `--dry-run` and `--report`. The run's
   spec stores them under `priors`, listed in SCHEMA.md. As built:
   - The evidence is every stage-1 candidate of an earlier **planned** run that changed one option, read through
     `explore.summary` (no second copy of the race's or the judge's rules). Grid runs have no facts to match, so
     they give none: run 5's drafter axis is not evidence for run 7, as section 6.2 assumed.
   - The effect is read on **this** study's objective (`explore.merit` against that run's reference), so evidence
     from a study with another objective compares; it is null where that run did not measure a speed this one reads.
   - The match is section 6.2's rule with a factor of two (decision 8.3). A fact not known on either side does not
     match. Strata and QEngine cannot tell whether a model spills, so they get no priors: on run 9's data, Strata's
     IQ4_XS and Q4_K_XL groups would otherwise be evidence for each other.
   - Ordering: per group the options run by the best effect their evidence shows (quality not `differs`), those
     without evidence as no change. Nothing is skipped.
   - **Sizing from priors is not built.** A level is sized from today's facts (`sizes:`), and a match already needs
     the facts a size reads within a factor of two, so an earlier level would be a level sized on other facts. With
     the cut, a level costs one partial round. Open if a study shows it would save one.
   - A resumed run keeps the priors it stored; a run from before step 6 keeps its order (no priors).
   - Tried read-only on the database: for run 10's study, `drafter_type=none` gives −18.1% where nothing spills
     (IQ4_XS) and +5.1% where 3.9 GiB spills (Q4_K_XL), each only for its own group.
7. **Online priors** (section 6.3), built: the `prior:` format, its lint check, shown beside the history priors.
   README.md says how to add a `prior:` entry. As built:
   - An option's `prior:` is a list. Each entry: `source` (a URL), `date` (not after today), `claim` (what the source
     says, in its own terms), `confidence` (`low`, `medium`, `high`); optional `hardware`, `version` and `when` (the
     facts the claim depends on, an expression as in an option's `when`). The schema is `specs.PRIOR`; a study's
     `options:` block cannot add one.
   - `explore_plan.online_priors` gives, per option a group can use, its entries with `holds`: what their `when`
     says on the group's facts (true, false, not known). `--survey` and `--dry-run` show them as "upstream:" lines
     under the option, after its "earlier:" lines; the report under its plan lines.
   - **They do not order the plan.** A claim measured on other hardware and builds does not rank against an effect
     measured here, and the order is history's. Open if a study shows that it would help.
   - They are not stored in the run's spec: no decision reads them, so a resumed run has nothing to keep. The report
     reads the catalogue as it is now, so a corrected entry shows corrected.
   - No catalogue has an entry yet: collecting them is a person's step (section 6.3).
8. **Seconds per agent turn** (section 9), built, with decisions 8.4 and 8.5 settled (below). As built:
   - A study names `objective: {turn: agent}` (the mix of the agent tasks' answers) or `{turn: {new_tokens: N,
     out_tokens: M}}` (its own). It stands alone: no `decode` or `prefill` beside it.
   - **The mix** (`explore_plan.turn_mix`): every valid answer of a harness task that took more than one turn,
     totals of new input (the server's `prompt_n`, so a cache miss counts in full) and output (thinking included)
     over the turns. On today's database: 72 sessions, 1423 turns, 6 config versions; **1082 new input and 2190
     output tokens per turn**. No llama-swap or server logs of real agent sessions exist on this machine, so the
     agent tasks are the source. `explore_plan.run_objective` writes the mix into the run's `objective` when it
     starts; a resumed run keeps it.
   - **One probe for both speeds** (`explore.turn_probe`): `turn:prefix` reads a code prefix of about
     `probe.turn.depth` tokens (default 32768; the agent harness's files, `explore.code_text`) into the prompt cache,
     then `turn` sends it again with `new_tokens` (2048) of new code and asks for a rewritten function, up to
     `out_tokens` (512). Its prompt tok/s is the new input's on the cached prefix; its decode tok/s is code at depth.
     A server that computed more than twice the new tokens did not reuse the prefix: the probe is an error.
   - It runs right after `first`; the check (section 3) reads it, then the decode probes run. A loser skips them.
   - The turn settings are part of the probe settings (and the hash) only in a turn study, so other studies keep
     their runs. Lint: `probe.turn` needs a turn objective, and the base context must hold the probe.
   - Engine noise has two more speeds, `turn:prefill` and `turn:decode`. No engine has history of them yet, so turn
     studies run every round until ten candidates have two.
   - The report prints the mix and three columns: the turn's prompt and decode tok/s and its seconds.
   - A cache miss is modelled at the cached-prefix speed. The harness's sessions are short (median deepest prompt
     ~26k tokens) and their tool output is small, so a heavier agent would read more per turn. Both are open
     when real session logs exist.
   - On this mix, run 10's Q4_K_XL pick (`drafter_type=none`: prefill 33% faster, decode 6% slower) would lose:
     from section 9's numbers, ~3.3 new tokens per output token is its break-even, and the mix has ~0.5. Not
     measured: no turn study has run.

**Run 10 with steps 1-3:** about 20 of its ~49 minutes of speed rounds saved (9.6 + 7.6 + ~3), with the same
decisions. Scoring time is not counted.

## 8. Open decisions

1. ~~Deep prefill (32768, 65536): measured for the reference and the pick only (proposed), or part of the
   objective.~~ Settled: the reference and the pick (step 3).
2. Engine noise: the largest change seen (proposed) or a multiple of the average. How many earlier candidates
   with two rounds an engine needs before its noise is trusted (proposed: 10; llama.cpp has 22, Strata 5, QEngine 4).
3. The size band for a history match: a factor of two (built, `explore_plan.SIZE_BAND`), or a band from the
   option's `sizes:` levels.
4. ~~The turn mix of section 9: where it comes from, and whether one mix serves every study or each study names
   its own.~~ Settled: the agent tasks' answers (no logs of real sessions exist), and a study may name its own
   (step 8).
5. ~~Whether section 9 replaces the weighted objective, or is one more objective a study may name.~~ Settled: one
   more objective; studies switch by editing their `objective` (step 8).

## 9. Objective: seconds per agent turn

The goal is the fastest setup for agentic coding. Every study today ranks on `{decode: 1.0, prefill: {16384: 0.5}}`,
a weighted geometric mean of speed ratios. It values a 1% prefill gain at half a 1% decode gain whatever a turn looks
like. What a gain is worth depends on the share of a turn's time it takes.

**The objective.** The modelled time of a turn, lower is better, against the reference as `merit` is today:

    turn time = Σ over turn kinds: share × (new input ÷ prefill speed + output ÷ decode speed)

Prefill and decode then weigh what they cost, with no hand-set weights. An equal relative gain in decode beats one
in prefill unless a turn reads more new tokens per token it writes than the ratio of the two speeds (run 10: 12× on
Q4_K_XL, 22× on IQ4_XS).

**Run 10 shows why one weight cannot do.** On Q4_K_XL, `drafter_type=none` (decode 6% slower, prefill 33% faster)
pays only when a turn reads more than ~3.3 new tokens per token it writes. Computed from run 10's speeds, not
measured:

| Turn | Reference | `drafter_type=none` |
|---|---|---|
| 1k in, 400 out (tool call) | 4.0 s | 4.05 s |
| 5k in, 300 out (reads a file) | 6.0 s | 5.3 s |
| 1k in, 2000 out (thinks, writes code) | 17.2 s | 18.1 s |
| prompt cache miss: 24k in, 300 out | 19.5 s | 15.5 s |

**What it needs.**
- **The turn mix**: new input and output tokens per turn (thinking included), and how often the prompt cache
  misses, from real agent sessions (decision 8.4). Stored in the run's spec, as `noise` is, so a resumed run keeps
  its decisions.
- **Prefill as an agent sees it**: a few thousand new tokens on top of a cached 30-60k prefix. Today's
  `prefill:<depth>` probes are cold, with the cache off: that is the cache-miss turn only.
- **Decode at agent depth, on code-like text.** The `long` probe decodes a prose essay at ~34 tokens of context;
  without a drafter, decode falls ~12% by 98k. A drafter's gain depends on the text, so prose may undervalue it for
  code.
- **The decode prompts must run.** Since commit `638942f` removed `tasks/speed/`, `explore.speed_prompts` returned
  nothing and studies 5 on measured no `decode:*` probe. Fixed in `80ed812`.

**Effect on sections 3 to 5.** The cut reads whatever probes this objective uses. Decision 8.1 becomes: measure
prefill at agent depth, and keep the cold deep depths for the reference and the pick. Run 10's savings and pick in
sections 3 and 4 were computed under the weighted objective and change with it.

Quality scoring is unchanged: it decides only which candidates may win.
