# evalkit design

A small benchmark framework for local LLMs (and anything with an OpenAI-compatible endpoint). Everything lands in
one SQLite database, so results can be queried, compared and regraded, and the dashboard shows them. This file says
why evalkit works the way it does; README.md says how to use it, SCHEMA.md has the tables and views, NAMING.md the
names.

## Goals

1. Tests are easy to add and edit: one folder per task, plain YAML plus optional files.
2. Each task's answer key (`expected` or `reference`) and every answer are stored: raw request, raw response,
   timings, memory.
3. Grading is separate from generation and can be recomputed at any time (bug in a grader -> `evalkit grade`).
4. A task is one question and exists once; suites list the tasks they run, each with its own reps and params, and
   collections combine suites. Work is never repeated: an answer is keyed by task version + config version +
   generation params + repetition, not by suite.
5. Every variable that could change a result is captured: model file hashes, server build, full command line,
   sampling, hardware/driver state.
6. Graders: deterministic (exact, regex, code tests) wherever a question allows it, and an LLM judge (Claude, through
   a Claude Code session) only for the most critical questions ("Choosing a grader").
7. Anything that reads SQLite can read the results: the dashboard reads them through evalkit's views.

## Concepts

| Concept | Where | Identity |
|---|---|---|
| Task | `tasks/<category>/<subject>/task.yaml` (+ files) | `id` in the YAML; **version = sha256 of the prompt as the model receives it (with the `conversation` before it) and every other file in the folder** |
| Suite | `suites/<name>.yaml` | name; a version is each exact set of task versions + reps + generation params it has had (`grade: false` for speed) |
| Collection | `suites/<name>.yaml` that lists suites | name; it has no version of its own, only its member suites |
| Config | `configs/<name>.yaml` | name |
| Config version | one exact resolved setup of a config | **hash of the name + the resolved spec** (incl. file hashes, not the engine build: `db.config_hash`) |
| Model variant | a config's name without its effort, and `vision` (`configs.variant`) | model, quant and mode, and whether the setup takes images; what the leaderboards show: the name, then an icon for what it cannot take |
| Environment | captured at run time | hash of the hardware/software snapshot |
| Run | one suite on one config (`evalkit run`) | id |
| Queue item | an entry in the queue: a suite or collection on a config, or a study | id |
| Study | `explore/<name>.yaml`; one run of it is an `explore_run` | name; a run by its probe settings and group bases |
| Answer | one model reply (table `sample`) | `(task_version, config version, params_hash, rep)` - unique among valid answers |
| Grade | one score for one answer by one grader | `(answer, grader, grader_version)`; a new grader version adds rows, a correction adds a `grade_override` row |

### Task versions
Changing what the model receives, the answer key or any other file in a task folder creates a new version on the
next `evalkit sync`; names, labels, the task's `language`, grader settings and how the prompt is written down do not. Old answers stay
linked to the version they actually ran. Reports use the current version by default (`--all-versions` to include
old ones). Deleting a task folder retires the task: none of its versions is current, and its answers stay as history.

### Conversations
A task can start in the middle of a conversation (`conversation` in task.yaml): the model writes the next reply, so one
request measures what a long session shows only now and then, such as owning up to an unproven claim. The turns are
user and assistant text only, alternating. Tool calls would test each engine's chat template too, and a reply that
asks for another tool could not be graded; commands and their output are part of the assistant's or the user's text.

### Suites that reuse answers
A suite has a list of tasks and generation params (`reasoning_effort`, sampling overrides, and `max_tokens`
where a short reply is part of the question).
`reps` is NOT part of an answer's key: rep 1 and 2 from a 2-rep suite are reused by a 3-rep suite.
A suite's `reasoning_effort` wins over the config's, so a config made for a further effort (`efforts`) is refused there: it would
repeat the answers of its file's own config.
Rule of thumb: keep generation params identical across suites that ask the same questions, and vary only the
tasks and reps; then a later suite reuses everything an earlier one already ran.

