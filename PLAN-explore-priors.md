# Plan: priors for planned studies

Written 2026-12-19. Status: **direction, nothing built.** Section 5 lists the decisions still open.

## 1. Why

A planned study (`consider:`, `evalkit/explore_plan.py`) keeps the options whose condition (`when`) holds on the
survey's facts and then measures each one. It knows nothing about what earlier studies measured. Every study
therefore spends stage 1 on options that never helped on a model with the same facts, and it ranks the options
it keeps in catalogue order.

A **prior** is what is known about an option before the study measures it. It shapes the plan and never picks the
winner. The rules in DESIGN.md ("Picking a winner") stay as they are:
- only a measurement under the study's own probes counts for a pick;
- a candidate whose quality differs or was not measured cannot win on speed alone.

## 2. Two sources, kept apart

They deserve different trust, so they are stored apart and shown apart.

### 2.1 Our own history (evidence)

Earlier `explore_*` rows measured an option on this machine. All of it is in the database:

| What | Where it is stored |
|---|---|
| The survey's facts | `explore_run.spec`, key `facts` (one dict per group; `explore.py` writes it, a resumed run reads it back) |
| The GPU | `explore_run.environment` |
| The engine and its build | the candidate's resolved spec (`explore_candidate`) |
| The option and its level | the candidate's axes, and `stage` and `rationale` for planned studies |
| The effect and the quality | `explore_measure` rows, and the verdict `explore.judge` gives (same, holds, differs, not measured) |
| The model's architecture | **not stored**: step 1 adds it |

A history prior gives, per option and level:
- the measured effect on the study's objective;
- the quality state and the score difference with its margin (not KL: KL says that predictions changed, not that they
  got worse);
- the engine build, the GPU, and how many studies stand behind it.

**What matches.** An earlier group matches when all of these hold:
- It ran on the same engine and the same GPU.
- The option's `when` gives the same answer on the earlier facts as on today's. An expert cache that only matters
  when experts spill matches studies where they spilled.
- Each size fact the option's `when` and `sizes:` read is within a factor of two (decision 5.1).

A study of the same architecture ranks above one of another architecture.

Facts that describe the moment rather than the model and the machine never take part in matching:
`ram_available_mib`, `gpu_other_mib`, `gpu_servers_ignored_mib` and `estimate`.

### 2.2 Online sources (hypotheses)

Release notes, upstream issues and discussions say which options exist and when they matter. The effect sizes they
quote are anecdotal, unversioned and measured on other hardware.

- **Collected by a person, never while a plan is made.** The person starts the step (for example, by asking Claude to
  search) and reviews what it finds.
- **Queries may name public things only:** the engine, the option, the model family. They never name this project,
  this machine or anything else private.
- **What survives review goes into the engine's catalogue** (`explore/options/<engine>.yaml`) as a `prior:` entry on
  the option:
  - source URL and date;
  - the claimed effect;
  - the conditions it was seen under (hardware, engine version, and the facts it depends on);
  - a confidence (`low`, `medium`, `high`).

  `evalkit lint` checks the format, and git keeps the history. A run records its commit, so the priors that shaped a
  plan can be recovered.

## 3. What a prior may and may not do

**May:**
- order the options;
- size their levels, as `sizes:` does today;
- shorten stage 1 for an option whose priors call it near-null for this fact pattern (decision 5.2):
  - it runs one round instead of all of them;
  - if that round shows it helping by more than `explore.TIE`, it gets the remaining rounds like any other option;
  - otherwise it leaves the race with the reason "near-null prior, confirmed in one round".

**May not:**
- skip an option whose `when` holds;
- stand in for a measurement;
- move a candidate into or out of the trusted states.

**Reproducible plans.** The priors a plan used are stored in `explore_run.spec` beside `facts`, under `priors`. A
resumed run keeps its plan, and the report shows what the planner saw, even after later studies change the history.

**No automatic weighting.** The report shows each prior beside the effect measured, so it shows how often priors
were right. A person acts on that: they correct or delete a `prior:` entry, or change the matching rule. The planner
does not tune itself.

## 4. Owners and steps

The owner is `evalkit/explore_plan.py`: matching, the priors a plan uses, and what they change. The report and the
dashboard show what it returns and compute nothing.

1. **Record the architecture as a survey fact.** It is read from the model's files through the engine's adapter (for
   llama.cpp, the GGUF's `general.architecture`). Add `facts` and `priors` to `explore_run.spec` in SCHEMA.md.
2. **History priors.** Build the query over `explore_run`, `explore_candidate` and `explore_measure` and the matching
   rule in section 2.1. Order and size options by them. Store `priors` in the run's spec, and show them in
   `evalkit explore <name> --survey` and `--report`.
3. **The shortened stage 1** (section 3), with a check that a near-null prior can neither skip an option nor make it
   win without its full rounds.
4. **Online priors:** the `prior:` format, its lint check, and showing those priors beside the history priors.
5. Document in DESIGN.md ("Planned studies") why priors work this way, and in README.md how to add a `prior:` entry.

## 5. Open decisions

1. The size band for a match: a factor of two, or a band from the option's `sizes:` levels.
2. "Near-null": proposed as an effect within `explore.TIE`, with quality `same` or `holds`, in at least two matching
   studies, and no matching study where it helped. Is one study enough?
3. Whether an online prior with `high` confidence may also shorten stage 1, or only order and size options (proposed:
   only order and size).
