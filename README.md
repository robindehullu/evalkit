# evalkit

Benchmarks for the local LLMs on the desktop: versioned tasks, suites, configs and graders, all results in one
SQLite database (`data/evalkit.sqlite`). Design and concepts: [DESIGN.md](DESIGN.md).
Tables, query views and example SQL: [SCHEMA.md](SCHEMA.md). Naming rules: [NAMING.md](NAMING.md).

## Quick start

```bash
cd ~/bench/evalkit
uv sync --extra judge --extra ui        # once
.venv/bin/evalkit migrate                              # after pulling new code: bring the database to its schema
.venv/bin/evalkit sync                                 # after editing tasks, suites, configs or models.yaml
.venv/bin/evalkit list suites
.venv/bin/evalkit queue add -s quality-easy -c qwen4-35b-a3b-iq4xs-ngram-iq4nl-ram    # every real run goes through the queue
.venv/bin/evalkit queue list                           # the items, the worker and who holds the GPU
.venv/bin/evalkit run -s speed-memory -c qwen4-35b-a3b-iq4xs-ngram-iq4nl-ram   # by hand: refuses while the GPU is in use
.venv/bin/evalkit grade                                # grade answers that lack a grade at the grader's current version
.venv/bin/evalkit judge status                         # answers waiting for an LLM judge
.venv/bin/evalkit judge export [-s SUITE]              # blind batch -> data/judge/<batch>/items.md (graded in Claude Code)
.venv/bin/evalkit judge import data/judge/<batch> --model claude-opus-5-5
.venv/bin/evalkit override <answer id> --score 0.4 --passed no --reason "..."   # correct one grade
.venv/bin/evalkit report -s quality-easy --by label
.venv/bin/evalkit ui                                   # Datasette on 127.0.0.1:8001
```

Which way of running a model is fastest on this machine (table in RAM or on SSD, cache sizes, flags) is an
exploration study, not a set of extra configs: `explore/<name>.yaml`, run with `evalkit explore <name>` or queued
with `evalkit queue add -e <name>`, read with `evalkit explore <name> --report` (DESIGN.md).

From another device, Claude Code uses evalkit over SSH with the `evalkit` skill ([client/SKILL.md](client/SKILL.md)).

## The database: migrate, sync, read

Three steps, each explicit:

- **`evalkit migrate`** brings `data/evalkit.sqlite` to the schema the code needs: numbered steps in
  `evalkit/migrations.py`, each run once and recorded in `meta.schema_version`. Back up the database first
  (`sqlite3 data/evalkit.sqlite ".backup data/evalkit-before-<what>-<date>.sqlite"`). It refuses while a process
  holds the GPU (a crashed run does not count: its process is gone). `evalkit migrate --status` shows the version and the pending steps and changes nothing. Every other
  command refuses a database whose schema is behind the code (and says to run `evalkit migrate`); a new database is
  made by `evalkit migrate` too. `migrate` refuses a database newer than the code (update evalkit instead).
