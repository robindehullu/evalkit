# evalkit

Benchmarks for local LLMs on your own machine. Tasks, suites, configs and graders are versioned; every result lives
in one SQLite database, `data/evalkit.sqlite`.

evalkit has two steps: **(1)** find the best way to run a model on your machine, **(2)** benchmark that setup and
compare models. Design: [DESIGN.md](DESIGN.md). Tables and views: [SCHEMA.md](SCHEMA.md). Names: [NAMING.md](NAMING.md).
From another device, Claude Code can use evalkit over SSH with the `evalkit` skill ([client/SKILL.md](client/SKILL.md)).

You need Linux, [uv](https://docs.astral.sh/uv/), an NVIDIA GPU with `nvidia-smi`, and at least one engine: llama.cpp's
`llama-server`, vLLM, QEngine, Strata, or any server with an OpenAI-compatible API.

The configs in `configs/` and the study in `explore/` are worked examples, made on one machine with an RTX 3090 (24 GB) and
64 GB of RAM. Their `build:` and `model:` paths (`~/src/…`, `~/models/…`) and tuned settings are that machine's. Copy
one, point it at your own files and tune it (Step 1). Your own can live outside this repo: "Your own configs and studies".
No results come with the repo.

## Quick start

```bash
git clone https://github.com/robindehullu/evalkit.git && cd evalkit
uv sync --extra ui                                     # once
.venv/bin/evalkit migrate                              # once, and after pulling new code
.venv/bin/evalkit sync                                 # after editing tasks, suites, configs or models.yaml
.venv/bin/evalkit list suites
.venv/bin/evalkit queue add -s written-explanations -c <config>
.venv/bin/evalkit queue list
.venv/bin/evalkit dashboard                            # 127.0.0.1, site.toml dashboard port
```

The first sync reports `FileNotFoundError` for each example config whose model you don't have. That is expected: those
configs can't run, and everything else works.

Every real run goes through the queue. `evalkit run … --dry-run` shows how many answers are still to run.

## The database

- **`evalkit migrate`** brings the database to the schema the code needs. Back it up first
  (`sqlite3 data/evalkit.sqlite ".backup data/evalkit-before-<what>-<date>.sqlite"`). It refuses while a process
  holds the GPU. `evalkit migrate --status` changes nothing. Every other command refuses a database that is behind.
  A database older than schema 11 is migrated with an older checkout first (commit `b8ad32e`).
- **`evalkit sync`** reads the repo into the database. It writes nothing when a file is broken. `--force` syncs
  anyway. `evalkit run` refuses to start while a sync is due; the queue always syncs first.
- **After merging new evalkit code** (ask first: the queue may be running): back up the database, `evalkit migrate`,
  `evalkit sync` once, then `evalkit queue start` if `evalkit queue list` says a worker is needed, and restart the
  dashboard. A running worker moves to the new code by itself between items; on new schema code it stops until the
  migration.
- **Reading changes nothing.** `lint`, `list`, `report`, `show`, `judge status`/`export`/`preview`,
  `grade --dry-run`, `run --dry-run`, `explore --report`/`--dry-run`/`--adopt` and the time estimates open the
  database read-only.

### Backups

`evalkit backup` copies what git does not hold, the database and `data/judge`, into one archive on another disk. It is
safe while the queue runs. It reads each archive back before it counts, then keeps the newest of each of the last 14
days, 8 weeks and 12 months that have one and deletes the other `evalkit-<date>-<time>.tar.zst` files. Logs are not in it.

Make a folder on another disk and name it in `site.local.toml`. evalkit never makes that folder itself: when it is missing
(the disk is not mounted), the backup fails.

```toml
[backup]
dir = "/mnt/other-disk/evalkit-backups"
```

To run it daily, and after boot when the machine was off at that time (the service expects the repo in `~/evalkit`; if it is
elsewhere, change its path in the copy):

```bash
cp backup/evalkit-backup.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now evalkit-backup.timer
systemctl --user status evalkit-backup          # how the last one went
```

To restore, pause the queue and stop the dashboard, then unpack an archive in an empty folder:
`tar --zstd -xf evalkit-<date>-<time>.tar.zst`. Move the old `data/evalkit.sqlite` away together with its `-wal` and
`-shm` files, which belong to that file only, put the unpacked one in its place, and run `evalkit migrate --status`.

## The queue

One worker runs the items one at a time (`evalkit run -s SUITE -c CONFIG --sync`, `evalkit explore STUDY`, or
`evalkit parallel TEST`).
Output is in `data/logs/queue-item-<id>.log`. The worker starts itself and stops when it is done.

```bash
.venv/bin/evalkit queue add -s full-benchmark -c <config> [--reps N] [--notes ".."] [--front]
.venv/bin/evalkit queue add -e <study>
.venv/bin/evalkit queue add -p <parallel test>
.venv/bin/evalkit queue add --pause [--after ID] [--poweroff]   # the queue pauses when it gets there
.venv/bin/evalkit queue poweroff ID   # let a pause that waits also power the machine off
.venv/bin/evalkit queue list [--json]
.venv/bin/evalkit queue postpone ID | requeue ID | cancel ID | retry ID | move ID PLACE   # place 1 is next
.venv/bin/evalkit queue pause     # nothing new starts; the running item finishes
.venv/bin/evalkit queue stop      # pause, and stop the running item now; it goes back in line
.venv/bin/evalkit queue resume    # the queue goes on
.venv/bin/evalkit queue start     # after a reboot or a crash
```

**A pause in the queue** makes it stop at a chosen place: at the end, before the waiting items (`--front`) or right after
one item (`--after ID`). It counts as reached when nothing before it waits, also when a run before it failed. What follows it
starts after `evalkit queue resume`. With `--poweroff` the machine then powers off, a minute after the queue reached the
pause (`sudo shutdown -c` stops it). It asks for your sudo password when you add it, not when it powers off, so run it in a
terminal (over SSH: `ssh -t`). The password is good for that one pause and until the next reboot; after one,
`evalkit queue list` says so and `evalkit queue poweroff ID` asks again. After the next boot the queue is still paused:
`evalkit queue resume` continues it.

`pause`, `stop` and `resume` are for the whole queue and take no id. **Postponing** an item sets it aside for later: the
queue skips it until `evalkit queue requeue ID` puts it back in line. Postponing or stopping a running item keeps the
answers made so far, and its next run continues from them.

The members of a collection share one server inside that item. Whoever runs models holds the GPU lease; a run by hand
refuses while someone else holds it. Check `evalkit queue list` and `nvidia-smi` before a run. Details: DESIGN.md, SCHEMA.md "The queue and the GPU".

## The dashboard

`.venv/bin/evalkit dashboard` listens on 127.0.0.1 only. Reach it from another device through an SSH tunnel.
It opens on the Runs tab: what is running now with its progress and answers, the queue, and every earlier run.
Queue buttons need the token in `data/dashboard-token`. To queue a suite, open the Runs tab and
click + on "Up next", or the empty "Now running" or "Up next" itself. Studies are queued with
`evalkit queue add -e`; the Studies tab is for reading. The page draws what evalkit's owners give it.
The line at the bottom of every page shows the hardware: how busy, how full and how warm it is. Point at it for the
details and their history, click it to keep them open, and click again or press Escape to close them.
A grey dashed stretch in a history line is time without readings (the machine or Telegraf was off): it runs
at 0, and for a temperature at room temperature (20 °C).
The octagon button on an item puts a pause right after it. The power button on a pause asks for the sudo password of the
machine evalkit runs on and lets the queue power that machine off there; it is `evalkit queue poweroff ID` without a
terminal.
The trash button on an entry under "Queue problems" takes it off that list, as `evalkit queue cancel ID` does for a
finished item; its log and answers are kept. "Run again" there (`evalkit queue retry ID`) takes a failed item off the
list too.
The Results tab is for reading answers. Select a model, then browse from a collection to its suites and their tasks: each
shows that model variant's score. A task shows the question, what was expected, every model variant's score (click one to switch), and for
each rep the answer and why it got its score: the tests or cases, the value read from the answer, or the judge's note on
every rubric item. A rep without an answer that counts says why: n/a, the request failed, or not run. Replaced and
out-of-date answers are under "Other answers to this task". A place in this tab is a link you can keep, and model and task
names on the Leaderboards and Runs tabs lead to it. A collection lists all its suites directly, also those of a
collection inside it. For an agent task the answer is the project's final files; the tool calls are not stored.
On the Leaderboards tab, "Compare on" picks what the models must be able to take. Filled: its tasks count, and models that
cannot take them are left out. Dashed: its tasks are dropped, and those models are
compared too. It starts with Long context and Other languages on and Vision off. Switch Long context off to compare short-context
models as well, Other languages off to compare the models whose maker lists only English too, or Vision on to compare only
models that read images, on the image tasks too. Every model shown is scored on the
same tasks. A suite only offers the switches its tasks need. The Results tab counts every task a model can take, so
its score of a suite can differ from the leaderboard's. The tab's quality vs speed card shows
score over duration (the next paragraphs are about the board of one suite; "Shared tasks, all suites" is described after them): a line per model variant with the score it reaches (y) when an answer only counts if it finished within x.
The right end of a line is its score. The strip under the chart says who leads where, with a dashed line where that changes:
another takes the lead when it is more than 1 point ahead, and not just for a moment. On the board of one suite, a model with
answers missing gets a line but cannot lead. Point at the chart (or use the arrow keys) to mark a section: the
list then shows every score reached by that duration, with the highest one marked. Click a line or a name to keep that model in colour. Fill in "within" (`90s`, `5m`, `1h`) to add the score reached by then to the list and the table, which
then sorts on it; empty it for no limit. A model with an answer whose duration is unknown (imported) has no line.
Beside the chart is the list of its model variants, best score first, each with its score as a bar. Each entry has a number, and
the colour of its model, so variants of one model share a colour; their lines differ in style. All are the same in chart and list.
The card can also show score against tokens per answer or generation speed, a dot per model variant; a model without that value is in the
list only. The dot is full if the entry is on the Pareto frontier, a ring if not. Point at a dot or a row to find
the other. Both axes fit the models shown (quality need not start at 0).
A pale line on that chart is the Pareto frontier: it runs through the models no other model shown beats on both axes, for
the x axis you picked. Point at it to mark it and dim the rest.
On "Shared tasks, all suites" the list beside the chart has two groups. "Tied for best": the difference from the highest score is
within its margin (about 95%), so these tasks do not show which of them is better. "Behind": it is larger. A higher score can be behind
while a lower one is tied, because the margin depends on how evenly the difference is spread over the tasks. "Not final" are the models with
answers missing: nothing is said of them, and they are never the best. With too few tasks (fewer than 10 more than there are
categories) there are no groups. Point at the chart to see who is tied within that duration.
A model variant is what is loaded (model, size, images), on every board: it has one line and one table row, its main entry, its highest score or a
faster effort within 1 point of that. Answering without thinking is an effort of the same variant ("off"). On the shared board, click a variant to
see its other efforts, in a stronger shade the higher the effort, and how far it is behind; click more variants to compare them: the
strip then says which of all their efforts is highest where. "Clear" ends it. "task duration" in the card's menu shows the same as dots.
"Tasks: all, short, medium, long" above that chart puts the whole board on the tasks that take models about that long; the line beside
it says how many there are, how long they take and of which categories. Within a group every task weighs the same. The table "Which model and effort for
which tasks" has a column per group. It has a row per model variant, each cell its main entry on those tasks, or a row
per effort of the variants you selected. Coloured is the one to use: the fastest that is tied with the highest score of
its column and at most 5 points below it, among the rows shown. "Within" does not change this table. Long is not the same as hard.
A pale bar in the list means the score is not final: some of its answers are out of date, or answers are missing
or not scored yet. The icons after
the name say which of these apply, and what the model cannot take. Two model variants can have the same name: a crossed-out eye marks the setup that takes no images.
Where configs of one variant are listed, each is followed by its effort ("off" without thinking; its config name when two have the same effort). Under the combined
board, click a chip to add a suite or model variant to the comparison or leave it out (a variant brings its configs that have every answer): filled is compared, dashed is left
out. Variants of one model share a row, and so do suites of one collection. Only gaps are written out, under the model:
"9 of 10 graded" when answers are missing or not graded, "8 to grade" for answers that wait for a score. A gap is orange
when it affects the comparison shown, grey when its model or suite is left out. No line means the model has every answer
that counts here.
Until you click a chip, the board shows every suite and the widest fair comparison of models; reload the page to go back
to that. Archived configs are not on this board; a single suite's board can show them.
The score columns are groups of categories: Python is `coding` and `hard_coding`, for example. Point at a heading to see
what is in it, and at a score to see each category's own. The combined score weighs each category the same, not each column.
The dashboard shows no logs. A queue item's log is `data/logs/queue-item-<id>.log`; the Runs tab names it for a run that
failed.

## Step 1: find the best way to run a model

A study (`explore/<name>.yaml`) tunes one model variant. It is not a set of extra configs. Read
`explore/LEARNINGS.md` before writing one.

1. Add the model to `models.yaml` (`context_max`, `modalities`, and `thinking: false` if it has no thinking) and write one `configs/<name>.yaml` per quant and
   engine (`llama-server`, `qengine`, `strata`, `vllm`; keys: the engine's file in `evalkit/engines/`). A study cannot
   change an `external` or `command` config. Strata packs: [docs/strata.md](docs/strata.md). vLLM, which runs Hugging
   Face checkpoints: [docs/vllm.md](docs/vllm.md).
2. Set `settings.context` as high as the model and the GPU allow without losing speed. A reply ends when the context
   is full, so a larger one gives a long answer more room; 65,536 is the minimum for all suites. Find the model's own limit;
   don't copy another config's context. Stop before weights or experts move to system RAM.
3. If the model has reasoning efforts, state in the yaml which one it uses when it is not asked, and which others to run. The
   chat template names those it accepts. Quote "off", which yaml reads as no:

   ```yaml
   effort: high
   efforts: ["off", low, xhigh]   # makes the configs <name>-off, <name>-low and <name>-xhigh
   ```

   Stating them keeps the answers there are. Each effort is queued like any config: `evalkit queue add -s <suite> -c <name>-low`.
4. Write the study and look at its plan:

   ```yaml
   description: "<model>: fastest way to run it here"
   groups:
     llama: {base: <config name>}
   consider: all      # or a list of option names; omit it to measure each group's base as it is
   ```

   Defaults: two rounds (up to six for a comparison that may still hide a gain of 1%), the standard probe, `min_context` the lowest context of the groups' base configs.
   `evalkit explore <name> --survey` shows what fits and which options are worth trying. It stops a leftover
   model server and, on llama.cpp, runs llama-fit-params, so use it while the GPU is free. On QEngine, Strata and
   vLLM it measures only the card, the RAM and the settings.
5. Queue it: `evalkit queue add -e <name>`. Later: `evalkit explore <name> --report`. The pick is the fastest
   trusted candidate still in the race, or within the margin (measured, about 0.5 to 1%; 3% for an engine with little history) the one
   changing the fewest options (DESIGN.md, "Picking a winner"). Quality is `same`, `holds`, `differs` or `not measured`. Only `same` and `holds` can be
   picked, and a `not measured` candidate whose options only move data.
6. `evalkit explore <name> --adopt <group>` prints `key: old → new` and the `preferred:` text. Edit the yaml by
   hand, commit, `evalkit sync`. Writing the pick makes a new config version, so earlier answers go out of date.

When only `settings.context` changed and a study shows the same speed, keep the answers the old context did not touch
(DESIGN.md says which run again). Commit the yaml and sync first, then:

```bash
evalkit keep-answers -c <config> --reason "<the study and its speeds>" --dry-run
evalkit keep-answers -c <config> --reason "<the study and its speeds>"
```

A new engine build keeps the config version and its answers: rebuild in place, or point `build:` at another
checkout. Each run records the build it used. When there is evidence that a build's results are wrong or no longer
representative, set those answers aside and queue the suites again:

```bash
evalkit set-aside -c <config> --build <commit> --reason "<evidence>" --dry-run
evalkit set-aside -c <config> --build <commit> --reason "<evidence>"
```

When something else distorted the speed of some runs (a fault in evalkit, another program on the GPU), name those runs
with `--run <id>`, once for each, in place of `--build`. All answers of these runs are asked again, so their scores can
change too.

A study can compare two builds with `build` in a change.

How studies measure, race and judge quality: DESIGN.md, "Studies". Thresholds live there, once.

## Step 2: benchmark that setup

1. `evalkit lint`, then `evalkit run -s full-benchmark -c <name> --dry-run`. Vision questions are n/a for a text-only
   model.
2. `evalkit queue add -s full-benchmark -c <name>`. Check the first answers in the item log, then VRAM with `nvidia-smi`.
3. Grade answers that wait for a judge (`evalkit judge status`).
4. Read the result: `evalkit report -s full-benchmark --by suite`, or the dashboard leaderboards.

Keep generation `params` identical across suites that ask the same questions so later runs reuse stored answers.

## Several requests at once

Suites and studies send one request at a time. A parallel test (`parallel/<name>.yaml`) measures the speed of
configs with 1, 2, 4 … requests at once. It keeps no replies and reaches no leaderboard.

```bash
.venv/bin/evalkit parallel <name> --dry-run     # what would run
.venv/bin/evalkit queue add -p <name>           # run it
.venv/bin/evalkit parallel <name> --report      # the newest run; --json, --run ID
```

The dashboard's Parallel tab shows the same runs: tokens/s in all and per request at each level, and every number. The
keys of a test and how a number is computed: the top of `evalkit/parallel.py`. The test sets each server up for its
highest level, so the configs need no change.

`settings.parallel` in a config is how many requests its own server takes at once (QEngine, Strata, vLLM; 1 when left
out). Suites don't need it. More than 1 is another setup, so a new config version.

## Adding a task

One folder `tasks/<category>/<subject>/` with a `task.yaml` (names: NAMING.md):

```yaml
id: math.coins_in_a_row
title: ...
labels: [math, combinatorics]
language: nl                 # only when the question is not in English; the codes: LANGUAGES in evalkit/specs.py
answer_format: answer_line   # or python_block, for python_tests; never write out what it adds to the prompt
prompt: ...                  # or prompt_file: prompt.md
conversation:                # optional; the turns before the prompt, user first and assistant last
- {role: user, text: ...}
- {role: assistant, text: ...}
expected: 42                 # what exact compares with; or reference: for the judge
grader: {type: exact}        # exact | value | regex | python_tests | check | harness_cases | judge
harness: {name: web_research, settings: {sites: [shop]}}   # only when a harness runs the task, see "Harnesses"
```

`value` (`kind: number | date | text`) compares what an answer says, not how it is written: `€ 1.299,00` is 1299. Use it where the
model answers in its own words, without an ANSWER line.

`answer_line` ends the prompt with the ANSWER line. `python_block` ends it with the rules for code: one
sentence that covers what the grader refuses (`evalkit/graders/pyrules.py`). In the grader, `allow_names: [open]` and
`allow_imports` are for a task about files, and `forbid_imports` refuses a module the question itself rules out.

Design the question so that an automatic grader can check it, without steering the model. `judge` is for the most
critical questions only, because it does not scale: DESIGN.md, "Choosing a grader".

What makes a task fair, how to test its grader and how to read its first failures: the skill
[`evalkit-tasks`](.claude/skills/evalkit-tasks/SKILL.md).

List the id under `tasks:` in every suite that should ask it. Never copy a task. Then `evalkit lint` and
`evalkit sync`. Changing what the model receives, the answer key or any other file in the folder makes a new task
version; earlier answers count as out of date.

With a `conversation` the model writes the next reply: `prompt` is the user's last message. Turns are plain text, so put
commands and their output in the text. The judge is shown the whole conversation.

## Harnesses

A harness is how a task is run when one request is not enough: what the model can do, for how long, and what is kept.
Each is a folder `harnesses/<name>/`:

| Harness | What the model does | Files in the task folder | Grader |
|---|---|---|---|
| `project_agent` | changes a small Python project with tools: list, read, write, run the visible tests | `project/`, `reference/`, `cases.py` | `harness_cases` |
| `single_program` | writes one program in one reply; hidden tests grade it | `cases.py`, `reference.py` | `harness_cases` |
| `document_recall` | answers questions about one long document | `answers.yaml` | `harness_cases` |
| `web_research` | looks a fact up with a search engine and a page reader, on saved websites | none | `value` |

`harness.yaml` says what it is, lists its settings with their defaults and names the shared code it uses
(`harnesses/shared/`). `harness.py` has `run(chat, folder, prompt, settings)`; the top of `evalkit/harness.py` says what
it returns. A task changes settings under `harness: {name: …, settings: {…}}`. `evalkit lint` refuses a harness or a
setting that does not exist.

Changing a harness makes new versions of the tasks that use it, and of no others. When a change alters neither what the
model receives nor how an answer is graded, and you can show it, list the old and new version hashes with that evidence
in `tasks/kept_versions.yaml`: the answers then stay.

### Saved websites

`web_research` never opens a connection: it searches and shows the pages in `harnesses/web_research/sites/<name>/`, which
the setting `sites` names.

| Site | What it is |
|---|---|
| `shop` | an invented web shop for camping gear, 200 products |
| `town` | the website of an invented Flemish town, in Dutch |
| `manual` | the documentation of an invented message server, with 87 releases |
| `wikipedia` | saved articles about events of late 2026 and articles around them (CC BY-SA 4.0) |

`tools/web_sites/` holds the facts of the invented sites and the list of articles. After an edit there,
`.venv/bin/python tools/web_sites/build.py <site>` writes the pages; that makes new versions of the tasks of that site.

`web-research` holds the four suites on them. It is not in `full-benchmark` yet, so queue it by name.

## Suites, n/a, answer lines

A suite lists tasks, reps and params. A collection lists suites. `evalkit list suites` shows both.
`grade: false` makes a suite that only measures (`speed-memory`); `full-benchmark` leaves it out, so queue it by name.
It also leaves out `censorship-questions`, which measures what a model withholds and not how good it is: queue that by name too, and read it
as DESIGN.md, "Censorship", says.

A question a config cannot take (no vision, prompt larger than its context, a language that the model's maker does not list)
is **n/a**: not asked, not in its score. The maker's list is `languages` in `models.yaml`; a model without one is asked every
language. To add a capability (sound, making images), see the top of `evalkit/support.py`. Readers use the last sync and say when one is due (`evalkit/support.py`).

Tasks whose prompt ends with `ANSWER: <value>` get a llama.cpp grammar on engines that take one (`llama-server`,
`vllm`, `external`). Format and coding tasks are never constrained. Details: `evalkit/structured.py`.

A reply may fill the config's context. A suite sets `max_tokens` only when a short reply is part of the question
(`speed-memory`). The same holds for a task that a harness runs; an agent also has limits on turns and total tokens
(`max_turns` and `max_tokens` in its `harness.yaml`).

An answer may take an hour, an agent task an hour in all. evalkit ends it then, and earlier when a reply keeps repeating
itself, and grades what is there; the Results tab says how each answer ended.

## Grading

`evalkit grade` adds a grade for every valid answer that has none at the current grader version. A task's
`type: judge` is graded in a Claude Code session (`evalkit judge export` / `import`), never with an API key.
A wrong grade is corrected with `evalkit override <answer> --score S [--passed yes|no] --reason "..."`.
A judgement found wrong after import: correct its line in `grades.jsonl` and run
`evalkit judge import <batch> --fix --reason "..."`. `evalkit corrections` lists every correction.

## Hardware history

Two small services record this machine's hardware every second, also when evalkit is not running: Telegraf reads it
(GPU, CPU, memory, temperatures, disks, network) and VictoriaMetrics stores it for a year. The dashboard reads its history
there, and so can anything else. Their files are in `telemetry/`.

To install them, put the binaries of [Telegraf](https://github.com/influxdata/telegraf/releases) and
[VictoriaMetrics](https://github.com/VictoriaMetrics/VictoriaMetrics/releases) (tested: 1.41.0 and 1.159.0) in
`~/.local/bin` as `telegraf` and `victoria-metrics`, then:

```bash
mkdir -p ~/.config/telegraf ~/.config/systemd/user
cp telemetry/telegraf.conf ~/.config/telegraf/
cp telemetry/*.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now victoria-metrics telegraf
loginctl enable-linger          # start them at boot, before anyone logs in
```

Copy the files again and restart the service after you edit one. VictoriaMetrics listens on 127.0.0.1:8428 only and has
no password, so reach it from another device through an SSH tunnel (`ssh -L 8428:127.0.0.1:8428 <machine>`). Its own
graphs are at `http://127.0.0.1:8428/vmui`; a program asks its Prometheus API:

```bash
curl -s http://127.0.0.1:8428/api/v1/query --data-urlencode 'query=max_over_time(gpu_power_w[10m])'
```

## Your own configs and studies

To keep them out of this repo, for example in a private git repo, make a folder with the same layout and name it in
`site.local.toml`:

```toml
[files]
dir = "~/evalkit-private"       # holds configs/ (with archive/), explore/*.yaml and parallel/
```

evalkit then reads configs, studies and parallel tests from there only, and not the examples here. Everything else stays in
this repo, `models.yaml`, `explore/options/` and `explore/text/` too. Moving a file there keeps its config version and its
answers. A folder without `configs/` is an error. `evalkit backup` does not copy the folder: commit it, and push it to a
private remote. A git worktree has no `site.local.toml`, so it reads the examples.

## Site config

`site.toml` holds the defaults for what differs per machine (ports, disks, hwmon chips, the hardware history's address, model hash lists, the CUDA
folder, the backup folder, the folder with your own configs). To change one, write only that key in `site.local.toml` beside it, which git ignores:

```toml
[dashboard]
disks = ["/", "/mnt/models"]
```

Only `evalkit/site_config.py` reads the two files. Hardware readings come from `evalkit/hw.py`. The repo root comes from
`evalkit/paths.py`.
