# evalkit: instructions for agents

evalkit benchmarks local LLMs on one machine with a GPU. Tasks, suites, configs and graders are versioned, and every result
lives in one SQLite database, `data/evalkit.sqlite`. Read README.md (how to use it), DESIGN.md (concepts),
SCHEMA.md (tables and views) and NAMING.md (names) before changing behaviour. Split a change
too big for one session into waves of parallel sessions, each in its own worktree, with one owner per file.

## Commands

```bash
.venv/bin/evalkit lint                           # naming and spec checks
.venv/bin/evalkit migrate --status                # schema version and pending steps (changes nothing)
.venv/bin/evalkit backup                          # copy the database to another disk (safe during a run)
.venv/bin/evalkit sync                            # read the repo into the database (when anything changed)
.venv/bin/evalkit run -s <suite> -c <config> --dry-run
.venv/bin/evalkit queue list                      # the queue; every real run goes through it
.venv/bin/python -m pytest -q tests -m 'not slow' # tests (seconds on every core, temporary databases in RAM)
.venv/bin/python -m pytest -q tests -m slow       # the real-run queue tests (~15 s); a separate command, see below
.venv/bin/python -m pytest -q tests/test_x.py -n0 # one file while you work: one process starts faster
```

Query the database read-only: `sqlite3 -readonly data/evalkit.sqlite`, or from Python where the CLI is missing:
`sqlite3.connect("file:data/evalkit.sqlite?mode=ro", uri=True)`, or `db.connect(path, readonly=True)` for the views.

## Safety: the machine is shared with running work

- The queue may be running a model right now. Never start, stop or restart a model server or the queue worker
  without asking. That includes `evalkit explore … --survey`, which stops a leftover server and, on llama.cpp,
  runs llama-fit-params. The worker starts itself: `evalkit queue add`, `requeue`, `retry`, `resume` and `start`
  start a run on the GPU unless the queue is paused, so ask before them as before a run.
- Only `evalkit migrate` changes the schema; every other command refuses a database that is behind. Back up
  `data/evalkit.sqlite` before you run `evalkit migrate`, and ask first: the queue may be running. Until it has run
  on new schema code, the queue's runs and the dashboard's estimates refuse the old database, so say so when you
  land such code. After merging new evalkit code, follow README.md, "The database".
- Results are append-only. Never edit rows by hand or with a one-off script. Corrections go through evalkit
  commands that record what changed and why.
- Before queueing or starting a run, run `git status`. Runs record only `git rev-parse HEAD`, so a run made with
  uncommitted changes is attributed to the wrong code. If `evalkit/`, `dashboard/`, `harnesses/` or the
  configs have uncommitted changes, tell the user before you go on.
- `configs/`, `explore/*.yaml` and `parallel/` in this repo are examples when `site.local.toml` sets `[files] dir`: the
  user's own are in that folder, a private git repo. Write new ones there, commit them there, run `git status` there
  too, and don't copy them into this public repo.
- Code that tracked code imports must never stay untracked. Back up code with git, not with tarballs or copies
  in `data/`.

## One owner per rule

Each rule below has one owner. Extend the owner and call it from elsewhere. Never write a second version of the
rule in the report, the dashboard, the runner or the estimate.

