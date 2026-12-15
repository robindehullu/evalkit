# evalkit reconnaissance follow-up: proposed changes

This follows [RECON-2026-12-15.md](RECON-2026-12-15.md). That review only listed problems. This document proposes
what to change and records what has already changed. Section and bug numbers (§3, #9) refer to the review.

Status is as of `master` at `499172e`, plus wave 1 on the branch `wave1-integration` (`b4d6178`, worktree
`.claude/worktrees/wave1-integration`), which is **not merged into `master`** (see §8 for why). **✔** means I checked it by running something: the tests, `git status`, a
query. **(read)** means I checked it by reading the source.

---

## 1. Five root causes

Most of the review's findings come from five causes. The changes in §4 each aim at one or two of them.

1. **No single owner for each rule.** Which answers count, scoring, what is still to run, collections and a
   config's context are each written two or three times (§0.1, #8, §7 "different numbers").
2. **Status is stored as free text and overlapping flags.** `sample.error` holds three kinds of text, there are
   four overlapping ideas of whether an answer counts, and code branches on substrings (§0.4, §3).
3. **Versions and identity follow ad-hoc rules.** There are six grader-version formats, a config's identity
   ignores its name, deleted rows stay current, and runs don't record uncommitted code (§3, #9, #10).
4. **State hides in side effects and files.** Migrations run on every connect, syncs run on every command, and
   processes coordinate through JSON files and `pgrep` (§2, §8).
5. **Nothing holds the line.** There were no tests, nothing had to be committed, and the docs are kept by hand
   (§6, §8, §9).

---

## 2. Already done

| Commit | What changed | Review items |
|---|---|---|
| `3e296e4` | Committed everything the running system depended on, including `evalkit/support.py`, the configs and studies the queue runs, and the selftests. The working tree is clean ✔. | §8 H (uncommitted code), §0.7 |
| `638942f` | **Each question exists once.** Suites list task ids under `tasks:`; `select`, `include` and `exclude` are gone. Unknown or repeated ids are errors. | #2 (removed with `exclude`), §5 three ways to compose suites, `select.ids` ignoring unknown ids |
| | `grade: false` makes a suite that only measures (`speed-memory`). The `math.*_copy` tasks and `speed.generate_*` probes are removed; suites list the original questions. | §5 `_copy` tasks, speed tasks reusing prompts |
| | A task whose folder is deleted is retired: none of its versions is current. | #9 (tasks only) |
| | The 14 ported tasks use `answer_format: answer_line`. Labels that named suites are gone. | §5 task.yaml dialects (partly), set labels |
| | The task version hash covers the rendered prompt, not how task.yaml spells it. All 51 tasks kept their versions. | §3 versioning (tasks only) |
| | Lint catches repeated questions, tasks no suite lists, unknown ids, suite names used as labels, and `ANSWER` lines in prompts. | §4 lint gaps (partly), §5 |
| | A pytest suite in `tests/` with temporary databases only: 26 tests pass ✔. `selftest_core_skills` no longer reads the live database. | §9 (started) |
| | `CLAUDE.md`: instructions for agents (see §3 below). README, DESIGN and NAMING follow the new rules. | §6 (partly) |
| `499172e` | **Runs and studies record uncommitted code.** `run` and `explore_run` get `evalkit_dirty` and `evalkit_diff_sha` (`evalkit/code_state.py`), which cover `evalkit/`, `harnesses/`, `servers/`, `pyproject.toml` and `uv.lock` of the checkout the code runs from. A dirty run prints a warning. A `pipeline-check` run on the stub server in a throwaway root recorded `638942f`, dirty 1 and the hash ✔. | §3 wrong code version, §0.7 |
| | **One module for llama-server arguments** (`evalkit/server_args.py`): flag spellings from the build's `--help` (`-c`/`--ctx-size`, `-ctk`/`--cache-type-k`…), and get/has/drop/put. `apply_change`, `support.config_support`, `explore._ctx` and the planner's survey use it. Every existing study gets the same candidates as before ✔. | #4, §2 four argv parsers (partly) |
| | Queue `retry` on a study queues the study again. | #3 |
| | `evalkit ui` no longer passes `-i`; the argv is built in `cli.datasette_argv` and tested by datasette's own `--get`. | #1 |
| | `evalkit explore --dry-run` changes nothing. The survey of a planned study moved behind its own flag, `--survey`, which stops a kept server, runs llama-fit-params and writes nothing. README, DESIGN, SCHEMA and CLAUDE.md follow. | #5 |
| | 20 new tests: 46 pass ✔, `evalkit lint` is clean ✔. | §9 |
| `wave1-integration` (`b4d6178`, not on `master`) | **Answer state in its own columns (4.2).** `sample.status` is `ok \| error`; `error_kind` (lookup table `error_kind`: server_down, timeout, token_limit, request, harness), `error_detail`, `superseded_by` + `superseded_note`, `invalid_code` + `invalid_note`, and a grading state. Errors are classified where they happen, from named exceptions, not from text. Triggers refuse other statuses. | #8 (with 4.1), §0.4, §3 `sample.error` |
| | **One ledger in SQL (4.1).** Views `answer_state`, `fact_answer`, `fact_grade`, `v_primary_grade`, `v_grade_latest`, `to_run` own counts, the primary grade, pass, n/a and "to run". `views.valid_answers` is the one rule for what may be graded. `report.primary_grades`, the dashboard's scoring, `leaf_suites`, `live()`'s copy of "to run" and the second `mean` are gone. `catalog.py` reads context through `support.py`. `views.with_yaml_support` serves readers that don't sync. | §0.1, #7, #8, §2, §7 |
| | **Schema-5 migration** (`db.migrate_answer_state`): one `BEGIN IMMEDIATE` transaction, `schema_version` written last; refuses while a run is `running` (override `EVALKIT_MIGRATE_IGNORE_RUNS`). On a copy of the live database: 1709 answers and 2004 grades kept, 252 replaced answers linked with their notes, 56 invalid (28 seed_reused, 28 sampling_missing), 160 errors → server_down; a failure halfway leaves schema 4 intact; idempotent ✔. Leaderboards, the 255 dry-run pairs and 345 estimates match the old code ✔. Intended changes: usage counts 1549 answers + 160 errors (was 1709), `wall_hours` (was `gpu_hours`), collection task counts, run 147's score NULL. | 4.2 migration |
| | **Typed specs (4.6, part).** `evalkit/specs.py` validates all four kinds of yaml; lint uses it. Studies reject unknown `when:` keys (`SpecError`). `contains` with an empty list is an error (#11). A planned study's estimate counts the options it considers (#6). | #6, #11, §2 planner typos |
| | **Test harness (4.9).** `tests/fake_server.py` answers by task id; golden tests pin report, leaderboard and to-run numbers on a fixture history; unit tests for `split_think`, `harness_row`, explore racing/pick, the queue's items and worker; slow real-run queue tests (`-m slow`). The four `tools/selftest_*.py` are gone. `conftest.py` refuses `data/evalkit.sqlite`, checked with strace ✔. **447 tests pass ✔**, `evalkit lint` clean ✔. | §9 |

---

## 3. Agent instructions

These now live in [CLAUDE.md](CLAUDE.md). Each rule targets a cause, so new work doesn't bring the problems back:

- **One owner per rule.** A table names where each rule lives, and lists today's duplicates so they get merged
  into the owner instead of copied again. (Cause 1)
- **Don't branch on text. One meaning per column.** Use named exceptions and status codes. A new kind of
  information gets its own column or table, not space in an existing column. (Cause 2)
- **Comments describe the code as it is now.** Incident history goes in commit messages. Delete shims for callers
  that no longer exist. (§0.3)
- **Read-only commands and `--dry-run` change nothing. Catch narrowly.** (Cause 4, #5)
- **Safety on a shared machine.** Don't touch servers or the queue without asking. Results are append-only. Check
  `git status` before a run. (Cause 5)
- **Tests and checks.** A bug fix starts with a failing test, and tests never open the live database. Reports
  say what was run and what was only read. (Cause 5)
- **One glossary.** Fixed words for task, answer, config, config version, model variant, suite, collection, run,
  queue item, study, n/a and out of date. (§4)
- **Files.** One-off scripts go in `tools/oneoff/`, docs change in the same commit as the code, one fact goes in
  one place. (§6, §8)

---

## 4. Proposed changes

They are ordered by how many review items each covers. Each lists what it covers and its status.

### 4.1 One canonical answer ledger in SQL

**Status: done on `wave1-integration`** (§2). One duplicate is left: `graders/cc_judge.py` `pending` still checks
`sample.status='ok'` instead of `views.valid_answers` (harmless today). Cause 1.

The views in `evalkit/views.py` become the only definition of:
- **counts**: an answer that is valid, not replaced, and made with the current task and config version;
- **primary grade**, **score** and **passed**;
- **n/a**, from `support.py`'s rules, exposed as a view;
- **to run**: the suite version's tasks × reps, minus answers that count.

`report.py`, `dashboard/server.py`, `runner.run`, `estimate.py` and Datasette all read these views. Python only
formats the results. That deletes `report.primary_grades`, the dashboard's scoring and `leaf_suites`, its copy of
the "to run" rule in `live()`, and the second `mean`.

*Covers:* §0.1, #7 (the `collections` shadowing goes with the dashboard code), #8, the duplicated code in §2, the
N+1 queries, the leaderboard showing other numbers than the report (§7), and the mislabelled Usage numbers (§3).

### 4.2 Make an answer's state explicit

**Status: done on `wave1-integration`** (§2), together with 4.1. `tools/history/invalidate_missing_sampling.py`
still writes `status='invalid'`; it is a history tool and the triggers now refuse it. Cause 2.

| Today | Proposed |
|---|---|
| `sample.status`: `ok \| error \| invalid \| superseded` | `ok \| error` |
| Error kind found by substring (`SERVER_TROUBLE`, `"already listens"`) | `error_kind`: an enum such as `server_down \| timeout \| token_limit \| harness`, plus `error_detail` text |
| "Superseded by sample N" written in `sample.error`; newest found with `NOT EXISTS` | `superseded_by`: a link to the replacing sample |
| Invalid reason written in `sample.error` | `invalid_code` (enum) plus `invalid_note` |
| One `stale` covering two causes | `outdated_task` and `outdated_config` in the view |
| Ungraded answers that can't be told apart | Grading state: `graded \| awaiting_judge \| not_graded` |

A one-time migration moves the 252 "superseded" notes and the 56 invalid reasons into the new columns.

*Covers:* §0.4, the `sample.error` overloading (§3), four overlapping ideas of what counts (§3), the 92 ungraded
answers (§3), and the "out of date" row in §4.

### 4.3 One versioning rule for everything that affects a result

**Status: done for tasks** (rendered-prompt hash, retiring) **and runs** (dirty flag and diff hash, on `recon-fixes`).
Cause 3.

**Rule:** identity = name + hash of exactly the inputs that affect the result. Something deleted on disk is
retired, not left current.

| Thing | Proposed |
|---|---|
| Configs | Identity = name + resolved spec, so two yamls never share a version (#10). A deleted yaml retires its config (#9). |
| Suites | A deleted suite file retires the suite (#9). |
| Graders | Hash each grader's own function and spec, not the whole module. One version format: `<grader>@<hash8>`. |
| Judges | Split `judge` into `judge_api` and `judge_cc`, each hashing only its own prompt. |
| Grade corrections | A `grade_override` table with a reason, instead of `+fix…`/`+r…` suffixes and hand-written `+fixN`. |
| Runs | Record commit + dirty flag + diff hash. **Done** on `recon-fixes` for `run` and `explore_run`. Rows from before have NULL. |
| Imported data | One `provenance` field (`native \| imported:<source>`) instead of four labels. |

*Covers:* #9 (suites and configs), #10, the six grader-version conventions, a comment edit re-versioning four
graders, the Claude Code judge going stale when the API prompt changes, the wrong `evalkit_commit`, and the
imported-data labels (all §3). It also fixes the `+fixN` doc drift (§6).

### 4.4 Explicit lifecycle instead of side effects

**Status: not started.** Cause 4.

- `db.connect()` only opens the database. Read commands open it read-only.
- `evalkit migrate` applies numbered migrations and checks the schema version. It replaces the `SCHEMA` string +
  `NEW_COLUMNS` + `split_config_versions` + the `hash_rules_v2..v4` block.
- `evalkit sync` runs on demand and is cached by file hash. `run` refuses to start if a sync is due, instead of
  syncing silently.
- Task metadata comes from a lightweight index. Prompts and images load only when needed, so `discover()` no
  longer reads every file three times per run.
- `evalkit structured` gets a read-only report mode. Marking answers becomes part of sync.

*Covers:* the hidden side effects and four schema layers (§2), dated migration markers (§2), `discover()` cost
(§2), `SCHEMA_VERSION` never being read (§2), and `con_()` migrating for `lint` and `ui` (§2).

### 4.5 One process owns the GPU

**Status: not started.** Causes 2 and 4.

The queue worker becomes the only process that runs models. Queue items, server leases and heartbeats move into
SQLite tables, replacing `run-queue.json` with its lock, `kept-server.json` and `pgrep` matching.

- Queue items get a `kind`: `suite_run | study`. That removes the fake `suite = "explore"`. #3 (retry on a study)
  is fixed already on `recon-fixes` by reading the existing `kind: explore`.
- `evalkit queue add|list|pause|resume|retry` replaces `python -m evalkit.runqueue`. `evalkit run` submits to the
  queue, or takes a lease when run directly.
- Live status is a lease that hasn't expired, not a `pgrep` match plus a 4-hour rule. A crashed run's lease
  expires, so its row stops being "running".
- `HELD_RC`, the pause rules and the default port are defined once. Today `HELD_RC` is in 3 files and port 5910
  in 3 places (read).
- Pause gets two named actions: "finish the current item, then hold" and "stop the current item now".

*Covers:* #3, the two command-line entry points (§2), Live status guessed from processes (§7), fragile
coordination between processes (§8), and the "hold" row in §4.

### 4.6 Typed specs with one style each

**Status: done for all four kinds of yaml** on `wave1-integration` (§2). Still open: the `golden` split (wave 3),
grader `kind`/`pass_rule` (with 4.3's grader work), and validation at sync time in `tasks.load_folder` and
`explore.load_all` (4.4). Cause 2.

- Write schemas (pydantic or JSON Schema) for config and study yaml. Lint validates all four kinds of file.
- Split `golden` into `answer` (exact) and `reference` (prose for the judge).
- Each grader declares its `kind` (`automatic | judge | human`) and its `pass_rule` in the grader registry, so
  "passed" is defined in one place and `dim_grader` stops using name lists.
- Validate grader specs at sync time, which covers #11 (`contains` with `all: []` divides by zero, still open
  (read)).
- Study schemas reject unknown `when:` keys instead of treating them as "condition does not hold".

*Covers:* #11, the meaning of `golden` (§5), "passed means different things per grader" (§3), `dim_grader`'s name
lists (§3), and the planner swallowing typos (§2).

### 4.7 Site config and one hardware module

**Status: not started.** Cause 1.

- `evalkit/paths.py` is the only place that finds the repo root, honouring `EVALKIT_ROOT`. Today `report.py`,
  `runqueue.py`, `estimate.py` and `dashboard/server.py` still use `__file__` (read, #12).
- `site.toml` holds the machine's values: model and data paths, ports, the llama-swap URL, hwmon names, model list
  files.
- `evalkit/hw.py` is the only caller of `nvidia-smi` (7 places today) and the only reader of `/proc/meminfo` (4
  places).

*Covers:* #12, the machine-specific constants (§2), and the duplicated hardware calls (§0.1).

### 4.8 Dashboard as a thin client

**Status: not started.** Needs 4.1. Causes 1 and 2.

- The API serves rows from the canonical views and uses real HTTP status codes.
- The front end becomes ES modules, one per tab. The Runs tab moves into `index.html`, and the hidden "Run
  history" section and its loader are deleted.
- Leaderboards group and sort by what they show (the model variant), with configs as a drill-down. Suite names
  show their descriptions, not raw slugs.
- One table of labels and units: VRAM in GiB, one date format, "question" vs "answer" used consistently.
- POSTs need a token stored in a local file, not only the `X-Evalkit` header.
- Keyboard-sortable headers, and text alongside colour for status.
- The run preview calls evalkit directly instead of scraping `evalkit run --dry-run` output.
- `/api/queue` caches estimates instead of running `estimate.plan()` for every item on every poll.

*Covers:* all of §7.

### 4.9 Test harness

**Status: done on `wave1-integration`** (447 tests ✔, §2). Every later wave adds its own tests. Cause 5.

What was planned:
- Make `tests/fake_server.py` answer by task id instead of by prompt text.
- Golden tests: a small fixture database → the expected leaderboard and report numbers. These protect 4.1.
- Unit tests for the pure functions the review lists: `score_of`, `split_think`, `harness_row`, `Support.why_not`,
  the explore racing and pick functions, and the rest of the queue state machine. `apply_change` (#4) and queue
  retry (#3) have tests now.
- Move the four `tools/selftest_*.py` scripts into `tests/`.

*Covers:* §9, and keeps 4.1–4.8 from drifting back.

---

## 5. Confirmed bugs from the review

Bugs that fall outside the changes above can be fixed on their own. Each fix starts with a failing test.

| # | Status | Note |
|---|---|---|
| 1 | fixed ✔ | The old argv fails datasette's own check; the new one passes. |
| 2 | fixed | `exclude` no longer exists. |
| 3 | fixed ✔ | `retry` queues a study again; 4.5 still replaces the fake `suite = "explore"`. |
| 4 | fixed ✔ | 5 of 7 new tests failed on the old code. All flag spellings now match. |
| 5 | fixed ✔ | `--dry-run` stops nothing; the survey is `--survey`. The dry run still migrates the database when it opens it (4.4). |
| 6 | fixed on `wave1-integration` ✔ | `estimate_starts` counts the options a planned study considers; it needs the repo root. |
| 7 | fixed on `wave1-integration` (read) | `def collections()` is gone from `dashboard/server.py` with the dashboard's own scoring. |
| 8 | fixed on `wave1-integration` (read) | `catalog.py` takes the context from `support.config_support`. |
| 9 | fixed for tasks | Suites and configs: 4.3. |
| 10 | open | 4.3. |
| 11 | fixed on `wave1-integration` ✔ | Lint rejects a `contains` grader that lists nothing. Grading-time validation comes with 4.4's sync. |
| 12 | open (read) | 4.7. |
| 13–17 | not rechecked | #15 (tools using pre-schema-4 columns): move them to `tools/history/` and mark them as not runnable. |

---

## 6. Order

The work runs in waves of parallel sessions. Each session has its own worktree and branch, and no two sessions in a
wave write the same files. A wave starts from the previous wave's integration branch. §8 records each wave.

| Wave | Sessions (model) | Status |
|---|---|---|
| 1 | 4.2 + 4.1 ledger with #7, #8 (Opus) · 4.9 tests (Sonnet) · 4.6 specs with #6, #11 (Sonnet) | **done**, on `wave1-integration` |
| 2 | 4.4 → 4.3 lifecycle and versioning (Opus) · 4.8 dashboard (Sonnet) | **running**: 4.4 and 4.8 started; 4.3 after 4.4's review |
| 3 | 4.7 paths and hardware (Sonnet) · `golden` → `answer`/`reference`, all 51 task versions unchanged (Opus) | after wave 2 |
| 4 | 4.5 the queue owns the GPU (Opus) | after wave 3 |

## 7. What not to change

- **Keep SQLite and the stdlib HTTP server.** Performance is fine (dashboard under 0.3 s at 1.7k answers). The
  problems come from duplicated rules and implicit state, not from the stack.
- **Keep the database names** (`sample`, `config_version`). The glossary changes the words in the UI and docs, not
  the tables.
- **Don't re-point old answers to other tasks or configs,** even when the prompt was identical. A record that was
  never edited is worth more than the GPU time a rerun costs.

---

## 8. Waves

The way of working (waves, file owners, briefs, review, integration, deploying) is in [WORKING.md](WORKING.md).
Waves collect on an integration branch and reach `master` only when the queue is idle (WORKING.md §7).

### Wave 1 (done, `wave1-integration` at `b4d6178`)

| Session | Branch | Commits | Files it owned |
|---|---|---|---|
| Ledger, 4.2 + 4.1, #7, #8 (Opus) | `claude/ledger-1b2724` | 12 | `evalkit/{catalog,db,estimate,report,runner,structured,support,views,harness}.py`, `dashboard/{server.py,index.html}`, the docs, `tests/test_ledger_*`. By agreement also `graders/__init__.py` and `cli.py` (`all_samples`, `show`) so replaced and set-aside answers are never graded. |
| Tests, 4.9 (Sonnet) | `claude/test-harness-80b00e` | 6 | `tests/` (new files), `tests/fake_server.py`, `tools/selftest_*` (deleted) |
| Specs, 4.6, #6, #11 (Sonnet) | `claude/typed-specs-528491` | 2 | `evalkit/specs.py`, `lint.py`, `configs.py`, `explore.py`, `explore_plan.py`, `graders/deterministic.py`, `NAMING.md`, `tests/test_specs*` |

**Integration** (`766158a`): `runqueue.py` passes the root to `estimate_starts`; tests that assumed the old
`sample.error` column or the text-matched server errors were moved onto the new columns or replaced by the ledger
tests; `tools/agreement.py` reads the views read-only; CLAUDE.md lists the pytest commands instead of the selftests.

**Review.** An independent reviewer ran the migration on copies of the live database and found nine problems, all
fixed in `f960cdd`…`b4d6178` and checked again on a copy ✔:
an old-code run during the migration could corrupt an answer; the migration was not one transaction;
`report --by label` grouped by position; readers that don't sync saw empty n/a and to-run lists; the replacement
notes were dropped; a harness timeout after work had silently become `ok` (restored to error); the error kinds were
frozen in a CHECK; a failed insert could leave `superseded_by` pointing at itself; grading state was set for answers
that may not be graded.

**Left open:** `cc_judge.pending` (4.1 status above); the history tool writing `invalid`; spec validation at sync
time (4.4); broad `except Exception` in `explore.py` and `catalog.sync_configs` (4.4/4.5); `suites.py` repeating
the suite schema (4.4).

### Wave 2 (running, `wave2-integration` from `wave1-integration` at `305a4a7`)

| Session | Branch | Files it owns |
|---|---|---|
| Lifecycle, 4.4 (Opus) | `claude/lifecycle-…` | `evalkit/` except `graders/`, `tests/conftest.py`, existing tests it must adapt, `tests/test_lifecycle_*`, README, DESIGN, SCHEMA, CLAUDE.md (Commands, Safety), `tools/` scripts that call `db.connect` |
| Dashboard, 4.8 (Sonnet) | `claude/dashboard-…` | `dashboard/`, `tests/test_dashboard_*` |

Decided in the briefs: the queue worker runs `evalkit sync` explicitly before each item, while a manual `run` refuses
when a sync is due. The run preview reads the `to_run` view; 4.4 exposes a sync-due function that the orchestrator
wires into the preview at integration. The dashboard's doc changes are applied at integration. 4.3 (versioning,
`evalkit/graders/`, `cc_judge.pending`) starts after 4.4 is reviewed and builds on its migrations.
