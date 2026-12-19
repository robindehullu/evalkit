# evalkit design

A small benchmark framework for local LLMs (and anything with an OpenAI-compatible endpoint). Everything lands in
one SQLite database, so results can be queried, compared and regraded, and the dashboard shows them. This file says
why evalkit works the way it does; README.md says how to use it, SCHEMA.md has the tables and views, NAMING.md the
names.

## Goals

1. Tests are easy to add and edit: one folder per task, plain YAML plus optional files.
2. Each task's answer key (`expected` or `reference`) and every answer are stored: raw request, raw response,
   timings, memory.
3. Grading is separate from generation and can be recomputed at any time (bug in a grader -> `regrade`).
4. A task is one question and exists once; suites list the tasks they run, each with its own reps and params, and
   collections combine suites. Work is never repeated: an answer is keyed by task version + config version +
   generation params + repetition, not by suite.
5. Every variable that could change a result is captured: model file hashes, server build, full command line,
   sampling, hardware/driver state.
6. Graders: deterministic (exact, numeric, regex, code tests), LLM judge (Claude), and human.
7. Anything that reads SQLite can read the results: the dashboard reads them through evalkit's views, and
   `evalkit ui` opens the database in Datasette.

## Concepts

| Concept | Where | Identity |
|---|---|---|
| Task | `tasks/<category>/<subject>/task.yaml` (+ files) | `id` in the YAML; **version = sha256 of the prompt as the model receives it and every other file in the folder** |
| Suite | `suites/<name>.yaml` | name; a version is each exact set of task versions + reps + generation params it has had (`grade: false` for speed) |
| Collection | `suites/<name>.yaml` that lists suites | name; it has no version of its own, only its member suites |
| Config | `configs/<name>.yaml` | name |
| Config version | one exact resolved setup of a config | **hash of the name + the resolved spec** (incl. file hashes and engine build: `db.config_hash`) |
| Model variant | a config's `label` (`configs.display_name`) | model, quant and mode; what the leaderboards show |
| Environment | captured at run time | hash of the hardware/software snapshot |
| Run | one suite on one config (`evalkit run`) | id |
| Queue item | an entry in the queue: a suite or collection on a config, or a study | id |
| Study | `explore/<name>.yaml`; one run of it is an `explore_run` | name; a run by its probe settings and group bases |
| Answer | one model reply (table `sample`) | `(task_version, config version, params_hash, rep)` - unique among valid answers |
| Grade | one score for one answer by one grader | `(answer, grader, grader_version)`; a new grader version adds rows, a correction adds a `grade_override` row |

### Task versions
Changing what the model receives, the answer key or any other file in a task folder creates a new version on the
next `evalkit sync`; names, labels, grader settings and how the prompt is written down do not. Old answers stay
linked to the version they actually ran. Reports use the current version by default (`--all-versions` to include
old ones). Deleting a task folder retires the task: none of its versions is current, and its answers stay as history.

### Suites that reuse answers
A suite has a list of tasks and generation params (`max_tokens`, `reasoning_effort`, sampling overrides).
`reps` is NOT part of an answer's key: rep 1 and 2 from a 2-rep suite are reused by a 3-rep suite.
Rule of thumb: keep generation params identical across suites that grow from one another (pipeline-check,
quality-easy, quality-all) and vary only the tasks and reps; then every larger suite reuses everything the smaller
one already ran.

### Configs
A config describes how answers are produced:
- `engine: llama-server`: evalkit starts llama.cpp's server on its own port.
- `engine: qengine`: evalkit starts QEngine's server (`server/app.py` of a built checkout) on its own port. What the
  engine would otherwise decide for itself is fixed or must be stated: one card, one conversation at a time, no
  downloads, the drafter named, and the loop guards, empty-reply retries and the presence penalty of requests that
  send none (they change answers; QEngine's own default penalty is the model card's, 1.5 without thinking) in `args`.
  It reads no llama.cpp `grammar` field and gives no next-token distributions.
- `engine: strata`: evalkit starts Strata's server (`terminal/serve/server.py` of a checkout), which starts the C++
  engine as a child. As for QEngine, what it would decide by itself is fixed or must be stated: no downloads or
  update check, no conversation cache sized from the free RAM at start, no draft-cost table learned on this machine,
  one conversation at a time, and how it drafts (a pack drafts by lookup even without a drafter file). It has no
  answer grammar and gives no next-token distributions.