| Rule | Owner |
|---|---|
| Which answers count (valid, newest, out of date), the primary grade, pass and score, n/a answers, what is still to run, task duration, leaderboard numbers | SQL views in `evalkit/views.py` (`fact_answer`, `fact_grade`, `config_task_na`, `to_run`, `leaderboard`); which answers may be graded: `views.valid_answers` |
| Which questions a config can't take (n/a), a config's context | `evalkit/support.py` (`config_support` for the config, `na_sql` for the rule the views use); sync stores vision, context and languages on `config` |
| A grader's kind and pass rule, which grader names a spec type's grades use | `evalkit/graders/__init__.py` (`KIND`, `PASS_RULE`, `GRADES_AS`) |
| Whether a config thinks before it answers | `evalkit/support.py` (`thinks`); how an engine switches it off: its adapter (`Engine.thinks`) |
| What a stored grade's details say (the reasons a person reads) | `evalkit/graders/explain.py` (`explain`) |
| What the Results tab shows: a config's numbers per suite and task, which answer each rep shows, its other answers | `evalkit/results.py` (`tree`, `task`, `answer`) |
| A grader's version, what waits for a grade or the judge | `evalkit/graders/version.py`; `graders.pending`, `graders.judge_waiting` |
| The capabilities a question can need (vision, long context, another language), which ones a leaderboard counts, which models it leaves out for them | `evalkit/support.py` (`CAPABILITIES`, `pick`, `left_out`); in SQL: `views.dropped_sql` |
| Score over duration: which answers count within x, who leads where and when a lead counts | `evalkit/curve.py` (`curve`, `at`, `leads`) |
| How sure a difference between two scores is, who is tied for best (also within a duration), which config is a model variant's main entry, which is the fastest that is good enough | `evalkit/margin.py` (`compare`, `groups`, `pick`, `order`, `fastest`, `board`) |
| Which tasks are short, medium or long, and which configs decide that | `evalkit/task_length.py` (`split`, `deciding`) |
| Which tasks count on the combined board for a set of model variants | `evalkit/combined.py` |
| Why an answer failed | `runner.AnswerError` and its kinds (`db.ERROR_KINDS`), set where the request fails; an error known only as text (old rows, harness records without a watched request): `db.legacy_error_kind` |
| Reading a chat reply as it is written, when a reply is cut (the loop rules, the time limit), how an answer ended (`sample.ended_by`, `db.ENDED_BY`) | `evalkit/stream.py` (`ask`, `loops`, `LoopWatch`, `repeats_calls`, `ended_by`); what a harness record's own words mean: `harness.ENDS` |
| What a harness is: its settings and their defaults, which files a task's version holds of it, how it is loaded | `evalkit/harness.py` (`load`, `settings`, `files`) and `harnesses/<name>/harness.yaml` |
| Which changes of a task's files keep its version and answers | `tasks/kept_versions.yaml`, read by `tasks.kept_versions`; only with evidence that requests and grades are the same |
| Comparing a number, a date or a name however it is written | `evalkit/graders/value.py` |
| The saved websites: their facts (invented ones), their list of articles (Wikipedia), writing the pages | `tools/web_sites/` (`build.py`); never edit `harnesses/web_research/sites/` by hand |
| Suite and collection resolution, the generation params' part of the answer key | `evalkit/suites.py` (`members`, `resolve`, `params_key`) |
| How hard a config makes the model think (`config.effort`) | `evalkit/support.py` (`effort`); the efforts there are, lowest first: `specs.EFFORTS`; the configs a file's `efforts` make, and which suites they can't run: `evalkit/configs.py` (`with_efforts`, `check_suite_effort`) |
| What a config yaml resolves to, what is part of its identity | `evalkit/configs.py` (`resolve`), `db.setup_hash` |
| What a setup puts on every chat request of a task (its sampling and `request_extra`) | `evalkit/configs.py` (`request_fields`) |
| Which version a setup's hash stands for | `db.version_for` |
| Which answers a config keeps when only its context changed | `views.kept_sql` (what the old context touched runs again), `db.keep_answers` (which versions, on what evidence) |
| Everything that differs between engines (keys, command line, files, build, readiness, abilities) | the engine's adapter in `evalkit/engines/`; other code asks it and never compares engine names |
| The size of vLLM's KV cache (which architectures are computed, which must state `settings.kv_size`) | `evalkit/engines/vllm.py` (`kv_cost`, `kv_bytes`) |
| Spellings of llama.cpp flags | `evalkit/server_args.py` |
| Whether a process on the GPU is a model server | `runner.foreign_vram` (by process group, from table `model_server`) |
| How a program that holds a model on the GPU without being a server (a scoring program) is run and recorded in `model_server`, so it is stopped when evalkit dies | `runner.gpu_process` |
| The text a setup is scored on, its token ids, the score (mean -log p, capped), comparing two scores (difference, 95% margin from blocks, which scores compare: same text hash and same token ids, KL, changed predictions); what the numbers mean for a study (same, holds, differs, not measured) | `evalkit/scoring.py` (`load`, `score`, `compare`, `kl`); the verdict: `explore.judge`; how an engine reads the text: its adapter (`Engine.scores`) |
| Speed with several requests at once: how a request is timed, a level's numbers, how a config's test ended | `evalkit/parallel.py` (`level_numbers`, `summary`, `OUTCOMES`); setting a config up for n requests, how many its server takes: its adapter (`Engine.for_parallel`, `Engine.served_parallel`) |
| Powering the machine off: how the right is given, whether it still stands, using it | `evalkit/poweroff.py` (`authorize`, `ready`, `fire`) |
| Names | NAMING.md, checked by `evalkit/lint.py` |
| Where the repo root and the running checkout are | `evalkit/paths.py` (`root()`, `CHECKOUT`, `PACKAGE`) |
| This machine's values (default port and host, dashboard port and disks, hwmon chips, the hardware history's address, model hash lists, the CUDA folder, the backup folder, the folder with the user's configs) | `site.toml` (defaults) and `site.local.toml` (this machine's), read only by `evalkit/site_config.py` |
| Where configs, studies (`explore/*.yaml`) and parallel tests are read from | `evalkit/site_config.py` (`files_root`) |
| How a backup is made and checked, which older ones are kept | `evalkit/backup.py` (`run`, `keep`) |
| Hardware readings (`nvidia-smi`, `/proc/meminfo`, `/sys/class/hwmon`) | `evalkit/hw.py` |
| The history of the hardware readings: which stored metrics it is made of, its time buckets | `evalkit/telemetry.py` (`history`); what is recorded: `telemetry/telegraf.conf` |
| How much two candidates' speeds differ from round to round (in earlier studies on this GPU, and in the study itself), the gain that matters, the most rounds | `evalkit/explore_race.py` (`engine_spread`, `own_spread`, `GAIN`, `MAX_ROUNDS`) |
| Whether one candidate is faster than another in a study, and whether that needs another round | `evalkit/explore.py` (`gain`, `_margin`, `open_pairs`) |
| A study's value for a candidate: the weighted speeds against the reference | `explore.merit` |
| What code a model writes may not do, and how the prompt says it, for `python_tests` and the hard tasks alike | `evalkit/graders/pyrules.py` (`check`, `rules`); a change makes new versions of the coding and the hard tasks |
| Which task.yaml answer key a grader reads (`expected`, `reference`) | `graders.TASK_KEYS` |
| The task categories and their descriptions, the groups the leaderboards show them in, which are kept apart from the skills | `evalkit/catalog.py` (`CATEGORIES`, `CATEGORY_TEXT`, `CATEGORY_GROUPS`, `APART`) |