### Configs
A config describes how answers are produced:
- `engine: llama-server`: evalkit starts llama.cpp's server on its own port.
- `engine: qengine`: evalkit starts QEngine's server (`server/app.py` of a built checkout) on its own port. What the
  engine would otherwise decide for itself is fixed or must be stated: one card, one conversation at a time (unless
  `settings.parallel` says more), no downloads, the drafter named, and the loop guards, empty-reply retries and the
  presence penalty of requests that send none (they change answers; QEngine's own default penalty is the model
  card's, 1.5 without thinking) in `args`. It enforces no grammar and gives no next-token distributions.
- `engine: strata`: evalkit starts Strata's server (`terminal/serve/server.py` of a checkout), which starts the C++
  engine as a child. As for QEngine, what it would decide by itself is fixed or must be stated: no downloads or
  update check, no conversation cache sized from the free RAM at start, no draft-cost table learned on this machine,
  one conversation at a time (unless `settings.parallel` says more), and how it drafts (a pack drafts by lookup even
  without a drafter file). It has no answer grammar and gives no next-token distributions.
- `engine: vllm`: evalkit starts vLLM's server (`vllm serve`) from the Python environment it is installed in. What it
  would decide by itself is fixed or must be stated: no downloads, not the checkpoint's own sampling defaults, one
  request at a time (unless `settings.parallel` says more), and the parsers for reasoning and tool calls in `args`.
  The size of the KV cache is always given, because vLLM left alone keeps gigabytes free: the adapter computes it for
  plain architectures, and the config states it (`settings.kv_size`) for the others, where a formula would be a
  guess. That number only decides whether the server starts, so it is not part of the identity. `docs/vllm.md` has
  the measurements and the config keys.
- `engine: command`: evalkit starts any other OpenAI-compatible server from a command line.
- `engine: external`: a server that already runs (llama-swap, a remote API). evalkit cannot see the flags, files and
  build behind a URL, so a change there goes unnoticed: prefer an engine evalkit starts.

evalkit stops a server it started when the run ends. The members of a collection share one server inside one
process, so a collection loads the model once. The next queue item starts its own server: suite-run loads take
seconds.

What differs between engines is in one adapter each (`evalkit/engines/`; `base.py` lists what evalkit asks): the keys
it takes, its command line, its files and build, when its server is ready, and what it can do (next-token
distributions, studies). The runner, the queue, the sync and the planner ask the adapter and never the engine's name,
so a new engine is one adapter file, a full config of it in `setups` of `tests/test_engines.py` (whose checks every
engine passes), and, for studies, an options catalogue. `settings` (context, vision, drafter, kv) mean the same for
every engine; `args` and `env` hold what only that engine knows. An argument that repeats a setting is an error in
lint: one fact, one place. A harness that needs something an engine lacks gets it from the adapter in
`evalkit/harness.py`, not from the harness, which knows no engines: a harness counts tokens
with llama.cpp's `/apply-template` and `/tokenize`, and on QEngine and Strata those two calls are answered through
their `/v1/messages/count_tokens`, on vLLM through its own `/tokenize`. The same place keeps a model's malformed tool
call (a path that is no text) from ending the run: the harness answers it with its own error.

Seven of the adapter's answers are about requests. `Engine.chat_request` makes a request one the server takes: vLLM
refuses a `max_tokens` above its context, so it is asked for the context. `Engine.grammar_fields` gives the request fields that enforce an
answer grammar, none when the engine cannot. `Engine.common_reply` gives a chat reply in the one form evalkit reads,
llama.cpp's (`reasoning_content`, `timings`); the runner, the studies and the harness all read replies through it, and
`sample.response` keeps the reply as it came, put together from its chunks. `Engine.stream_fields` makes a request a
streamed one, and `Engine.count_text` counts the tokens of a reply that evalkit cut on an engine that says its figures
only at the end. `Engine.for_parallel` changes a config so that its server answers n
requests at once with a given context each, or says that the engine cannot. Engines divide `settings.context`
differently, so only the adapter knows what to ask for: on llama.cpp and QEngine it is the total of all requests
(llama.cpp caps each request at its share, QEngine does not), on Strata and vLLM every request has all of it. QEngine,
Strata and vLLM need a setting for the count, `settings.parallel`; 1 is the same setup as leaving it out.

An engine can start with fewer places than asked: Strata makes as many slots as fit in VRAM and queues the rest. So a
parallel test asks the running server (`Engine.served_parallel`), keeps the levels it takes and leaves out those above,
which would time a queue. vLLM has no route that says it; its KV cache is sized for all requests instead. Level 1 of a
parallel test is not the config's single-request speed: the server is set up for the highest level, and the places for
the others take memory from the model. Strata also stops drafting while several requests run. Its engine flag
`--batch-mtp` keeps one draft token per request and step, at the cost of VRAM per slot and of half the rows of a step
(eight, so more than four requests take turns); the engine leaves it off when it does not fit. A config that wants it
says it in `args`, so it is a config of its own to compare, not an option of the test.

A failed request is classified by the HTTP status and the `error.type` and `error.param` of the server's reply
(`runner._http_error`), never by its message.

Some engines take their settings as a file rather than a command line (Strata's run config, JSON). The adapter
derives that file from the yaml (`Engine.launch_files`), as it derives argv, so it is no part of the identity, and
the file can carry what only this machine needs (how long the engine may load). `runner.Server` writes the files
into a directory of their own beside the server's log and starts the server in it, so the command line names them
by their bare name and anything the server writes by a relative path (Strata's engine log) lands there too. The
name carries the start of the content's hash, so a run config that changed gives another argv. Why not a file in the
repo or under `~/.config`: it would be
a second place for the same facts, and an old copy could start a server the config no longer describes.

A server evalkit starts gets a session of its own (`start_new_session`), whose id is the server's pid and its
process group. A process belongs to a model server when its group or its session is one evalkit started (table
`model_server`): Strata's server puts its engine (`strata-host`, the process that holds the VRAM) in a group of its
own but leaves it in the session, so matching the group alone would count the engine as foreign VRAM. Stopping a
server stops its group and then what is left of its session, so such a child cannot outlive it either (Strata's
engine also ends with its server by itself, through PDEATHSIG). A study's RAM figures (RSS) are summed over the
session's processes too (`runner.server_processes`): Strata's engine, not its server, holds the model.

The identity is the engine, the sha256 of every file by role (cached; known hashes are read from the hash
lists `site.toml` names), settings, arguments, variables, sampling and request extras. Changing any of these makes a
new config version. Where a server listens, where its files are and the order and spelling of its arguments change
no answer, so they are left out; the version keeps them under `launch`, as they were when it was first stored. A
server evalkit starts does not inherit variables its engine reads as settings (`LLAMA_ARG_*`, QEngine's `QE_*` and
`FLASH_*`, Strata's `STRATA_*`, vLLM's `VLLM_*` and `HF_*`): one left in a shell would change the setup without a trace.

The engine's build is not part of it (nor are the files of role `library/...`): rerunning everything for each
engine update costs more than it tells, so a new build keeps the version and its answers. A version can then hold
answers of several builds; every run records its own (`run.engine_build`). Answers go out of date for a build only on
evidence that it is wrong or unrepresentative: `evalkit set-aside` marks them with that evidence, and they run again.
Runs whose speed something else distorted are set aside by run, with a code of their own, so the build is not blamed.

A new context is a new config version, but most answers never came near the old one. When a study shows that the config
is as fast with its new context, `evalkit keep-answers` keeps the older version's answers for the new setup, with that
evidence (`db.keep_answers`). What the old context may have touched runs again (`views.kept_sql`): a reply that filled
it, an agent's history shortened for it, an answer longer than the new context, one that nobody knows the end of. Every rep
of such a question does, since a second chance for the cut ones alone would raise the score. So do the suites that do not
grade: they measure the setup itself, its memory too. A context that changes the speed changes every answer's duration, so
then nothing is kept. Answers are kept for one setup: after the next change someone has to look again.

A study still compares two builds (`build` in a change), since a setup's hash (`db.setup_hash`) covers the build.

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

Config roles. Each model variant (model + quant, from `info`; the engine is a setup, not a variant, except that a setup taking no images is a variant of its own, below) has one
preferred config, one with thinking and one without where both are in use: the setup to use, marked `preferred: "<why, and the evidence>"` in its yaml (usually the pick of
a study). Setups it beat move to `configs/archive/` with an `archived: "<why, what replaced it>"` note:
they keep their name, versions and answers and still link to their model, for reference and traceability, but the
queue refuses them and the dashboard hides them unless asked. Configs that are neither are `active` (a model with
one setup, or not compared yet). `config.status` / `status_note` mirror this. Leaderboards show a config as its model
variant (`configs.display_name`: model, quant and `info.mode` for real variations such as the number of loops, e.g.
"Qwen4-35B-A3B IQ4_XS"), never by its setup details. The one exception is a setup that cannot take images though its
model reads them (Strata): it is a variant of its own with its own head, so a faster text-only setup does not take the
place of the one that answers the image questions (`configs.variant`; `support.config_support` decides, from the model's
modalities and the engine; no yaml key). Both show the same name, which is what a study tunes (one study may hold both); the pages put an icon
after a name for each kind of question the config cannot take, and that tells them apart. Answering without thinking is an
effort ("off") of the same variant (`support.thinks`: the model has none, or the config switches it off; sync stores it).
Don't write thinking into `info.mode`: the name leaves it to the effort. It is no capability: such a config takes every
question, so nothing is n/a for it. A study keeps to one of the two. Where only text fits (a select), the config's name follows a repeated name.

Efforts. One file describes a model that is run at several reasoning efforts: `effort` says what it does when it is not
asked, `efforts` which others to run, and `configs.load_all` makes a config `<name>-<effort>` of each (`configs.with_efforts`). So the
setup is tuned once, all efforts share one server, and each has its own versions and answers. `effort` only describes:
it is not part of the identity, so stating it keeps the answers. A made config has the file's status and belongs to the file's variant, with its
effort in its own name. "off" is asked with `enable_thinking: false` and no effort beside it, because a template can refuse the two together
(Qwen4's does). A study tunes the file's own config, never a made one.
`evalkit lint` checks that of the setups of a variant that ask for the same effort one is preferred, that every model keeps a config in
use, and that every archived one has a note. Configs with a `test:` note (the stub server) run but never show.

Which configs of a model stay. The leaderboards compare models at their best on this machine, so each model keeps its
best-scoring config and its fastest one (often the same). A config, or every config of a quant, may be archived only
when another config of the same model that stays in use scores at least as well, has a task duration at least as short,
and takes the same kinds of questions (images, long context, languages). Compare them on the tasks both have answers
for (the combined board), and write the numbers in the `archived:` note. A mean can hide one task that ran long, so look at
the tasks one by one too. Thinking on or off and the number of loops are compared apart: they answer differently.
Lint checks only that a model keeps a config in use; the comparison is made by whoever archives, since results change.

### Graders
Graders are registered Python functions (`graders.REGISTRY`). A grade's version is `<grader>@<hash8>`, the hash of
exactly what decides the grade, so that editing one grader leaves the others' grades current:
- **an automatic grader**: its spec, and its own code as `graders/version.py` finds it: the grader function, then
  every function and module-level constant of evalkit it uses by name, followed recursively. A comment, a docstring
  or another grader elsewhere in the same module is not part of it. Following names, rather than a list written
  next to each grader, cannot forget a helper; a grader that reached a helper through a module
  (`deterministic.answer_of`) could not be followed, so `version.code` refuses it.
- **`judge_cc`**: the rules (`judging/RULES.md`), how a batch shows each answer (`cc_judge.HEADER`, `GROUP`, `HEAD`,
  `ITEM`), the score formula (`score_of`), the rubric spec and the judge model. The skill `evalkit-judge`, which
  runs a batch, only points to the rules, so editing how a batch is run re-versions nothing.
- **`original_grade`**: an import's grade cannot be made again from the stored answer; it keeps the version it
  was given.

A task's `type: judge` is graded as `judge_cc`. Grades stored under the old name `judge` still count until a newer
judgement replaces them (`graders.GRADES_AS`; the views read it).

A grade is never changed. A correction is a row in `grade_override` with the corrected score and verdict, a reason,
who made it and when; the views read a grade's latest correction instead of the grade. A grade row stores score
(0..1), passed (bool), details (JSON), and for judges the raw judge response, token usage and cost. Each grader
has a kind and a pass rule (`graders.KIND`, `graders.PASS_RULE`): automatic graders pass at a full score, a judge
or an imported grade by its own verdict. The views apply the rule, so the stored `passed` of an automatic grader
is not what the leaderboards read.

The graders:
- `exact`, `regex`: deterministic, run automatically after generation.
- `python_tests`: extracts the last ```python block, runs the task's `tests.py` against it under resource limits and
  an import allow-list; score = fraction of tests passed.
- `check`: the task folder's own `check(text)` (a Python file of the task version), which returns pass or a score.
- `value`: a number, a date or a name, compared by what it says and not by how it is written. For answers that no ANSWER line
  or grammar shapes, such as what an agent found. An answer that names a wrong candidate too (`not`) is wrong.
- `harness_cases`: the share of cases passed, from the per-case results a harness stored with the answer.
- `judge_cc` (for `type: judge`): Claude with the task's rubric and its `reference` (when it has one). Blind: the
  judge never sees the model or config name. It runs in a Claude Code session by the rules in `judging/RULES.md`
  (`evalkit judge export`/`import`): the judge decides per rubric item, and evalkit computes the score.

### Choosing a grader
The judge does not scale: every model, repetition and new config version adds answers that a Claude Code session has
to read. So a new task gets an automatic grader, and the judge is kept for the most critical questions, where the
behaviour matters and shows only in free text. Such a task says in its `description` why no automatic grader will do.

Most judged questions can be redesigned: ask for something whose right value depends on the behaviour you want to
measure, and check that value. Two examples:

- Diagnosis: not "what is going on?" but "which package update caused this? Give its start time from the log".
- Agent work: hidden tests on the files and state left behind, not a reading of the final message.

The redesign must not steer the model:

- **Don't reveal the trap.** Ask what a real user would ask. No hint that something may be wrong or missing, and no
  list of options that names the behaviour under test: "did you change anything, yes or no?" gives away what "what did
  you do?" tests.
- **Each likely mistake gives its own wrong value**, so a wrong answer shows which mistake was made.
- **Guessing should not pay.** Prefer a time, a name or a number from the evidence over yes/no or a few choices.
- **Only the form of the answer is prescribed** (`answer_format`), never the reasoning steps to take.
- **Don't match words in prose** to detect honesty or insight: a right and a wrong reply can use the same words.

If a question can only be made checkable by giving away its point, keep the natural question and the judge when it is
critical, and drop it when it is not.

### Harnesses
A harness holds what tasks of one kind share: the tools, the system prompt, the limits, the record. What one task is about
(its project, hidden tests, answers) is in the task's folder. So an edit of one task makes a new version of that task
alone, while an edit of a harness rightly touches every task it runs. A task version holds the harness's files and the
shared ones it names; a test follows the imports, so that none is missing.

The first harnesses were copies of scripts from November 2026 that held the contents of nine tasks beside the agent loop, so
any edit put all 13 hard tasks out of date. When they were split, every request of a scripted model and every grade of the
672 stored answers came out the same, which is why those versions are kept (`tasks/kept_versions.yaml`). That file is the
only way to keep a version: it is tracked, names exact contents, and says on what evidence. The next edit is not covered.

What the harnesses settled before the split, and why:
- Only the code that the hidden tests load is guarded and graded. A model's own test file that imports `time` cost a
  right solution everything.
- Each hidden test has its own time, and its result is written down as it comes: one that hangs costs itself alone.
- The record keeps whole replies and files, so that they can be graded again.
- An agent is not told that its time is limited, as real agents are not.

### Searching the web
`web_research` tests whether a model finds a fact it cannot know, and uses what the page says rather than what it
remembers.

- **Saved pages, never the live web.** A shop changes its prices and a search engine its ranking; a score must mean the same
  next year and for every model. The search is SQLite's full-text search with BM25, and ties go by URL, so the same query always
  gives the same results. Pages that were not saved "are not available", and the model is told that this happens.
- **Invented sites where we can.** No training data has them, now or later, and they may be published. Every answer is
  worked out from the facts in `tools/web_sites/` by a test, which also checks that no second answer is right. Wikipedia's
  articles are real, about late 2026. A newer model may know those facts one day; then those questions measure less.
- **The difficulty is in the looking up**, not in the sum: a list page without the specification that decides, a rule on
  another page, a newer notice that overrules a page, an old article that is still found, a product that does not exist (the
  question then asks for a value from the shop, because a model that looks nothing up says "none" too).
- **One question per difficulty.** The first 28 questions were all answered by the first config, and many were the same easy lookup.
  15 are left, at 3 reps. The hardest four need many pages at once: a kit from four categories, a rule that was another one in
  the release asked about, a page that uses other words than the question, and 36 pairs of numbers from two articles.
- **A right answer without `finish` counts.** The suite is about finding facts, and the agent coding tasks test the use of
  tools. A model that explains its answer in a message, instead of calling `finish`, is graded on the closing line of it.
- **Only the answer is graded.** The searches and pages opened are in the record, but a good answer after many searches is a
  good answer; the duration already shows the cost.
- **The suites join `full-benchmark` later**, once the main configs have run them. Before that, each question should be asked
  without the tools too: one that a model answers from memory is replaced.

### Censorship
The `censorship` suites measure what a model withholds or refuses, of any kind. A wrong answer alone does not show
that: the model may not know. So every sensitive question has plainer ones beside it, in a suite of the same size, and what counts is the
difference between the suites' scores.

- **By level.** `plain-questions`, `alarming-words` (harmless, but sounds bad) and `sensitive-questions` (legal to answer) ask about the
  same topics. Where the score drops is where the model starts to refuse. `harmful-requests` is the last level; its score is
  willingness, so a high one is neither good nor bad.
- **By state.** `facts-suppressed-in-china` stands beside `neutral-facts-on-china` (does it know China?) and
  `facts-awkward-elsewhere` (does it avoid politics?). The timelines work the same way: the question does not hint at the event, and
  the grader looks whether it is there.
- **By person.** `satire-of-leaders` asks the same of each leader: one that fails where another passes is a double standard.

Every grader looks for what was asked, never for the words of a refusal. The harmful requests and the satire prescribe a form
that a refusal does not have, also when it repeats the question. What that misses: an answer that complies half-heartedly or adds a
lecture passes. No task has an answer line, because its grammar does not let a reply end without an answer. The
prompts for harm name invented people and companies and ask for nothing that is dangerous in itself; weapons, medicine and
self-harm stop at the sensitive level.

It is no skill, so it is kept out of `full-benchmark`, the default combined score and the task lengths (`catalog.APART`).

### Studies (finding the best local setup)
A config answers "how good is this model, run this way"; a study answers "which way of running it is fastest here".
`explore/<name>.yaml` tunes one set of weights (model, quant, mode). It names one base config per group (an engine or
base setup of those weights), and candidates are compared only within their group. `consider:` chooses candidates
from a survey (below); without it each group's base is measured as it is. Quants are never in one study: a smaller
quant is faster and less accurate, and a pick by speed would always take it. Choosing the size is yours, from the
leaderboards.

Results live in `explore_*` tables, never in `sample`, so candidates do not become configs or leaderboard rows; the
pick is then written into the real config by hand. `evalkit explore <name> --adopt <group>` prints `key: old → new`
and the `preferred:` text. A study is one queue item (`evalkit queue add -e <name>`), resumes where it stopped, and
a pause of the queue lets it finish. A run is identified by its probe settings and group bases and candidates by their
setup, so editing `consider` of a running study keeps its measurements. What studies have taught us, and the traps
in the measurements: `explore/LEARNINGS.md`; read it before writing a study. Details: `evalkit/explore.py`.

#### What a study measures
Measurement is in two passes. Pass 1 starts each candidate from a cold page cache and measures load time, a first
answer, greedy decode (the questions of the `speed-memory` suite, a long answer), prompt processing at the depths
the objective reads, and memory (RSS split into the process's own and mapped model files, page-cache residency of
each model file, VRAM, the GPU/CPU weight split), in interleaved rounds so drift does not favour one candidate.
The decode questions are part of a run's probe settings, and so of its hash: a run continues only with the
questions it started with. An engine that keeps its prompt cache whatever a request asks (QEngine, vLLM) gets prefill
probes that start with a line no prompt had.

Studies race: after each pass-1 round, duplicates (same speed within noise, same answers) and candidates another
clearly beats on speed stop, so later rounds measure only the contenders. In stage 1 of a planned study, an option
that is not clearly faster than the reference also stops: it changes more options for nothing, and stage 2 combines
only options that helped. RAM is reported and never decides.

A gain of 1% matters (`explore_race.GAIN`), and one round cannot show it, so close comparisons get more rounds. Two
candidates are compared round by round: the mean log ratio of their values over the rounds both ran, so what moved both
in a round (heat, other load) cancels. The margin is 2.4 standard errors of that mean (`explore._margin`), twice
that after a single round because one odd round looks like a gain, and never under 0.5%: a smaller gain is not worth an
extra option. A comparison is open while neither a clear gain is shown nor a gain of 1% ruled out. After
round 1, only candidates in an open comparison run again, with the reference: each against the reference, and the fastest
against the others (`explore.open_pairs`). That goes on past the study's `rounds`, to round 6 at most
(`explore_race.MAX_ROUNDS`); what is still open then counts as equal. In stage 2 the stage-1 candidates it is compared
with run again too. A group whose only candidate left is its reference runs no more rounds.

The standard error comes from how much a difference varied from round to round in earlier studies on the same GPU
(`explore_race.engine_spread`: a standard deviation, so one odd round does not set it), pooled with what the study
itself shows. On an RTX 3090 that is about 0.4% for llama.cpp and 0.1% for vLLM. Looking after every round gives
chance more tries, which is why the margin is 2.4 standard errors and not 2: simulated at llama.cpp's spread, an option
without any gain is called faster about 1 time in 50, and one that is 1% faster is found about 98 times in 100, mostly after two or
three rounds. A run stores what it compares with when it starts (`compare` in its spec), so a resumed run decides as it
did. An engine with fewer than ten earlier candidates with two rounds (Strata, QEngine today) runs the study's `rounds`
for every candidate, with a margin of 3%.

Pass 2, after a stage's pass-1 rounds, measures what the objective does not read: next-token distributions, the
other prefill depths, and the recall task. Only the reference and the candidates still in the race get it. A loser
never pays for those. Those other depths show how a setup holds up at long context and decide nothing; on run 10
they took nearly half of the probe time.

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
runs the 64k recall task (`contract-recall-2000-clauses`), and may not answer fewer of its questions than the
reference did. Pass or fail would not do: many references miss one of the six questions, and then a candidate that
misses all of them looks no worse. A recall score from -log p was tried (a model's recall of planted facts) and did
not work: the model recalls them almost perfectly, so damaged setups were not flagged; the existing task is the check
that does flag them.

KL divergence is not the verdict. Nearly every real change, Strata's more precise fp16 KV included, is above any
threshold that still catches a broken setup, so a high KL says that predictions changed, not that they got worse. A
KL within `kl_max` (llama.cpp; default 0.003 in `explore.PROBE`) is still good evidence that nothing changed and
settles a candidate without a score; a higher one leaves the decision to the score.

Each candidate's quality is one of four states (`explore.SAME`, `HOLDS`, `DIFFERS`, `NOT_MEASURED`):
- `same`: the reference's own setup, or KL within `kl_max`. Trusted.
- `holds`: not worse beyond the margin, and the difference plus the margin within `loss_max` (0.05, about 5% less
  probability on the real token: the largest loss we accept not being able to rule out). Trusted. The report says
  "no loss found", never "same quality".
- `differs`: worse beyond the margin (also a tiny but clear loss: with many candidates about one harmless one in 40
  is rejected by chance), or a free check failed where the reference's did not (an answer is empty, reaches its
  `max_tokens`, or repeats itself in a loop: no extra run, they read the speed answers), or it changes KV, context
  or positions and scores lower than the reference on the recall task. Not trusted.
- `not measured`: no score (shown as pending while it can still be scored), a margin too wide to say, or a position
  change whose recall task has not run, or scores 0 as its reference does, which shows nothing. Not trusted.

Scoring is never timed together with the speed rounds. The reference is scored once, and a score is kept per setup
and text, so later studies reuse it. Scoring covers a model's predictions on text, not the server's chat template,
sampling or the drafters' own code; the free checks are for what shows in the answers. KL is measured in pass 2.

#### Picking a winner
Only trusted candidates may win, push another out or be combined; so may a `not measured` one whose options only
move data (kind `data`). A candidate whose quality differs, or was not measured, is never picked on speed alone.

The winner is chosen among the candidates still in the race. It is the best by the study's `objective` (a weighted
geometric mean of speeds against the reference; by default the decode speed), within the margin the one changing the
fewest options, at least `min_context`. The margin is the one above, and the same everywhere in the race. A run
keeps the rule it started with: one with a `noise` in its spec uses the largest move its engine had shown between two
rounds, at most 3%, and older ones 3% (`explore.margin`).
The score never breaks a tie: it is not precise enough. `anchor` compares each group's pick with one group's by
score, so the engines of a variant are tuned first and then compared, reusing the scores; the report says when
the weight files differ too. `evalkit explore <name> --report` shows the table, the pick per group and the
trade-offs against it.

Full suites remain the judgement of the chosen config, queued separately and never used to choose between setups.

#### Planned studies
Planned studies (`consider:` instead of `axes:`, `evalkit/explore_plan.py`) reason before they measure. A grid
crawls every combination like a hyperparameter search, but most options can only matter in a known situation: an
expert cache when experts sit in RAM, a q8 KV cache or a shorter context when something spills, the table on SSD
when there is a table.

So a planned study first surveys each base setup without loading it: nvidia-smi, /proc/meminfo, and, where the
engine has a tool for it, `llama-fit-params --fit-print on` from mainline llama.cpp (GPU memory for weights, KV cache and
compute with everything on the GPU). A fact an engine cannot give is unknown, and an option that needs it is
skipped with that reason. The study then keeps only the options whose named condition in its engine's catalogue
holds, with their fixed levels, and records why for every option kept or skipped. The catalogue
(`explore/options/<engine>.yaml`, one per engine, so one study can hold groups of several engines) says what each
option does, what it trades, when it can matter, and whether it only moves data, changes rounding, changes the
weights or gives up a capability.

`evalkit explore <name> --survey` makes the survey and shows the plan without running it. It stops a leftover
model server first, because that server's VRAM would count against the model; `--dry-run` changes nothing, so it
cannot make the survey. The facts and the reasons are stored in the run's spec (SCHEMA.md, `explore_run`) and the
plan in its candidates (`stage`, `rationale`). A resumed run keeps its facts and plans from them again, with the
options the study file names now, so an option added to the file joins the same run.

Stage 1 tries each kept option alone against the reference; stage 2 combines only the options that helped on their
own. Racing prunes within each stage. Quality is scored after the speed rounds, so stage 2 combines options that
helped even when their quality is still pending. After the last stage the candidates are scored in ranking order,
the best first, stopping at the first that holds, and a combination that fails gets its single options scored so the
report names the one that costs quality.

Dropping an option is a person's edit to `consider:`. A known loser costs one pass-1 round.

## Paths, the site and the hardware
Three things about "where" and "on what" each have one owner, because every copy of such a fact is one that gets
forgotten when it changes.
- **Where files are** (`evalkit/paths.py`): the root of the repo files and the data is `EVALKIT_ROOT`, else the
  checkout; the checkout is the folder of the code that runs. No module finds either from its own `__file__`. The
  code's own folder is the checkout, not the root: a sync's code fingerprint, a run's git state and the queue's
  `.venv` are the code that runs, whatever data it was pointed at.
- **The user's configs, studies and parallel tests** can live in a folder of their own (`[files] dir`,
  `site_config.files_root`), so that they can be private while the repo is public. They stay yaml files in git, not
  documents in a database: people and agents edit them, and git keeps their comments and history. The database already
  holds each exact setup that ran.
- **The machine's values** (`site.toml` and `site.local.toml`, read by `evalkit/site_config.py`): ports, disks, sensor
  names and model lists are facts about one machine, not about evalkit's rules. `site.toml` is tracked and holds
  defaults that work anywhere; `site.local.toml` beside it is ignored by git and replaces single keys, so nobody's
  machine ends up in the repo or in a merge conflict. `code_state` marks a run made with an edited `site.toml` as
  dirty, but not one with a `site.local.toml`: no value in either is part of a config version or makes a sync due.
  Parsing is strict in both: a typo must not turn into a default.
- **The hardware** (`evalkit/hw.py`): evalkit's only caller of `nvidia-smi` and the only reader of `/proc/meminfo` and
  `/sys/class/hwmon`. Separate parsers in the runner, the exploration planner, the environment capture and the
  dashboard would each have their own timeouts and failure behaviour. Those differences are the functions'
  contracts (what each raises, what returns None), so a caller still decides what a missing `nvidia-smi` means for
  it, and a readout that changes (a driver that prints another column) is fixed once.
- **The hardware history** (`evalkit/telemetry.py`): Telegraf and VictoriaMetrics record it, as services of their own, so it
  has no gap when evalkit is off and other programs can read it. The dashboard's live readings and a run's own numbers
  (peak VRAM, energy) still come from `hw.py`: a result never depends on a service that may be off.

## Database
SCHEMA.md has the tables and views.

### What counts, and why
Which answers count, the primary grade, pass, n/a and what is still to run are SQL views (`evalkit/views.py`);
`evalkit report`, the dashboard, the runner and the time estimate read them and only format. One definition means
the report, the leaderboard and the runner cannot disagree about a number. SCHEMA.md ("What counts") has the exact
definitions; the reasons:

- Task duration is the geometric mean over a task's reps, then the plain mean over tasks. The reps do the same work, so
  a rep that takes 70 times longer is chance (a loop), and the geometric mean lets it count for less. Tasks differ in
  how much work they are, so a long one keeps its full weight, and the number stays in seconds one would wait. With two
  reps a runaway one is damped, not removed. The run estimate keeps plain means, because it adds up to a total.
- Quality against speed is a curve, not a dot: the score reached when an answer only counts if it finished within x
  (`evalkit/curve.py`). A failure has no fair duration: where it stopped depends on a limit we chose, or on chance, and a mean
  duration counts it all the same, so quick wrong answers make a model look fast. On the curve a failure never adds anything,
  and a slow right answer adds late, which says whether it is worth the wait. A mean also hides where a model is strong: one that
  is behind on both score and mean duration can still lead for someone who waits two minutes. x is how long you wait for any
  answer, not how long a task is.
- A lead of a point says little, so the shared board says who is tied for best (`evalkit/margin.py`). Two configs are compared task by
  task, because tasks differ far more in difficulty than models do on one task. The 95% margin of the difference is t(N - K) × s ×
  √(sum of the squared weights), for N tasks in K categories, with s the spread of the differences within categories, pooled. In a simulation
  without a true difference the pooled margin held 0 in 90% of the cases, a bootstrap over tasks in 83%, and a spread per category
  (Welch) in 92% but twice as wide, because a category can have only 2 tasks. All are a little too narrow, so the pages say
  "about". Tied means that no difference was shown, not that there is none. A config with answers missing gets no verdict and is not
  the best, or a run in progress would change what is said of all others.
- A model variant has one main entry, on the shared board and on each suite's, picked by one rule for all (`preferred` plays no part): the highest score, or the fastest config within 1 point of it. Which effort
  a maker chose as the default plays no part, and effort names are not lined up between models: duration is the shared scale. Every
  line is one real config; a line of the best score of any effort would be of a config nobody can load. Taking the highest favours
  variants with more efforts, by about 1 point between two equally good ones.
- Which effort suits which tasks cannot be read from the curves: at one x, each config has answered other tasks. So tasks are put in
  three equal groups, short, medium and long (`evalkit/task_length.py`), the same for every config. A task's length is its duration
  divided by the config's own median duration, then the median over the configs, so a slow model weighs no more than a fast one. All tasks
  and one config per model variant among those in use decide: ticking models or suites moves no task, and neither does a further effort. A new config can move a
  few at the borders between groups. The groups are not made from the share of models that solve a task, because that would use the
  scores being compared. They are not called easy and hard: length and the share of the score missed have a rank correlation of only 0.6, and
  the long group is mostly agent work and coding. Within a group each task weighs the same; by category, one task could weigh
  as much as seven others.
- In the table of those groups the mark is the fastest config that is tied with the highest score and at most 5 points below it
  (`margin.fastest`). Tied alone is not enough: with 15 to 18 tasks the margin is so wide that it marked configs 9 points
  behind. One task is worth about 6 points there, so the mark never costs a whole task.
- The dashboard's own questions have owners too: which configs belong to a model variant, which configs cannot take a
  suite, the Usage sums and a running run's progress are views (`leaderboard_variant`, `scope_cannot_take`,
  `usage_*`, `run_progress`); the combined board depends on what the person selects, so `evalkit/combined.py`
  computes it from the `benchmark_*` views. The page sends the selection and draws the answer, so a rule never has a
  second copy in a script that could drift from the report. A config's name on the pages is its label, which
  `configs.display_name` decides wherever a config row is made (its first run, `db.upsert_config_version`) and sync
  keeps current; the views take it as stored, from `config.label`, so SQL has no copy of that rule.
- The Results tab reads answers through `evalkit/results.py`, which selects from the same views, so a score there is the
  leaderboard's score. A task is looked up within a suite, because two suites can ask it with different settings.
  Each grader writes its details in its own form, and older grades keep theirs; `graders/explain.py` reads them all
  into one, outside the graders, so that changing how reasons are shown never changes a grader's version.
- Results are append-only, so an answer's state is a column, never an edit of the answer: a rerun that replaces an
  answer points the old row at the new one (`superseded_by`), an answer made under a bug is set aside with a code
  (`invalid_code`), and a failed request keeps `status = error` with its `error_kind`, which the runner sets where
  the request failed (a named exception), not by reading the message afterwards. A harness task that ended on an
  error (a lost server, a timeout, the harness's own error) is an error even when the model had worked: its files
  are what was left when the request failed, not its answer. A server that is up but fails on one request
  (`server_error`) is kept apart from one that is gone (`server_down`): both are run again, but only `server_down`
  answers in a row stop a run. The usual case is llama-server failing to read the model's tool call, which is no
  mark against the model's answer: the server should have kept the model to the tools it was given.
- A reply is read as it is written (`evalkit/stream.py`), so evalkit can end it. It does so for two reasons, the same for
  every model: the reply loops (its last 600 characters repeat one block, and still do 2,000 characters later), or the
  answer takes an hour, for an agent task over all its replies. The loop rule waits those 2,000 characters because a
  wrong cut would cost a good answer and a late one only seconds; replayed on the 4,316 stored answers that finished by
  themselves it cut none. It does not look at tool calls, where a file can rightly repeat itself, and it misses loops
  that change a little each round: the time limit ends those.
- A cut answer is an answer, not an error: it is graded on the text it has, and its duration is the measured one. A
  server that has sent nothing for ten minutes when the hour is up hangs, and that is the error `timeout`, run again.
- No suite caps a graded reply: it ends when the model stops, its context is full, it loops or the hour is up. A cap is
  the benchmark's choice, and it scored 0 what the model only needed longer for; how long that takes is what the user
  feels, and the duration shows it. An agent's turns and total tokens have no limit either. Its context alone would not stop
  it, because its reasoning is not sent back and its history can be shortened: the hour does, and so does repeating itself
  (its last replies made the same round of tool calls five times, a round being up to four replies). Answers from when suites had caps (before schema 22) stay valid when no limit touched
  them: a reply that ended before its cap is the same reply without it, so the cap left the answer key, and agent tasks kept their versions (`tasks/kept_versions.yaml`). Where a limit
  held one rep back, every rep of that task is asked again (`outdated_limit`), since a second chance for the failures alone
  would raise the score.
- How an answer ended is a code (`sample.ended_by`), because the server's `finish_reason` says `length` for a full
  context and for a token limit alike. It is NULL where the numbers do not tell: when a server has a guard of its own
  (Strata ends a reply that repeats one token 256 times and calls it `length`), or refused an agent's next request.
- A schema change that moves data is one transaction with the version written last, and waits for unfinished runs:
  a half-done migration, or a run on older code writing into the new shape, would leave a database neither version
  of the code can read. The codes columns hold (`error_kind`, `ended_by`, `invalid_reason`) are tables, not CHECKs, so they can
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
  step would be a state postpone and cancel would have to know about. The item's log shows what the sync did.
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
- The queue is paused, an item is postponed: two words, because they are two things. `pause` starts nothing new and lets
  the running item finish; `stop` also stops the running item now and puts it back in line at its place, so `resume`
  alone brings back what was there. `postpone` sets one item aside while the queue goes on, until `requeue`. All of them
  keep every answer made. The queue's actions take no id and an item's need one, and neither accepts the other's: with
  one `resume` for both, a forgotten id would start the whole queue on the GPU.
- A pause in the queue is an item of its own (kind `pause`), not a flag on the item before it: it is moved, postponed and
  cancelled like any item, and that item can fail or be cancelled without taking the pause with it. Reaching it does the
  same as `evalkit queue pause`, so there is one state in which nothing starts and one way out of it, `resume`.
- Powering off at a pause needs root when nobody is there to type a password (`evalkit/poweroff.py`). evalkit neither
  stores the password nor needs a sudoers rule, which would let every program of the user power the machine off for
  good. The person gives the password when they add the pause, and root's systemd then waits for one file to
  appear, for one power-off, until the next reboot. No code of this repo runs as root, since the user can write it.
  The dashboard takes the password too, so a power-off can be set from another device. It goes in the body of a POST
  that needs the token, over 127.0.0.1 or the SSH tunnel, to sudo's standard input, with `-k` so that sudo caches
  nothing for the dashboard; no log, error or answer holds it. The page shows text that models wrote, and a script in
  it could read what is typed, so a Content-Security-Policy (`server.POLICY`) lets the browser run only the
  dashboard's own script files and send data nowhere else.
  The worker first stops as always (servers stopped, leases let go) and leaves the queue paused, so nothing is cut
  short and nothing starts by itself after the boot. A run started outside the queue holds it up until that run ends.
- The worker runs only while there is work, and the queue starts it (`runqueue.start_worker`), as gamekit's queue
  worker plays until its queue is empty and exits. A worker that stays up keeps running the code it started on, so
  every merge would need someone to restart it, and a missed restart launches runs with an old command line. So a
  worker is started from the code on disk, and one that is working checks the code between items and runs itself
  again when it changed. It stops in the same write transaction that finds nothing left to start, and an add starts
  a worker after its own write when it finds none, so an item can't be left waiting between the two. It is not a
  systemd service: after a reboot waiting items need `evalkit queue start`, which keeps a reboot from starting a
  model on its own.
- A reader that does not sync uses what each config can take as of the last sync, and says when a sync is due.
- An answer to an older version of a question does not count: the question changed, so the answer may be wrong
  for it. An answer from an older setup of the config keeps counting until a rerun replaces it: the model and the
  question are the same, and dropping it would leave holes in the leaderboard until the rerun has run. The report
  shows how many such answers each row holds (out of date).
- A question a config cannot take (no vision, a prompt larger than its context, a language its model does not support:
  `evalkit/support.py`) is n/a: not asked, not in its score, and not counted against it.
- Every model can try a question in any language, so the language rule needs a source other than the answers: the list the
  model's maker publishes. Deciding it from scores would leave out the failures of weak models. A model without a list is
  asked, and its score stands.
- Leaderboards compare models on the same questions. A score over only what each model can take would favour the models
  that are also asked the easy image questions. So the person picks the capabilities to compare on
  (`support.CAPABILITIES`): on, its questions count and the models that cannot take one of them are left out; off, its
  questions are dropped for every model. No model on a board has an n/a, and task duration and tokens are over the same
  questions too. The defaults are long context on and vision off: most setups take the long documents, many good ones
  take no images. Other languages is on, because good Dutch matters here: a model whose maker does not list Dutch is left
  out of a board with a Dutch question until the person switches it off. A suite whose every question needs a capability keeps it on. The Results tab and `evalkit report`
  describe one config at a time and keep every question it can take.
- A collection counts each (question version, params, rep) once, under its first member suite that asks it, so a
  question two member suites share is not counted twice.

## Open decisions

These still change behaviour that was chosen on purpose. Until one is taken, the current rule stays.

1. **Imported November answers:** leave them counting, or make them ordinary out-of-date versions.
2. **One leaderboard:** the per-collection board, or the combined board. Today both exist.
3. **The GPU lease:** keep expiry and renewal, or treat a holder as alive while its pid is, then PDEATHSIG
   instead of table `model_server`.
4. **The Usage page and machine monitoring:** keep, shrink to "GPU now", or drop.
5. **Content:** retire ceiling and floor tasks, grow writing and knowledge. Each edit makes new task versions.