- `engine: command`: evalkit starts any other OpenAI-compatible server from a command line.
- `engine: external`: a server that already runs (llama-swap, vLLM, remote API). `service: <unit>` names the systemd
  user service behind it (`llama-swap.service`): evalkit starts it when the server does not answer and leaves it
  running. It is not part of the config's identity. evalkit cannot see the flags, files and build behind a URL, so a
  change there goes unnoticed: prefer an engine evalkit starts.

evalkit stops a server it started when the run ends, unless the queue keeps it loaded for its next item, which uses
the same server command and variables (a kept server: the queue's items run with `--keep-server`). Loading a model
takes minutes, and the next item would load the same one.

What differs between engines is in one adapter each (`evalkit/engines/`; `base.py` lists what evalkit asks): the keys
it takes, its command line, its files and build, when its server is ready, and what it can do (answer grammars,
next-token distributions, studies). The runner, the queue, the sync and the planner ask the adapter and never the
engine's name, so a new engine is one adapter file, a full config of it in `setups` of `tests/test_engines.py`
(whose checks every engine passes), and, for studies, an options catalogue. `settings` (context, vision, drafter,
kv) mean the same for every engine; `args` and `env` hold what only that engine knows. An argument that repeats a
setting is an error in lint: one fact, one place. A harness that needs something an engine lacks gets it from the
adapter in `evalkit/harness.py`, never by editing the harness (which would make new task versions): the 64k harness
counts tokens with llama.cpp's `/apply-template` and `/tokenize`, and on QEngine and Strata those two calls are
answered through their `/v1/messages/count_tokens`.

Some engines take their settings as a file rather than a command line (Strata's run config, JSON). The adapter
derives that file from the yaml (`Engine.launch_files`), as it derives argv, so it is no part of the identity, and
the file can carry what only this machine needs (how long the engine may load). `runner.Server` writes the files
into a directory of their own beside the server's log and starts the server in it, so the command line names them
by their bare name and anything the server writes by a relative path (Strata's engine log) lands there too. The
name carries the start of the content's hash: a kept server is taken over only when argv and the variables are the
same, so a run config that changed gives another argv. Why not a file in the repo or under `~/.config`: it would be
a second place for the same facts, and an old copy could start a server the config no longer describes.

A server evalkit starts gets a session of its own (`start_new_session`), whose id is the server's pid and its
process group. A process belongs to a model server when its group or its session is one evalkit started (table
`model_server`): Strata's server puts its engine (`strata-host`, the process that holds the VRAM) in a group of its
own but leaves it in the session, so matching the group alone would count the engine as foreign VRAM. Stopping a
server stops its group and then what is left of its session, so such a child cannot outlive it either (Strata's
engine also ends with its server by itself, through PDEATHSIG). A study's RAM figures (RSS) are summed over the
session's processes too (`runner.server_processes`): Strata's engine, not its server, holds the model.

The identity is the engine, its build, the sha256 of every file by role (cached; known hashes are read from the hash
lists `site.toml` names), settings, arguments, variables, sampling and request extras. Changing any of these makes a
new config version. Where a server listens, where its files are and the order and spelling of its arguments change
no answer, so they are left out; the version keeps them under `launch`, as they were when it was first stored. A
server evalkit starts does not inherit variables its engine reads as settings (`LLAMA_ARG_*`, QEngine's `QE_*` and
`FLASH_*`, Strata's `STRATA_*`): one left in a shell would change the setup without a trace.

A new build of an engine is a new version of every config that names it, though most commits of llama.cpp change
nothing we run. So another build can count as a config version's setup, when there is evidence
(`evalkit/builds.py`): a study runs the old and the new build side by side (`build` in a change), and `evalkit builds
accept` stores, for every config version whose server setup a group shows to give the same predictions, the hash the
same setup has on the new build (table `accepted_build`). `db.version_for` gives that version for the new build's
hash, so it stays current and its answers count as before. The same predictions means KL within the studies'
`kl_max` and also the same most likely token at 99% of the positions: stricter than a study's verdict, because there
a candidate becomes a version of its own and here two builds' answers share one. Speed is recorded with the
acceptance and not judged: a faster build is still the same answers, and a leaderboard row whose answers come from
two builds says so. The reference has to be the build the version was stored with, so small differences cannot add
up over several upgrades. Resolving a config stays exact (a study comparing the two must see two builds), and every
run records the build it used (`run.engine_build`). Why a table and not a tracked file: the evidence is rows of the
database (the study's measurements), and an acceptance is a correction recorded by an evalkit command, like
`grade_override`.

The config's name is part of each version's identity (one rule for everything that affects a result: identity =
name + hash of the inputs). Without it, two yamls that resolve to the same setup would share one version, and every
run would move it to the config that ran last. So a renamed yaml is a new config: the old name is retired with its
answers, and the new one runs them again.

Deleting a config yaml or a suite file retires it: `evalkit sync` marks it `retired`. Retired means it cannot run
again, not that its results are wrong, so nothing else changes: a retired config keeps its last current version
(its answers keep their state and stay on the leaderboards, marked retired) and what it could take (n/a, coverage);
a retired suite keeps its current version but is no longer a scope or run, and a retired collection loses its
members. Unlike a deleted task folder, whose question may have changed, nothing about the answers is in doubt.
Restoring the file brings it back as it was.

Answers imported from elsewhere carry one label, their config version's `provenance` (`imported:<source>`). It is
not part of the identity, and imported versions are never out of date: they cannot be rerun.

Config roles. Each model variant (model + quant, from `info`; the engine is a setup, not a variant) has one
preferred config: the setup to use, marked `preferred: "<why, and the evidence>"` in its yaml (usually the pick of
an exploration study). Setups it beat move to `configs/archive/` with an `archived: "<why, what replaced it>"` note:
they keep their name, versions and answers and still link to their model, for reference and traceability, but the
queue refuses them and the dashboard hides them unless asked. Configs that are neither are `active` (a model with
one setup, or not compared yet). `config.status` / `status_note` mirror this. Leaderboards show a config as its model
variant (`configs.display_name`: model, quant and `info.mode` for real variations such as thinking on/off, e.g.
"Qwen4-35B-A3B IQ4_XS"), never by its setup details; `evalkit lint` checks that each variant has one config that is
not archived (the config that heads the variant) and a note on every archived one. Configs with a `test:` note (the
stub server) run but never show.

### Graders
Graders are registered Python functions (`graders.REGISTRY`). A grade's version is `<grader>@<hash8>`, the hash of
exactly what decides the grade, so that editing one grader leaves the others' grades current:
- **an automatic grader**: its spec, and its own code as `graders/version.py` finds it: the grader function, then
  every function and module-level constant of evalkit it uses by name, followed recursively. A comment, a docstring
  or another grader elsewhere in the same module is not part of it. Following names, rather than a list written
  next to each grader, cannot forget a helper; a grader that reached a helper through a module
  (`deterministic.answer_of`) could not be followed, so `version.code` refuses it.
- **`judge_api`**: the prompt it builds (`SYSTEM`, `TEMPLATE`), its request (with the output `SCHEMA`), how it reads
  the reply, the rubric spec, and the judge model and effort.
- **`judge_cc`**: the rules (`judging/RULES.md`), how a batch shows each answer (`cc_judge.HEADER`, `GROUP`, `HEAD`,
  `ITEM`), the score formula (`score_of`), the rubric spec and the judge model. `judging/SKILL.md`, the skill that
  runs a batch, only points to the rules, so editing how a batch is run re-versions nothing. The two judges share
  only the function that gathers the task, reference and answer (`judge.inputs`), so editing the API's prompt leaves
  Claude Code judgements current and the other way round.
- **`human`** and **`original_grade`**: a person's or an import's grade cannot be made again from the stored answer;
  they keep the version they were given.

A task's `type: judge` is graded under two names, `judge_api` and `judge_cc`, so the two judges' grades and versions
never mix (`graders.GRADES_AS`; the views read it). Grades stored under the old single name `judge` were not
converted: their versions hashed the API prompt too, so they are out of date, and the answers wait to be judged
again.

A grade is never changed. A correction is a row in `grade_override` with the corrected score and verdict, a reason,
who made it and when; the views read a grade's latest correction instead of the grade. A correction stored as a
second grade with a suffix on its version would make the version say two things at once (what graded and that
someone changed it) and would leave the reason unrecorded. A correction belongs to one grade: when a grader
re-versions, it moves to the new grade only if that grade gives the same result (`carried_from`), since a different
result may already fix what the correction fixed; otherwise `evalkit corrections --stranded` lists it for a person.
`evalkit regrade` never writes over a correction. A grade row stores score (0..1), passed (bool), details (JSON),
and for judges the raw judge response, token usage and cost. Each grader has a kind and a pass rule
(`graders.KIND`, `graders.PASS_RULE`): automatic graders pass at a full score, a human grade at half, a judge or an
imported grade by its own verdict. The views apply the rule, so the stored `passed` of an automatic grader is not
what the leaderboards read.

The graders:
- `exact`, `numeric`, `regex`, `contains`: deterministic, run automatically after generation.
- `python_tests`: extracts the last ```python block, runs the task's `tests.py` against it under resource limits and
  an import allow-list; score = fraction of tests passed.
- `check`: the task folder's own `check(text)` (a Python file of the task version), which returns pass or a score.
- `harness_cases`: the share of cases passed, from the per-case results an external harness stored with the answer.
- `judge_cc` and `judge_api` (for `type: judge`): Claude with the task's rubric and its `reference` (when it has
  one). Blind: the judge never sees the model or config name.
  - `judge_cc` runs in a Claude Code session by the rules in `judging/RULES.md` (`evalkit judge export`/`import`):
    the judge decides per rubric item, and evalkit computes the score.
  - `judge_api` runs through the API (default `claude-opus-5-5`, effort `high`, structured JSON output). It costs
    money, so it is not run automatically: `evalkit grade --judge`, optionally `--batch` (Message Batches API, half
    price, results within ~1 h).
- `human`: `evalkit human` walks through ungraded answers and stores your score.

### Exploration studies (finding the best local setup)
A config answers "how good is this model, run this way"; a study answers "which way of running it is fastest here".
`explore/<name>.yaml` tunes one model variant (model, quant, mode). It names one base config per group (an engine or
base setup of those weights), and candidates are compared only within their group. A grid study lists axes of server
options (`axes:`: where a table lives, a cache size, any flag), and every combination is a candidate; a planned
study (`consider:`) chooses its candidates from a survey (below). Exclusions can name a group, for an option that
matters for one size only. Quants are never in one study: a smaller quant is faster and less accurate, and a pick by
speed and RAM would always take it. Choosing the size is yours, from the leaderboards.

Results live in `explore_*` tables, never in `sample`, so candidates do not become configs or leaderboard rows; the
pick is then written into the real config, by hand or with `evalkit explore <name> --adopt <group> --write` (a new
config version). A study is one queue item (`evalkit queue add -e <name>`), resumes where it stopped, and stops
between candidates when the queue is put on hold. A run is identified by its probe settings and group bases and
candidates by their setup, so editing the axes of a running study keeps its measurements. What studies have taught
us, and the traps in the measurements: `explore/LEARNINGS.md`; read it before writing a study. Details:
`evalkit/explore.py`.

#### What a study measures
`evalkit explore <name>` starts each candidate from a cold page cache and measures load time, a first answer,
greedy decode (the questions of the `speed-memory` suite, a long answer), prompt processing at several depths,
memory (RSS split into the process's own and mapped model files, page-cache residency of each model file, VRAM, the
GPU/CPU weight split), in interleaved rounds so drift does not favour one candidate (with adaptive rounds, below, the
reference runs first instead and checks for drift). The decode questions are part of a run's probe settings, and so
of its hash: a run continues only with the questions it started with. An engine that keeps its prompt cache
whatever a request asks (QEngine) gets prefill probes that start with a line no prompt had.

Studies race: after each round, duplicates (same speed and RAM within noise, same answers) and candidates another
beats on speed or RAM without losing on the other stop, so later rounds measure only the contenders. Two
candidates' RAM is compared over the rounds both ran (in the race, the pick and the anchor): a server's RAM can
differ by GiBs between rounds (`explore/LEARNINGS.md`), so the most over two rounds would lose to the most over one.

With `ignore_ram: true` a losing candidate also stops within its round. A round measures first what the objective
reads (decode, the long answer, the objective's prefill depths; the turn probe for a turn objective) and then checks the candidate, with the race's own
rules (`explore.cut`): in stage 1 of a planned study it stops when it is not clearly faster than the reference, as it
can then neither win (within the tie margin the reference changes fewer options) nor be combined; otherwise it stops
when a trusted candidate beats it. It keeps its end snapshot, so the round counts, and skips what only matters for a
candidate that may win: the next-token distributions, the other depths and the recall task. A candidate is never cut
on decode alone when the objective weighs prefill too. With RAM counted nothing is cut within a round: a slower
candidate that holds less RAM may stay.

With `ignore_ram: true` a second round also runs only where it can change a decision. A run stores, when it starts,
how far each engine's speeds moved between two rounds of one candidate in earlier studies on the same GPU (the
largest change seen, `noise` in its spec), so a resumed run decides as it did. After round 1 a candidate runs again
only when moving its value by that noise either way changes what the race, stage 2 (the options that helped) or the
pick would decide (`explore.near_boundary`, through the race's own functions). With two rounds a median moves by half
of a round's change, the candidate's and the reference's together by at most the change itself, so the noise is the
margin. The reference runs first in each later round; when it moved more than the noise since round 1, every
candidate still in the race runs again, as interleaving no longer protects against drift. After the last stage the
candidate the pick prefers runs every round, and so does one that one more round could make the pick, so the pick's
numbers come from two rounds. A group whose only candidate left is its reference runs no more rounds. An engine with
fewer than ten such candidates for a speed the objective reads (Strata, QEngine today) runs every round, as before;
so does every study with RAM counted, whose decisions read RAM, which moves between rounds by GiBs on some engines.

In a study that races, prefill deeper than every depth the objective reads (`explore.deep_depths`; every depth when
it reads none) is measured only where someone reads it: in every round of the reference, and in a candidate's rounds
after its first. Those depths show how a setup holds up at long context, decide nothing, and took nearly half of a
study's probe time. Adaptive rounds give a second round to the pick and to a candidate near a decision, so the pick
reports them beside the reference; an engine without enough history gives one to every candidate still in the race.
A study of one round measures them for the reference only, and a pick the scoring changes after the pick's rounds
reports none. A study that does not race measures every depth of every candidate.

#### Quality: scoring a fixed text
Quality is judged against the group's reference, on the same tokens for every setup, never on generated answers.
Generated answers drift: one different token changes every word after it, a short task set is noisy, and easy tasks
are passed by every setup. So each setup reads a fixed text (`explore/text/<version>/`: code, docs, English,
multilingual, an agent transcript and one long document; `evalkit/scoring.py`) and gives the probability of the
real next token at each position. Its score is the mean of -log p: lower is better. The text is the judge, so the
score has a direction, compares across engines and quantisations of one model (when the token ids are identical),
and needs no BF16 reference. Its absolute value means little; only a difference on the same tokens counts, with a
95% margin from means of blocks of 20 positions, since neighbouring positions are not independent. Each engine's
adapter says how it reads the text (`Engine.scores`), so no other code asks which engine it is.

What it can and cannot see. It catches serious loss (a Q4 file requantised to Q3 or Q2 scored +1.1 and +1.6) and
cannot rank close setups: the margin is about 0.02 to 0.03 at the lengths used. It does not see damage to
positions (scaled rope, a 4-bit KV cache over long distances) even at 16k tokens, because ordinary text can often
be predicted from the words nearby. So a candidate that changes the KV type, the context or the position setup also
runs the 64k recall task (`long-context-recall-64k`) as pass or fail against the reference's result. A recall score
was tried (a model's recall of planted facts) and did not work: the model recalls them almost perfectly, so damaged
setups were not flagged; the existing task is the check that does flag them.

KL divergence is not the verdict. Nearly every real change, Strata's more precise fp16 KV included, is above any
threshold that still catches a broken setup, so a high KL says that predictions changed, not that they got worse. A
KL within `kl_max` (llama.cpp) is still good evidence that nothing changed and settles a candidate without a score;
a higher one leaves the decision to the score. `builds.py` keeps its own stricter use of KL.

Each candidate's quality is one of four states (`explore.SAME`, `HOLDS`, `DIFFERS`, `NOT_MEASURED`):
- `same`: the reference's own setup, or KL within `kl_max`. Trusted.
- `holds`: not worse beyond the margin, and the difference plus the margin within `loss_max` (0.05, about 5% less
  probability on the real token: the largest loss we accept not being able to rule out). Trusted. The report says
  "no loss found", never "same quality".
- `differs`: worse beyond the margin (also a tiny but clear loss: with many candidates about one harmless one in 40
  is rejected by chance), or a free check failed where the reference's did not (an answer is empty, reaches its
  `max_tokens`, or repeats itself in a loop: no extra run, they read the speed answers), or it changes KV, context
  or positions and fails the recall task the reference passes. Not trusted.
- `not measured`: no score (shown as pending while it can still be scored), a margin too wide to say, or a position
  change whose recall task has not run. Not trusted.

Scoring is never timed together with the speed rounds. The reference is scored once, and a score is kept per setup
and text, so later studies reuse it. Scoring covers a model's predictions on text, not the server's chat template,
sampling or the drafters' own code; the free checks are for what shows in the answers. `evalkit explore <study>
--quality` measures only distributions (llama.cpp, KL), for runs made before scoring and for the reference's noise
floor.

#### Picking a winner
Only trusted candidates may win, push another out or be combined; so may a `not measured` one whose options only
move data (kind `data`). A candidate whose quality differs, or was not measured, is never picked on speed alone.

The winner is chosen among the candidates still in the race, comparing speeds over the rounds those candidates
both ran (as RAM already is). It is the best by the study's `objective` (a weighted geometric mean of speeds against the reference; by
default the decode speed; or the time of an agent turn, below), within 3% (`explore.TIE`) the one holding the least RAM, within `ram_budget_gib` and
`min_context`. With `ignore_ram` RAM does not count: within 3% the candidate changing the fewest options wins, since
a smaller change is less to trust and RAM is not scarce for that study. The score never breaks a tie: it is not
precise enough. `anchor` compares each group's pick with one group's by score, so the engines of a variant are tuned
first and then compared, reusing the scores; the report says when the weight files differ too. `evalkit explore
<name> --report` shows the table, the pick per group and the trade-offs against it.

A weighted geometric mean values a 1% prefill gain at a fixed share of a 1% decode gain, whatever a turn looks like.
For agentic coding, what a gain is worth depends on the share of a turn's time it takes, so a study may rank on
seconds per agent turn instead (`objective: {turn: ...}`, `explore.merit`): the turn's new input over the speed of
prompt processing on a cached prefix, plus its output over the decode speed at that depth. Both speeds come from one
probe (`turn`): a code prefix at agent depth is read into the prompt cache, then sent again with new code and a
request for code back, so the prefill is what an agent sees (a few thousand new tokens on a cached prefix, not a
cold prompt) and the decode runs at depth on code, where a drafter's gain differs from prose. A server that did not
reuse the prefix makes it an error, as it measured a cold prompt. The turn mix (new input and output tokens per
turn) comes from the agent tasks' answers (`explore_plan.turn_mix`): every valid answer of a harness task that took
more than one turn, totals over the turns. Their new input counts what the server computed, so a prompt cache miss
counts in full; it is modelled at the cached-prefix speed, a simplification while misses are a small share. On this
machine's answers a turn writes about twice what it newly reads, so decode takes most of a turn and a prefill gain
weighs little. The mix is stored with the run (`objective` in its spec), so a resumed run decides as it did. A turn
objective stands alone; the weighted one stays for the studies that name it.

Full suites remain the judgement of the chosen config, queued separately and never used to choose between setups.

#### Planned studies
Planned studies (`consider:` instead of `axes:`, `evalkit/explore_plan.py`) reason before they measure. A grid
crawls every combination like a hyperparameter search, but most options can only matter in a known situation: an
expert cache when experts sit in RAM, a q8 KV cache or a shorter context when something spills, the table on SSD
when there is a table.

So a planned study first surveys each base setup without loading it: nvidia-smi, /proc/meminfo, and, where the
engine has a tool for it, `llama-fit-params --fit-print on` from the fork (GPU memory for weights, KV cache and
compute with everything on the GPU). The engine's adapter also reads the model's architecture from its files (a GGUF's
`general.architecture`, a checkpoint's `model_type`; each engine has its own names), so that a study can be compared
with earlier ones of the same architecture. A fact an engine cannot give is unknown, and an option that needs it is
skipped with that reason. The study then keeps only the options whose condition in its engine's catalogue holds, sizes
their levels from the facts, and records why for every option kept or skipped. The catalogue
(`explore/options/<engine>.yaml`, one per engine, so one study can hold groups of several engines) says what each
option does, what it trades, when it can matter, and whether it only moves data, changes rounding, changes the
weights or gives up a capability.

`evalkit explore <name> --survey` makes the survey and shows the plan without running it. It stops a kept server
first, because that server's VRAM would count against the model; `--dry-run` changes nothing, so it cannot make the
survey. The facts and the reasons are stored in the run's spec (SCHEMA.md, `explore_run`) and the plan in its
candidates (`stage`, `rationale`), so a resumed run keeps its plan.

Stage 1 tries each kept option alone against the reference; stage 2 combines only the options that helped on their
own. Racing prunes within each stage. Quality is scored after the speed rounds, so stage 2 combines options that
helped even when their quality is still pending. After the last stage the candidates are scored in ranking order,
the best first, stopping at the first that holds, and a combination that fails gets its single options scored so the
report names the one that costs quality.

A plan also reads what earlier planned studies on this machine measured (history priors,
`explore_plan.history_priors`): per option, every stage-1 candidate that changed only it, on the same GPU and engine,
whose facts match today's (the model spills on both or neither, whatever the option reads, since that flips results;
its condition gives the same answer; each size fact it reads is within a factor of two; facts of the moment, such as
the RAM free, take no part). A fact unknown on either side does not match, so engines without a memory estimate have
none. Priors are evidence for people, not measurements: they order the options (the ones that helped first) and are
shown in the plan and the report with their run, build and quality, but never skip an option, stand in for a
measurement or make a candidate trusted. Results flip on facts, and with the cut a known loser costs one partial
round. Dropping an option is a person's edit to `consider:`. A run stores the priors it read, so a resumed run keeps
its order after later studies add history.

What upstream sources say about an option (online priors, `explore_plan.online_priors`) is a `prior:` entry on the
option in the engine's catalogue: the source and its date, the claim, the hardware and version it was seen on, the
facts it depends on (a `when`) and a confidence. A person collects them, never the planner: their numbers are
anecdotal, unversioned and measured on other hardware, and a search made while planning would send what is being
planned to an outside service. They are shown apart from the history priors, with whether their `when` holds on this
group's facts, and they decide nothing, not even the order: a claim measured elsewhere does not rank against a
measurement made here. They live in git, not in the run's spec, since no decision depends on them; the report shows
the catalogue as it is now.

Shorter studies are a direction, partly built: `PLAN-explore-shorter.md`. A losing candidate is cut within its round,
a second round runs only where it can change a decision, deep prefill is measured only where it is read, and plans
read history priors and show online priors, and a study may rank on seconds per agent turn (above).

## Paths, the site and the hardware
Three things about "where" and "on what" each have one owner, because every copy of such a fact is one that gets
forgotten when it changes.
- **Where files are** (`evalkit/paths.py`): the root of the repo files and the data is `EVALKIT_ROOT`, else the
  checkout; the checkout is the folder of the code that runs. No module finds either from its own `__file__`. The
  code's own folder is the checkout, not the root: a sync's code fingerprint, a run's git state and the queue's
  `.venv` are the code that runs, whatever data it was pointed at. (The dashboard's start-up line is the one
  exception: it has to find this checkout's evalkit before it can ask `paths`.)
- **The machine's values** (`site.toml`, read by `evalkit/site_config.py`): ports, URLs, disks, sensor names and
  model lists are a fact about this desktop, not about evalkit's rules. The file is tracked in git because a run
  records only the commit it ran at; then the values a run used are recoverable from that commit, and `code_state`
  marks a run made with an edited `site.toml` as dirty. Nothing in it is part of a config version or makes a sync
  due. Parsing is strict: a typo must not turn into a default.
- **The hardware** (`evalkit/hw.py`): the only caller of `nvidia-smi` and the only reader of `/proc/meminfo` and
  `/sys/class/hwmon`. Separate parsers in the runner, the exploration planner, the environment capture and the
  dashboard would each have their own timeouts and failure behaviour. Those differences are the functions'
  contracts (what each raises, what returns None), so a caller still decides what a missing `nvidia-smi` means for
  it, and a readout that changes (a driver that prints another column) is fixed once.

## Database
SCHEMA.md has the tables and views.

### What counts, and why
Which answers count, the primary grade, pass, n/a and what is still to run are SQL views (`evalkit/views.py`);
`evalkit report`, the dashboard, the runner and the time estimate read them and only format. One definition means
the report, the leaderboard and the runner cannot disagree about a number. SCHEMA.md ("What counts") has the exact
definitions; the reasons:

- The dashboard's own questions have owners too: which config heads a model variant, which configs cannot take a
  suite, the Usage sums and a running run's progress are views (`leaderboard_variant`, `scope_cannot_take`,
  `usage_*`, `run_progress`); the combined board depends on what the person selects, so `evalkit/combined.py`
  computes it from the `benchmark_*` views. The page sends the selection and draws the answer, so a rule never has a
  second copy in a script that could drift from the report. A model variant's name is the config's label, which
  `configs.display_name` decides wherever a config row is made (its first run, `db.upsert_config_version`) and sync
  keeps current; the views take it as stored, from `config_variant`, so SQL has no copy of that rule.
- Results are append-only, so an answer's state is a column, never an edit of the answer: a rerun that replaces an
  answer points the old row at the new one (`superseded_by`), an answer made under a bug is set aside with a code
  (`invalid_code`), and a failed request keeps `status = error` with its `error_kind`, which the runner sets where
  the request failed (a named exception), not by reading the message afterwards. A harness task that ended on an
  error (a lost server, a timeout, the harness's own error) is an error even when the model had worked: its files
  are what was left when the request failed, not its answer.
- A schema change that moves data is one transaction with the version written last, and waits for unfinished runs:
  a half-done migration, or a run on older code writing into the new shape, would leave a database neither version
  of the code can read. The codes columns hold (`error_kind`, `invalid_reason`) are tables, not CHECKs, so they can
  grow without rebuilding `sample`.
- Opening the database, changing its schema and reading the repo into it are three separate steps (`db.connect`,
  `evalkit migrate`, `evalkit sync`). As side effects of one another, a dry run or a report would change the
  database, and a run could start on a yaml edited a minute earlier without anyone saying so. So `db.connect` only
  opens (read-only for reading commands, which get the views of the code that runs them as temporary views); a
  command that writes refuses a schema that is behind; `run` refuses while a sync is due. A migration step is
  checked by the state it creates and stamps its number, so a database at any older version reaches the newest and
  a second `migrate` changes nothing.
- The run queue syncs inside each item (`evalkit run --sync`), not as a separate step of the worker: the worker
  starts an item inside one write transaction, a sync that hashes a new model file can take minutes, and a separate
  step would be a state pause and cancel would have to know about. The item's log shows what the sync did.
- One process at a time runs models, and "is it running" has one rule: the GPU lease (`evalkit/runqueue.py`, table
  `lease`). Guesses from `pgrep` matches, a heartbeat file and a freshness window disagree with one another, and a
  crashed run stays "running" until someone notices. A lease is taken with one conditional write (two holders can't
  exist) and renewed every few seconds. A holder whose process is gone frees it at once, so a crashed run stops
  being live by itself while its row keeps the status it was left with (results are append-only); the expiry only
  catches a holder that is alive but not renewing (stopped, hung, locked out of the database), and a run that finds
  its lease taken stops at its next answer as interrupted, so two runs never share the GPU. The item's own process
  writes how it ended as it lets the lease go, so the item's state is right even when its worker died meanwhile.
  Every model server evalkit starts has a row with the process using it, so the next holder of the GPU can stop one
  whose run was killed outright. A direct `evalkit run` takes the lease or refuses, rather than queue itself, so the
  commands keep doing what they say; queueing is `evalkit queue add`. The worker reserves the lease for the item it
  starts and the item's process takes it over, so nothing can slip in between.
- The queue's two queue-wide actions are named for what they do: `hold` lets the running item reach its next clean
  boundary (between the suites of a collection, between the candidates of a study) and starts nothing new; `stop`
  holds and pauses the running item now. Both keep every answer made, and resuming reuses them.
- The worker runs only while there is work, and the queue starts it (`runqueue.start_worker`), as gamekit's queue
  worker plays until its queue is empty and exits. A worker that stays up keeps running the code it started on, so
  every merge would need someone to restart it, and a missed restart launches runs with an old command line. So a
  worker is started from the code on disk, and one that is working checks the code between items and runs itself
  again when it changed. It stops in the same write transaction that finds nothing left to start, and an add starts
  a worker after its own write when it finds none, so an item can't be left waiting between the two. It is not a
  systemd service: after a reboot waiting items need `evalkit queue start`, which keeps a reboot from starting a
  model on its own.
- A reader that does not sync reads what each config can take from the yamls as they are now
  (`views.with_yaml_support`), so a yaml edited since the last sync, or a database just migrated, shows the right
  n/a and the right work left.
- An answer to an older version of a question does not count: the question changed, so the answer may be wrong
  for it. An answer from an older setup of the config, or made before its answer format was enforced, keeps
  counting until a rerun replaces it: the model and the question are the same, and dropping it would leave holes
  in the leaderboard until the rerun has run. The report shows how many such answers each row holds (out of date).
- A question a config cannot take (no vision, a prompt larger than its context: `evalkit/support.py`) is n/a: not
  asked, not in its score, and not counted against it.
- A collection counts each (question version, params, rep) once, under its first member suite that asks it, so a
  question two member suites share is not counted twice.