- **`evalkit sync`** reads the repo (tasks, suites, configs, `models.yaml`, harnesses, the model files' and server
  binaries' dates) into the database: new task and suite versions, config info, answer-format states. It checks
  every file against its schema first (`evalkit/specs.py`) and writes nothing when one is broken. It remembers a
  fingerprint of what it read and does nothing when nothing changed; `--force` syncs anyway. `evalkit run` refuses
  to start while a sync is due; `evalkit run --sync` syncs first, and the run queue always runs items that way, so
  a queued run uses the files as they are when it starts (its log shows the sync).
- **After merging new evalkit code** (ask first: the queue may be running): put the queue on hold (`evalkit queue
  hold`) and wait until nothing runs, stop the dashboard (it runs the old code), back up the database, run `evalkit
  migrate`, run `evalkit sync` once, then `evalkit queue release` and start the dashboard. When a grader's code
  changed, run `evalkit grade` too (see Grading). A change without a schema step needs none of this for the queue: a
  running worker moves to the new code by itself between items (see The run queue).
- **Reading changes nothing.** `lint`, `list`, `report`, `show`, `structured`, `judge status`/`export`/`preview`,
  `ui`, `grade --dry-run`, `run --dry-run`, `explore --report`/`--dry-run`/`--survey` and the time estimates open the
  database read-only. A dry run while a sync is due says so and shows the numbers as the database has them.

## The run queue

Every real run goes through the queue (`evalkit/runqueue.py`; the tables in SCHEMA.md "The queue and the GPU"). One
worker runs the items one at a time, each as `evalkit run -s SUITE -c CONFIG --keep-server --sync` (a study:
`evalkit explore STUDY`), with its output in `data/logs/queue-item-<id>.log`. Nobody needs to start or restart the
worker: it starts itself and stops when it is done (see below).

```bash
.venv/bin/evalkit queue add -s everything -c <config> [--reps N] [--notes ".."] [--front]   # starts the worker
.venv/bin/evalkit queue add -e <study>              # a study (explore/<study>.yaml)
.venv/bin/evalkit queue list                        # items, worker, who holds the GPU
.venv/bin/evalkit queue list --json                 # the same as one JSON object, for programs such as desk (reads only)
.venv/bin/evalkit queue pause ID | resume ID | cancel ID | retry ID | remove ID | move ID -1|+1
.venv/bin/evalkit queue regroup | clear             # same-server items together | finished items off the list
.venv/bin/evalkit queue hold                        # the running item stops at its next boundary; nothing new starts
.venv/bin/evalkit queue stop                        # hold, and pause the running item now
.venv/bin/evalkit queue release                     # end the hold
.venv/bin/evalkit queue start                       # start a worker when one is needed (after a reboot or a crash)
tail -f data/logs/queue-worker.log                  # what the worker does
```

- **The worker starts and stops itself.** Adding an item, resuming or retrying one and releasing the hold start a
  worker when none runs (`evalkit queue work`, a process of its own, output in `data/logs/queue-worker.log`). It
  stops when nothing is left to start: no item waits, or the queue is on hold, after stopping a model server it kept
  loaded. Between items it checks the checkout's code; when that changed (a merge), it runs itself again on the new
  code. Only after a reboot or a crash can work wait without a worker: `evalkit queue list` and the dashboard then
  say a worker is needed, and `evalkit queue start` (or the dashboard's Start worker) starts one.

- **Pause, resume, cancel.** Pausing a running item stops it with Ctrl-C (or, if that signal is lost, at its next
  answer): the run is marked interrupted, its server stops, and every answer made so far is kept. Resuming puts it back at its place, and its next run reuses those
  answers. Cancel stops it for good the same way.
- **Hold and stop.** `hold` lets the running item finish its current suite (a collection then waits before its next
  suite, a study before its next candidate) and goes back in line; `stop` also pauses the running item at once.
  `release` ends either.
- **One model load per group.** Items that need the same model server are kept next to each other, and the worker
  keeps a model server loaded from one item to the next when the next one uses the same server command and variables.
- **The GPU lease.** Whoever runs models holds the GPU lease: the queue's item, or an `evalkit run`, `evalkit
  explore` or `--survey` started by hand. A run by hand refuses while someone else holds it and names the holder; the
  worker waits while someone outside the queue holds it. A process that dies frees its lease at once, so a crashed
  run is shown as stalled (`fact_run.live` 0), never as running, and the next run can start. One that is stopped
  (SIGSTOP) or locked out of the database for a minute loses its lease to the next taker, and stops at its next
  answer or candidate as interrupted; resume continues it.
- **Killed outright.** An item whose process is killed (kill -9, the OOM killer) is interrupted, not failed: resume
  continues it from its answers. Its model server is stopped by the next run that takes the GPU, or by the worker
  when it has nothing to start.
- **Two workers.** A second `evalkit queue work` waits while the first one runs and there is work, and takes over
  when it stops; one whose process is gone frees its place at once.

## Site config

`site.toml` at the repo root holds this machine's values, each once: the default port and host of a server evalkit
starts itself (`[server]`), the llama-swap URL, the dashboard's port and the disks it shows, the `/sys/class/hwmon`
chip names for the temperatures, and the files with known model hashes (`~/llm/models*.txt`). `evalkit/site_config.py`
is the only module that reads it; a missing, unknown or mistyped key is an error, never a default. It is tracked in git
on purpose: a run records only the commit it ran at, so the machine values it used are in that commit, and a run made
with an edited `site.toml` is recorded as dirty.

- A root made for a test (`EVALKIT_ROOT`) uses its own `site.toml` if it has one, else the checkout's.
- `[server] host` and `default_port` say where a server listens. That is no part of a config version, so changing
  them leaves every answer current. A config can set its own `port`.
- `EVALKIT_LLAMA_SWAP` replaces the llama-swap URL (the tests point it at a dead port).
- The hardware is read in one place, `evalkit/hw.py`: `nvidia-smi`, `/proc/meminfo` and the hwmon sensors. Nothing else
  calls them.
- Where the repo and the code are comes from `evalkit/paths.py`: `EVALKIT_ROOT` for the data and repo files, else the
  checkout; the checkout is where the code runs from.

## The dashboard

```bash
.venv/bin/python dashboard/server.py --port 8002
```

It listens on 127.0.0.1 only; reach it from another device through an SSH tunnel. It opens the database read-only
and shows the views as they are: tabs Live, Runs, Leaderboards, Studies and Usage (the front end is ES modules under
`dashboard/static/`). Changes (adding, moving, pausing queue items, holding the queue) need the token in `data/dashboard-token` (mode
0600, made on first start; the server prints its path): paste it once into the page, and the browser keeps it. The
run preview shows what the database says is still to run as of the last sync, and says when a sync is due.

The server picks rows and shapes them; the rules are in `evalkit/views.py` and `evalkit/combined.py` (the combined
board: `/api/combined?suites=&configs=&view=&weight=&archived=`; without `suites` or `configs` it takes every graded
suite and the widest fair comparison). The Studies tab shows `explore.summary` of one study run (`/api/studies`,
`/api/study?run=N`), as `evalkit explore NAME --report` prints it. Whether a run is running is the GPU lease's to
say, not the server's: a run whose
row says running is shown running while the lease is held for it (`fact_run.live`, `study_run.live`) and stalled
otherwise (it crashed, or its lease has expired: a run killed outright shows stalled within a minute). `/api/queue`
also says who holds the GPU (`gpu`: what for, which queue item, run or study run, which process, since when). The Runs
tab has the two queue-wide actions, **Hold queue** (the running item stops at its next clean boundary and nothing new
starts; **Release hold** ends it) and **Stop now** (hold, and pause the running item now); they are `evalkit queue
hold | release | stop`. What the server still decides itself: which task of a running run is next, the order of the
leaderboard rows (by score) and VRAM in GiB. Why the rules live there: DESIGN.md.

## Adding a task

A task is one question, and each question exists once. Make a folder `tasks/<category>/<subject>/` with a
`task.yaml` (names: NAMING.md):

```yaml
id: math.coins_in_a_row      # <category>.<subject>, unique
title: ...
labels: [math, combinatorics] # the category plus topic words; never a suite name
difficulty: easy             # easy | medium | hard
answer_format: answer_line   # optional: ask for a final "ANSWER: ..." line (never write that line into the prompt)
prompt: ...                  # or prompt_file: prompt.md
expected: 42                 # what exact/numeric compare the answer with (a list: any of them); or
                             # expected_script: expected.py (prints it as JSON on its last line)
grader: {type: exact}        # exact | numeric | regex | contains | python_tests | check | judge | human | none, or a list
```

The answer key goes with the grader that reads it: `expected` (or `expected_script`) with `exact` and `numeric`,
which need it; `reference` with `judge`: prose the judge is shown beside the rubric ("A good answer explains ...",
optional). The other graders read neither, and `evalkit lint` rejects a key no grader of the task reads.

Then list its id under `tasks:` in every suite that should ask it (a suite that needs it with other settings lists
the same task; never copy it), run `evalkit lint` and `evalkit sync`. A new task version is made when what the
model receives, the answer key or any other file in the folder changes; old results stay attached to the old
version. How the prompt is written down (inline or in a file, the ANSWER line spelled out or asked for) and names,
labels and grader settings are not part of the version. Deleting the folder retires the task.

## Adding a model

Two parts: first explore how to run the model best on this machine, then benchmark that one setup. Finish part 1
before any suite runs: a later change to the setup makes a new config version, all earlier answers count as stale,
and the next run of their suites makes them again. The config's name is part of each version, so renaming the yaml
makes a new config that runs everything again, and the old name is retired with its answers. Deleting a config yaml
or a suite file retires it on the next `evalkit sync`: it cannot run again, and its answers keep counting as they
did; putting the file back brings it back.

### Part 1: explore

1. **Write the base config.** Add the model to `models.yaml`, with its real `context_max` and `modalities` (they decide
   which questions are n/a, see below), and write one `configs/<name>.yaml` per quant and engine (the
   format: `evalkit/configs.py`; an engine's own keys: its file in `evalkit/engines/`; names: NAMING.md). Use
   `engine: llama-server` (or `qengine` for a QEngine checkpoint, `strata` for a model prepared for Strata, below)
   where possible: a study cannot change the setup of an
   `external` or `command` config. For those, set the context (step 2) and go to part 2.
2. **Set the context window** (`settings.context`) as high as the model and the GPU allow, so it can run as many benchmark tasks
   as possible:
   - **Aim for 110,592 tokens or more.** Then every single-reply task gets its full reply budget. The largest is
     `long_context.contract_recall_harder`: a prompt of about 45k plus up to 64k of reply.
   - **65,536 is the minimum for all suites.** The hard-coding suites ask for replies of up to 64,000 tokens. At this
     size `contract_recall_harder` has only about 20k left for its reply.
   - **Find the model's own limit** in its `config.json` (`max_position_embeddings`), GGUF metadata
     (`context_length`) or code. Don't copy the context from another config. If the model was trained or fine-tuned on
     shorter text than that limit, say so in a comment; it is no reason to set a lower context.
   - **Stop before it costs speed.** The context cache uses VRAM, so check that no weights or experts move to system
     RAM (for Qwen4 IQ4_XS, 110,592 fits and 131,072 did not). The survey in step 3 shows this without loading the
     model. If even 65,536 does not fit, let the study try the vision projector on the CPU and a q8 KV cache.
   - **If it stays below 65,536**, write the reason and the suites it cannot run in a comment in the yaml (FLUNG:
     16,384, its training length).
3. **Write a planned study and look at its plan.** Read `explore/LEARNINGS.md` first, then make
   `explore/<model>-<quant>[-<question>].yaml` for the quant you want to tune, with one group per engine (a study
   covers one model variant: other quants are other studies, so you pick the size and its accuracy yourself):

   ```yaml
   description: "<model>: fastest way to run it here"
   groups:
     q8: {base: <config name>}
   consider: all      # every option that does not change the weights or shorten the context, or a list of names
   rounds: 2          # the most a candidate runs: racing stops most after one
   ```

   `evalkit explore <model> --survey` shows what fits on the GPU, the size of the context cache (KV), and which
   options are worth trying and why. It stops a kept server and runs llama-fit-params, so use it while the GPU is
   free. On QEngine and Strata it measures only the card, the RAM and the settings, since nothing estimates their
   memory before a start. Use it to settle the context: raise it while the plan still says "everything fits".
   - **Only the reference left in a group?** Then there is nothing to compare: leave that group out, and skip the
     study if no group is left.
   - **Model-specific options** that are not in the engine's `explore/options/<engine>.yaml` (another table file, a
     draft model) go in the study's `options:` block, or in the catalogue when other models can use them too.
   - **"earlier:" lines** under an option say what it did in earlier planned studies on this GPU and engine whose
     facts match (the model spills or not alike, sizes within a factor of two): the effect on this study's objective
     and the quality. They put the options that helped before first, and never leave one out: to drop an option,
     edit `consider:`. Studies on Strata and QEngine get none (nothing tells whether their model spills). The report
     shows them again beside what each option did in this run.
   - **"upstream:" lines** say what a release note, an issue or a discussion claims about the option, with whether
     the facts it was seen under hold here. They come from the catalogue (below) and change nothing in the plan.

   **Online priors.** To record what an upstream source says about an option, search for it yourself (or ask Claude
   to): name only public things in the query, the engine, the option and the model family, never this machine or
   this project. Read the source, and if it holds up, add it under the option in `explore/options/<engine>.yaml`:

   ```yaml
   kv_q8:
     ...
     prior:
       - source: https://github.com/ggml-org/llama.cpp/discussions/...
         date: 2026-11-02            # the source's date
         claim: "+12% decode with q8_0 KV when the model spills"
         hardware: "RTX 4090 24 GB"  # optional
         version: b6500              # optional: the engine version
         when: spill_mib > 0         # optional: the facts the claim depends on, as in an option's `when`
         confidence: low             # low, medium or high
   ```

   `evalkit lint` checks the entry. Correct or remove it by editing the file; git keeps the history. A study's
   `options:` block cannot add one.
4. **Run it and read the report.** `evalkit queue add -e <model>`, later
   `evalkit explore <model> --report`. Each server start takes about 4 minutes. The report gives a pick per group: the
   fastest, or within 3% the one holding the least RAM (with `ignore_ram`, the one changing the fewest options). Each candidate's quality is `same`, `holds`, `differs` or
   `not measured`, with the numbers behind it (below). Only `same` and `holds` can be picked or combined (so can a
   `not measured` one whose options only move data). `differs` and `not measured` need a quality suite before they
   can be chosen. A `pending` one has not been scored yet: scoring comes after the last stage.
5. **Write the pick into the base config**, with a `preferred: "<why, and the evidence>"` note: by hand, or with
   `--adopt` (below). Don't make a config per candidate: results stay in the `explore_*` tables. Add what the study
   taught to `explore/LEARNINGS.md`.

How studies work: DESIGN.md, "Exploration studies".

#### Quality, the winner and comparing engines

Every engine's candidates are checked on a fixed text (`explore/text/<version>/`): each setup reads the same tokens
and gives the probability of the real next token at each position. The score is the mean of -log p, lower is better;
only the difference between two setups on the same tokens means anything. A candidate is judged against its group's
reference on that difference and its margin. On llama.cpp a KL near zero (`kl_max`) settles a candidate without a
score. A candidate that changes the KV type, the context or the position setup also runs the 64k recall task
(`long-context-recall-64k`) as pass or fail: a score on ordinary text does not see that damage. The score finds
serious loss, not small differences between close setups. Why: DESIGN.md, "Exploration studies".

Keys a study may add (all optional; `evalkit lint` and `--dry-run` check them):

```yaml
objective: {decode: 1.0, prefill: {16384: 0.5}}   # what "fastest" means: weights of the speeds
objective: {turn: agent}                           # or: seconds per agent turn (below)
anchor: llamacpp                                   # a group to compare every group's pick with
min_context: 110592                                # a base config with less context is an error
ram_budget_gib: 40                                 # a candidate holding more RAM cannot be the pick
ignore_ram: true                                   # RAM held counts in neither the race nor the pick
groups:
  strata:
    base: <config name>
    axes: {kv: {fp8: {settings: {kv: fp8}}, q4: {settings: {kv: q4}}}}   # axes of this group only
probe: {score_text: v1, score_positions: 2256, loss_max: 0.05}
```

- `objective`: the pick is the candidate with the best weighted geometric mean of its speeds against the
  reference's. `decode` weighs the decode speed, `prefill` maps depths (each one of `probe.depths`) to weights.
  Without it the pick is the fastest decode, as before. Within 3% the one holding the least RAM still wins; the
  score never breaks a tie. Depths deeper than every depth the objective reads (all of them without `prefill`)
  decide nothing: in a study that races, the reference measures them in every round and a candidate only in its
  rounds after the first, which is the pick's second round. The report notes it under the table, where the other
  candidates show `-` in those columns.
- `objective: {turn: agent}`: the pick is the setup with the shortest agent turn instead: the new input of a turn at
  the speed of prompt processing on a cached prefix, plus its output at the decode speed at that depth, against the
  reference's. `agent` takes the turn mix (new input and output tokens per turn) from the agent tasks' answers in
  the database; `{turn: {new_tokens: 1100, out_tokens: 2200}}` names a mix of the study's own. The run prints the
  mix and keeps it when resumed; `--new` starts a run with today's. A turn study runs one more probe, `turn`: a code
  prefix of about `probe.turn.depth` tokens (default 32768) is read once, then sent again with `new_tokens` (2048)
  of new code, and the answer runs up to `out_tokens` (512). It comes right after `first`, so a loser is cut before
  the decode probes. The base config's context must hold it. `turn` goes without `decode` and `prefill`, and old
  studies keep the weighted objective.
- `ignore_ram: true`: only speed and quality count. In the race a candidate stops only when another is clearly
  faster, or as a duplicate on speed alone; a loser stops within its round, right after the probes the objective
  reads (its reason starts with "cut after"); within 3% the pick is the candidate changing the fewest options from the
  reference, so a config changes only for a clear speed gain, whatever RAM it costs. Stage 2 combines only options
  that made the setup faster. Rounds after the first run only where they can change a decision, judged by how much
  the engine's speeds moved between rounds in earlier studies on this GPU; the pick always runs them, and so does
  the reference while another candidate of its group is left.
  The run prints per group which way it runs them ("rounds after the first") and, per round, who runs again and who
  needs no more rounds. An engine with too little history runs every round. Without it RAM counts as above (a shared
  machine).
- `min_context` and `ram_budget_gib` (planned studies, and grid studies too): a candidate with less context or more
  RAM cannot be the pick. A group whose base config has less context than `min_context` is an error in `--dry-run`.
- `axes` inside a group: options for that group's engine only, merged with the study's `axes` (a group's axis name
  must not be one of the study's). An axis that `reference` does not name is at its first level.
- `anchor`: after each engine is tuned, each group's pick is compared with the anchor group's by score, speed and RAM:
  the engines of one variant (`explore/qwen4-35b-a3b-iq4xs-engines.yaml`). The report says when the weight files
  differ (a Strata pack against a GGUF). The anchor's and each pick's scores are reused, so this adds speed rounds only.
- `probe.score_text` is the text's version (a directory under `explore/text/`), `probe.score_positions` caps the
  positions scored, spread over the text's parts (default: all the engine reads: llama.cpp 2,256, Strata and QEngine
  10,077), and `probe.loss_max`
  (default 0.05) is the largest loss that may remain unruled out: a candidate `holds` when its difference plus margin
  is within it. Changing the text makes a new version, and scores of the old one do not count.

`--new` starts a new run, and scores again: scores from before it do not count, also when the run is resumed. Without
it, a setup with a stored score on this text, from any earlier study, is not scored again.

`evalkit explore <study> --adopt <group> [--run N] [--write]` prints the config change for the group's pick, as the
lines of `configs/<base>.yaml` that change, with its evidence (the numbers above), and says first that writing it
makes a new config version, so the config's earlier answers go out of date. The change is the whole difference
between the base config and the setup the pick ran, the group's own `change` included. It changes nothing when the
pick is the reference or the config already is the pick's setup, and refuses a pick whose quality is not trusted, or
whose setup, rebuilt from today's configs, is no longer the one the run measured (run the study again). `--write`
applies it, keeping the file's comments; it refuses a run that is not done, a file that is untracked or has
uncommitted changes, and a change the file's text can't take (then it says what to change by hand). A config's
`preferred:` note, if it has one, is replaced by the new evidence. Then commit the config and `evalkit sync`; full
suites for it are queued separately.

`evalkit explore <study> --quality` still measures only next-token distributions (llama.cpp, KL): it gives runs from
before the check their KL, and measures the reference twice for the noise floor. It makes no score.

### A new build of the engine

A config's version includes its engine's build, so a new llama.cpp makes new versions and every answer of those
configs would run again. `evalkit sync` and `run --dry-run` say when only the build changed. To keep the answers,
show that the new build gives the same predictions:

1. Build it in a checkout of its own, named after its tag (leave the serving one, and keep the old build as long as
   any config or answer needs it: it is the reference).
2. Write a study with one group per distinct server setup (configs that differ only in sampling or request extras
   share one) and an axis with both builds, the old one as the reference:
   ```yaml
   groups: {prelude: {base: prelude-9b-sft-v0.2-q8-think}}
   axes: {build: {old: null, new: {build: ~/src/llama-b13465/build/bin/llama-server}}}
   reference: {build: old}
   rounds: 2
   race: false        # racing would drop the new build after round 1 as a duplicate
   ```
   Queue it (`evalkit queue add -e <study>`).
3. `evalkit builds accept <study> --dry-run` shows per group whether the new build counts as the same: KL at most
   0.003 and the same top token at 99% of the positions, two rounds, nothing else changed, clean checkouts. Then
   without `--dry-run`. It starts no server. `evalkit builds list` shows what was accepted.
4. Point the configs' `build:` at the new checkout and `evalkit sync`: the accepted ones keep their versions.

Speed is recorded, not judged; a leaderboard row whose answers come from two builds is tagged. The probe reads ~290
tokens of plain text, so it does not see images, long contexts or the drafter (the accept output shows how many
greedy answers stayed the same, which do use the drafter). Why it works this way: DESIGN.md, "Configs".

### A model on Strata

Strata (github.com/Niko1221/Strata) keeps a MoE model's experts in RAM with a cache of them in VRAM. evalkit runs it
from a source checkout at a release tag, `~/src/Strata` (v0.2.34 here), never through Strata's own setup or updater.
The engine's geometry is fixed when it is built, so there is one build per model shape, and a config's `build:` names
that engine program. Its keys are in `evalkit/engines/strata.py`; the configs `qwen4-35b-a3b-iq4xs-strata` and
`qwen3.8-flash-next-gsq-rco-q2-strata` are examples.

A GGUF is not a file Strata starts from: its own tools make a pack from it once, on the CPU and the disk (Qwen4
about 30 s, a 20 GB trunk and a 0.8 GB pack). evalkit builds no packs: the step is Strata's and changes with its
versions. As it was run here, from the checkout, with `P=.venv/bin/python` and `M=~/models/strata`:

```sh
# the engines, one per model shape
cmake -S engine -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DSTRATA_ENABLE_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=86
cmake --build build --target strata                       # Flash-Next
cmake -S engine -B build-q4lite -G Ninja -DCMAKE_BUILD_TYPE=Release -DSTRATA_ENABLE_CUDA=ON -DSTRATA_NATIVE_EXPERTS=ON \
      -DSTRATA_BUILD_TESTS=OFF -DSTRATA_GEOMETRY=q4_lite -DCMAKE_CUDA_ARCHITECTURES=86
cmake --build build-q4lite --target strata                # Qwen4
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -r terminal/requirements.txt
# Qwen4 UD-IQ4_XS (the same two steps for UD-Q4_K_XL)
$P terminal/tools/qwen4_split_gguf.py --gguf ~/models/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf --out $M/qwen4-35b-a3b-ud-iq4xs/trunk40.gguf
$P terminal/tools/iq_pack.py --gguf $M/qwen4-35b-a3b-ud-iq4xs/trunk40.gguf --out $M/qwen4-35b-a3b-ud-iq4xs/pack --compat-bf16
# the Qwen4 MTP drafter (shared by every Qwen4 quant)
$P terminal/tools/mtp_fetch.py fetch --family qwen4-35b-a3b --out $M/mtp-bf16-qwen4      # then: verify
$P terminal/tools/mtp_pack.py --src $M/mtp-bf16-qwen4 --experts q8_0 --out $M/mtp-bf16-qwen4/mtp-q8_0.gguf
$P terminal/tools/mtp_rt.py --gguf $M/mtp-bf16-qwen4/mtp-q8_0.gguf --out $M/qwen4-35b-a3b-mtp-rt
cp terminal/data/draft_vocab.bin $M/qwen4-35b-a3b-mtp-rt/       # setup's default subset (cjk)
# Flash-Next GSQ-RCO Q2_0
$P terminal/tools/iq_pack.py --gguf ~/models/Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf --out $M/qwen3.8-flash-next-gsq-rco-q2/pack
# the Flash-Next MTP drafter (its experts packed q2_0, Strata setup's choice for this model)
STRATA_MTP_MAX_MIN=0 $P terminal/tools/mtp_fetch.py fetch --family qwen3.8-flash-next --out $M/mtp-bf16-flash-next   # 5.21 GB
$P terminal/tools/mtp_pack.py --src $M/mtp-bf16-flash-next --experts q2_0 --out $M/mtp-bf16-flash-next/mtp-q2_0.gguf
$P terminal/tools/mtp_rt.py --gguf $M/mtp-bf16-flash-next/mtp-q2_0.gguf --out $M/qwen3.8-flash-next-mtp-rt
cp terminal/data/draft_vocab.bin $M/qwen3.8-flash-next-mtp-rt/
```

Then the config names each file the engine reads (`model.file` the pack, `native`, `dense`, `ple`, `profile`, and
`drafter` the `mtp_rt.py` folder), and evalkit hashes each one, every file of a folder. The draft vocabulary is a file
in the drafter folder, so choosing another one (`en` saves about 110 MiB of VRAM) is another config version.
`settings.drafter` is always stated: `mtp` with the drafter folder, or `lookup` without one, because a Qwen4 pack
drafts from the text it has seen even without a drafter.

evalkit writes Strata's run config (JSON) itself, beside the server's log in `data/logs/server-<config>-<time>/`, with
the engine's own log (`engine.log`). Read `engine.log` when a start fails: the server's log only
says that the engine ended. A run config of your own is never read.

### Part 2: benchmark

1. Run `evalkit lint`, then `evalkit run -s everything -c <name> --dry-run` (text-only models: `everything-text`).
2. Queue it: `evalkit queue add -s everything -c <name>`. Check the first answers in
   `data/logs/queue-item-<id>.log`, then VRAM with `nvidia-smi`.
3. Grade the answers that wait for a judge (`evalkit judge status`).

## Yaml files and `evalkit lint`

Every task, suite, config and study file has a schema in `evalkit/specs.py`, written from what the code reads.
`evalkit lint` checks all of them, plus the option catalogues `explore/options/<engine>.yaml`, and lists every
problem at once:

- **Unknown keys are errors**, with a "did you mean" when it looks like a typo (`rouns`, `feild`). A new key goes
  into its schema in the same change that starts reading it.
- **Types are checked.** yaml reads `off`, `on`, `yes`, `no` as true/false and `4g` next to `4` as text next to a
  number: a flag value must be quoted (`--lazy-mode: "off"`) and an axis level named `on` too.
- **Grader options** are checked per grader type: `contains` needs one non-empty `all` or `any` list, `regex` one
  valid `pattern` or `patterns`, and so on.
- **A study** lists `axes` (a grid) or `consider` (planned), never both. Its `reference`, `exclude` and groups must
  name axes, levels, groups and base configs that exist (a base config's engine must be one studies can change:
  `llama-server`), and every change must give a config its engine accepts. A planned
  study may only `consider` options that are in the catalogue or in its own `options:`.
- **An option's `when` and `sizes`** are small expressions over the facts the survey measures (listed in the
  catalogue's header) and the study's `min_context` and `ram_budget_gib`: arithmetic, comparisons, `and`/`or`/`not`,
  `ceil`, `floor`, `min`, `max`. A name that is not a fact is an error in lint and when the plan is made; the option
  is never silently skipped as "its condition does not hold". When a fact is not known for a setup (no `-c` in the
  base config, so no `context`), the plan says so for that option.
- **An option's `prior:` entries** need `source` (a URL), `date` (not after today), `claim` and `confidence` (`low`,
  `medium` or `high`); their `when` is checked as an option's is.

`evalkit sync` loads every file through the same check, so a broken file stops it with its problems listed (a run
that is due a sync refuses to start, so it cannot run on a broken file either).

## Rules

- Keep generation `params` identical across a suite family (pipeline-check < quality-easy < quality-all) so larger suites reuse samples.
- Never edit results by hand. A grader fix = new grader version = `evalkit grade` adds new grade rows; a wrong grade
  is corrected with `evalkit override` (see Grading).
- One GPU job at a time: check `tmux ls` / `nvidia-smi` before a run.
- LLM judging goes through a Claude Code session (judge export/import), not an API key. The grader writes one
  JSON line per item to `grades.jsonl` and never opens `key.json` (it maps items to models).
  The API judge (`evalkit grade --judge`) still exists but is not used.
- Grades are append-only. A correction is a row in `grade_override` with its reason (see Grading).

## Grading

- **Versions.** Every grade records its grader's version, `<grader>@<hash8>` (NAMING.md). The hash covers the
  grader's own code (its function and the helpers and constants it uses) and its spec in task.yaml, so a fix to one
  grader re-versions only that grader. `evalkit grade` adds a grade for every valid answer that has none at the
  current version (`-s`, `-c` narrow it); the runner does the same for the automatic graders after each run. Until
  then the newest older grade counts.
- **Judges.** A task's `type: judge` is graded by a Claude Code session (`evalkit judge export`/`import`, grader
  `judge_cc`) or by the API (`evalkit grade --judge`, grader `judge_api`). Each judge's version covers only its own
  prompt and settings: for `judge_cc` the rules in `judging/RULES.md`, the item format, the score formula, the
  rubric and the judge model. Grades from before the two names, stored as `judge`, still count until the answer is
  judged again; `evalkit judge status` lists those answers as judged only by an older version, and
  `evalkit judge export --regrade` puts them in a batch. What waits for the judge (never judged, or judged only by an
  older version) has one rule, `graders.judge_waiting`; in the views, `grading = 'awaiting_judge'` is only its first
  half (no judgement at all), because the current version is a hash of code and of `judging/RULES.md`.
- **Corrections.** A grade is never edited and never re-versioned by hand. `evalkit override <answer> --score S
  [--passed yes|no] --reason "..."` records a correction of the grade the answer is scored by (`--grader` for another
  of its graders; `--passed` is needed for a judge or an imported grade, which pass by their verdict). The views
  read the latest correction instead of the grade, and `evalkit show` lists both. A judgement found wrong after
  import: correct its line in `grades.jsonl` and run `evalkit judge import <batch> --fix --reason "..."`.
  `evalkit regrade --grader G --reason "..."` runs an automatic grader (or `judge_api`) again at its current version
  and records a result that differs as a correction; it never writes over a grade that already has a correction (it
  reports those as conflicts). Grades corrected the old way, with a `+fix…` or `+r…` version suffix, stay as they
  are.
- **When a grader re-versions,** a correction moves to the new grade only when the new grade gives the same result as
  the one it corrected. Otherwise it stops counting: `evalkit corrections --stranded` lists those (and
  `evalkit judge status` counts them), for you to carry forward with `evalkit override` if it still holds.
  `evalkit corrections` lists every correction.
- **Not remade:** `human` grades and the `original_grade` an imported answer came with keep their versions; nothing
  can grade them again from the stored answer.

## Suites, blocks and collections

A suite lists the tasks it runs and how it runs them. Keep suites small: a block is one coherent set of tasks with
fixed reps and params (`core-math`, `core-honesty`, `hard-coding-64k`):

```yaml
# suites/core-math.yaml
description: "core-skills block: 7 exact-answer math and counting problems"
tasks:                 # task ids; an unknown id is an error
- math.banana_no_adjacent_a
- math.chinese_remainder
reps: 2
params: {max_tokens: 32768, seed: 1000}
```

`grade: false` makes a suite that only measures (speed-memory): its answers get no grades and wait for no judge,
and they are kept apart from graded answers to the same questions. Studies ask speed-memory's questions as their
decode probes, so changing its list starts a new run of a study that was not finished. A collection combines suites without changing
them:

```yaml
# suites/everything-text.yaml
description: Every graded suite a text-only model can run
collection: [core-skills-text, quality-all, hard-coding]   # suites or other collections
```

`evalkit run -s <collection> -c <config>` runs each member with its own settings (one run row per member, tagged
with the collection) and reports them pooled; `evalkit report -s <collection> --by suite` shows each member.
Because members keep their params, every answer is shared by all suites and collections that contain it, so a new
collection costs nothing to report on and only runs what is missing. `evalkit list suites` shows both kinds.

## Questions a model cannot take (n/a)

Some setups have no vision or too little context. Those questions are **n/a** for them: left out of their score,
pass rate and answer count in the dashboard and `evalkit report`, and still counted for every model that can take them
(`evalkit/support.py`). `evalkit run` does not ask them: it lists them in its log as "not asked" and keeps them in the
run's `suite_spec.skipped`. Worked out from the repo, nothing to set per task:

- vision: the task has an `image:`; the model needs `modalities: [text, image]` in `models.yaml`, and a `llama-server`
  config `model.vision` (and not `settings: {vision: off}`). For an `external` server without a projector while the
  model has vision, set `info: {vision: false}`.
- long context: the prompt alone must fit the config's context (`settings.context`, else `info.context`, at most the model's
  `context_max`).
  Running out of context while answering is a real result and stays scored.

`evalkit report`, the time estimates and the dashboard read this from the config yamls as they are now, without a
sync.

The combined leaderboard's **Compare** menu picks the questions and models: everything each model supports (default),
only questions every model supports, only models that support everything, vision, or long context.

## Structured output (enforced answer lines)

Tasks whose prompt ends with `ANSWER: <value>` lines (math, reasoning, vision, the two contract-recall tasks) have that
format enforced at decoding time **by default**, on every config whose engine can do it (`llama-server`, and
`external`, which here is llama.cpp behind llama-swap). evalkit sends a llama.cpp grammar: free text first, then exactly the requested
answer lines, then the end of the reply. A value must be a plain integer when the expected answer is one (so
`617 units` or `4,001` cannot happen); otherwise it is any single line. Thinking is not constrained: llama.cpp applies
the grammar after the reasoning block. Format tasks (`instructions.*`) and coding tasks are never constrained, because
their format is part of what they measure. `qengine`, `strata` and `command` configs (FLUNG) and imported answers are not enforced; a config
can opt out with `structured_output: false`.

Every answer on such a task has a state in `sample.structured`: `enforced`, `conforms` (made before enforcement but
already in the right format, so the grammar would not have changed it), `capped` (cut off by the token limit, which
the grammar would not have changed either), `unenforced` (config cannot enforce) or **`stale`** (made before
enforcement and breaks the format). Stale answers still count until replaced, and `evalkit report` shows how many are
in each row (out of date). Any run of a suite that contains a stale answer reruns it with the grammar; the old answer
stays in the database, pointing at the answer that replaced it (`sample.superseded_by`). A run stores each new
answer's state; `evalkit sync` marks the rest. `evalkit structured` reports the states, the stale answers and the
rerun time, and changes nothing (it says when a sync is due, since the states may then be behind); the collection
`exact-answers` holds every constrained task, so `evalkit run -s exact-answers -c <config>` reruns exactly a config's
stale answers. Details: `evalkit/structured.py`.

## The November head-to-head in evalkit

- `core-skills` (was round 1): 34 tasks generated from `~/bench/llm-eval/h2h.py` by `tools/history/h2h_round1.py`.
  `tests/test_core_skills_graders.py` checks the graders; `tools/agreement.py` compares evalkit's grades with the
  original ones. Text-only models run `core-skills-text`.
- `hard-coding-32k`, `hard-coding-oneshot-64k`, `hard-coding-64k` (were rounds 2 and 3): harness tasks that run the
  original scripts in `harnesses/h2h/` (patches in `PATCHES.md`), ported by `tools/history/port_hard_coding.py`.
- The original answers live under the archived llama-swap configs that reproduce their setup (`gemma-4-26b-a4b-q4km-mtp-llamaswap`,
  `qwen3.8-27b-q4km-mtp-llamaswap`, `nemotron-3.5-bolt-74b-a9b-24gb-dflash-llamaswap`,
  `qwen3.8-flash-next-gsq-rco-q2-llamaswap`) as separate versions with provenance `imported:h2h-round-1` or
  `imported:h2h-rounds-2-3` (`imported = 1` in the views) and their own llama.cpp build
  (v0.9.0; the `imported:` block of each config yaml), with their grades as grader `original_grade`. Until
  2026-12-14 they were configs `<model>-imported-2026-11` (`tools/history/merge_imported_2026_12.py`). New runs never reuse
  them; where both exist, reports and the dashboard count the newest answer (`fact_answer.is_newest`).