No known duplicates exist today. Don't add one. When you find a second copy of an owner's rule, move it onto the
owner and delete the copy.

## Code rules

- **Don't branch on text.** Don't make decisions from substrings of error messages, `finish_reason` strings or
  note prefixes. Raise a named exception or use a status code. Error text is for people.
- **One meaning per column.** Don't put a new kind of information into an existing column. `sample.error` is
  already overloaded, so don't add to that. Add a column or table instead, and update SCHEMA.md in the same
  change.
- **Schema changes are idempotent and checked by state, not date.** Check whether the column or table exists.
  Don't add new dated markers.
- **Comments describe the code as it is now.** Incident notes ("2026-12-14: … failed") go in the commit
  message, or in `explore/LEARNINGS.md` when they teach something about running models. Delete shims for callers
  that no longer exist.
- **Read-only commands and `--dry-run` change nothing.** They write no rows, run no migrations and stop no
  processes.
- **Catch narrowly.** Don't turn `except Exception` into data ("failed candidate", "condition does not hold"). A
  bug should crash with a traceback.
- **Machine-specific values** (mount points, ports, hwmon names, model list files)
  belong in `site.local.toml`, which git ignores; `site.toml` holds the general defaults (both read through
  `evalkit/site_config.py`). Don't add another copy of port 5910 or the repo
  root; take the root from `evalkit/paths.py`.
- **One way in.** New commands go under `evalkit` (`evalkit/cli.py`), not into a new `python -m` entry point.
- **The dashboard computes nothing of its own.** `dashboard/server.py` returns what evalkit's owners give it.
  Signal errors with an HTTP status, not `{"error": …}` with 200. The page is `index.html` plus one ES module per
  tab in `dashboard/static/`; change those, never patch the DOM at runtime from another script.

## Tests and checks

- Before you write or change a test, read the skill `evalkit-tests` (`.claude/skills/evalkit-tests/SKILL.md`): what to
  build on, how to wait, how to measure.
- Every bug fix starts with a check that fails. Every change to a rule in the owner table comes with a check.
- Checks never open `data/evalkit.sqlite`. Build a temporary database instead. Use `tests/fake_server.py` for
  model replies.
- Before you say something works, run it. When you report, say what you ran and what you only read, the way the
  recon report marks ✔.
- While you work, run the test files of what you change (`-n0`, or `--lf` for the last failures). "The full pytest"
  before a report or a merge is both commands above, one after the other: `-m 'not slow'`, then `-m slow`. Not
  one command for both, because under the load of every worker a real run can miss its Ctrl-C and the test fails.
- Tests run on every core (pytest-xdist, `addopts` in pyproject.toml), so each test builds its own state: no order
  between tests and no shared files outside `tmp_path`. Start servers with `conftest.serve`, which stops in 10 ms.
  Take the fixture history from `test_fixture.build` or `.synced`: each process makes it once and copies it.

## Data and content

- Changing what the model receives, the answer key or any other file in a task folder makes a new task version, and
  editing a config's setup makes a new config version. Earlier answers then count as out of date and get run again (after a change of context alone, `evalkit keep-answers` can keep most). Say so before you make such an edit.
- Every model keeps its best-scoring and its fastest config in use, so that the leaderboards compare models at their best.
  Before you archive a config, compare it as DESIGN.md, "Config roles", says.
- Trust in a task and its grading comes before keeping answers: fix the cause, also when that makes answers out of date.
- Keep one task.yaml style: `answer_format` plus `expected` for exact, or `reference` for the judge, with the
  grader in `grader:`. Don't write the answer instructions into the prompt.
- Design new tasks for an automatic grader; the judge does not scale, so keep it for the most critical questions. Ask
  for a value that depends on the behaviour under test, without hinting at what is tested. Before you write a task with
  `type: judge`, read DESIGN.md, "Choosing a grader", and tell the user why nothing automatic will do.
- Each question exists once. To use a question in another suite or with other settings, list the existing task in
  that suite. Never copy a task or its prompt into a new task. `evalkit lint` fails on a repeated question.
- Suites list task ids under `tasks:` (no label selection). Labels are topic words and never name a suite. A task
  no suite lists is a lint error.

## Words

Use these words in code, the UI and the docs. Database names stay as they are.

| Say | For | Don't say |
|---|---|---|
| task | one thing asked, with its grader | item, benchmark item |
| answer | one model reply (stored in table `sample`) | sample (in the UI and docs) |
| expected | what an automatic grader compares an answer against (task.yaml `expected`) | golden |
| reference | prose the judge is shown beside the rubric (task.yaml `reference`) | golden |
| config | one `configs/<name>.yaml`: a named way to run a model | setup |
| config version | one exact resolved setup of a config | config (when you mean the version) |
| model variant | a config's name without its effort, and whether it takes images (`configs.variant`) | top config, label (in the UI) |
| effort | how hard a model is asked to think; "off" is without thinking | reasoning level, mode |
| main entry | the config that stands for a model variant on a board (`margin.pick`) | best config, default |
| tied / behind | within the margin of the highest score / further below it | equal, significant |
| short / medium / long task | how long a task takes models, in three equal groups (`task_length.split`) | easy, hard, difficulty |
| suite / collection | a list of tasks / a list of suites | block, family, set |
| run / queue item / study | one suite on one config / an entry in the queue / one exploration (`explore/<name>.yaml`) | exploration run, explore run |
| task duration | how long doing a task once takes, from sending it to the finished answer: the geometric mean over a task's reps, the mean over tasks (`views.reps_duration_sql`) | time per answer, answer duration, s/answer, wall time |
| duration / finished | how long one thing took / when it ended | time, when |
| active time | how long a model has been working on tasks (Usage) | model time, model hours |
| generation speed / prompt speed | tokens per second written / read | decode, prefill (except as study keys), average speed |
| weighted speed / text loss | a study's speed by its `objective` / its mean -log p against the reference | weighted score / score |
| mean | an arithmetic mean | average |
| paused / postponed | a queue that starts nothing until it is resumed / a queue item set aside until it is requeued | on hold, suspended; paused for an item |
| pause (in the queue) | a queue item that pauses the queue when it is reached | hold |
| failed | a request that gave no answer | error |
| n/a | a question this config can't take | not supported, skipped, not asked |
| out of date | made with an older task or config version, or held back by a reply limit that is gone | stale, superseded (unless you mean exactly that state) |

Names follow NAMING.md. History names (`round1`, `r1_`, `smoke`, `quick`, `legacy`) don't go in new code, files or
grader versions.

## Files

- One-off scripts go in `tools/oneoff/<yyyy-mm-dd>-<name>.py`. Nothing imports them. Delete them once they
  have run; git keeps them. Live tools stay directly in `tools/`.
- The repo is public. Keep people's names, user names, host names, addresses and private paths out of tracked files:
  machine values go in `site.local.toml`, and docs say "the machine evalkit runs on" or "the user".
- Plans and reviews are not kept in the repo once they are carried out: what stays true goes in DESIGN.md, `docs/` or
  `explore/LEARNINGS.md`.
- Docs change in the same change as the code. One fact goes in one place: README says how to use it, DESIGN why
  it works this way, SCHEMA the tables, NAMING the names.
- Skills for work in this repo live in `.claude/skills/`, where Claude Code finds them. Don't copy them to
  `~/.claude/skills/`: a copy there wins over the repo's.
- `evalkit-judge` says how to run a batch of judging. `judging/SKILL.md` is a link to it, because `judging/RULES.md` names
  that path. The judging rules are `judging/RULES.md`, read from the repo and hashed into `judge_cc`'s version: edit
  them only to change how answers are judged, because every judgement then counts as out of date.
- `client/SKILL.md` is the source of the `evalkit` skill, which tells Claude on other devices how to use evalkit over
  SSH. It is the one skill that is installed in `~/.claude/skills/evalkit/`, because a client has no checkout. Update it
  when a command it names changes, and copy it to each client after you edit it.
- `evalkit-tasks` holds lessons for writing tasks and graders. Read it before you add or change a task, and add to it when
  an unfair score teaches something new.
- `evalkit-tests` says how to write tests of evalkit that are fast and don't flake. Add to it when a slow or flaky test
  teaches something new.
