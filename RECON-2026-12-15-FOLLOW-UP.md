# evalkit reconnaissance follow-up: proposed changes

This follows [RECON-2026-12-15.md](RECON-2026-12-15.md). That review only listed problems. This document proposes
what to change and records what has already changed. Section and bug numbers (§3, #9) refer to the review.

Status is as of `master` at `499172e`, plus waves 1 and 2 on the branch `wave2-integration` (worktree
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

**Status: done on `wave2b-integration`** (§8, wave 2b) for configs, suites, graders, judges, grade corrections and
imported data; earlier for tasks (rendered-prompt hash, retiring) and runs (dirty flag and diff hash, `recon-fixes`).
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

**Status: done on `wave2-integration`** (§8, wave 2). Left: `runqueue._stop_kept` still catches `Exception` (`harness.py`'s
catch is narrowed on `wave3-integration`); a yaml edited between the queue's sync and the run's start is still possible (seconds); `cli.py` is
still large. Cause 4.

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

**Status: done for all four kinds of yaml** on `wave1-integration` (§2). The `golden` split is done on `wave3-integration` (`expected`/`reference`, §8 wave 3). Still open:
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

**Status: done on `wave3-integration`** (§8, wave 3). Left: `/proc/stat` and `/proc/<pid>/status` readers, and a few
values outside evalkit (datasette's port, `servers/flung_server.py`, the harnesses' defaults). Cause 1.

- `evalkit/paths.py` is the only place that finds the repo root, honouring `EVALKIT_ROOT`. Today `report.py`,
  `runqueue.py`, `estimate.py` and `dashboard/server.py` still use `__file__` (read, #12).
- `site.toml` holds the machine's values: model and data paths, ports, the llama-swap URL, hwmon names, model list
  files.
- `evalkit/hw.py` is the only caller of `nvidia-smi` (7 places today) and the only reader of `/proc/meminfo` (4
  places).

*Covers:* #12, the machine-specific constants (§2), and the duplicated hardware calls (§0.1).

### 4.8 Dashboard as a thin client

**Status: done** (§8, wave 2); the rules the dashboard still computed moved to their owners on `wave2b-integration`
(§8, wave 2b), except the running/stalled rule, which waits for 4.5. Causes 1 and 2.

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
| 5 | fixed ✔ | `--dry-run` stops nothing; the survey is `--survey`. Since wave 2 the dry run opens the database read-only and leaves the file byte-identical ✔. |
| 6 | fixed on `wave1-integration` ✔ | `estimate_starts` counts the options a planned study considers; it needs the repo root. |
| 7 | fixed on `wave1-integration` (read) | `def collections()` is gone from `dashboard/server.py` with the dashboard's own scoring. |
| 8 | fixed on `wave1-integration` (read) | `catalog.py` takes the context from `support.config_support`. |
| 9 | fixed on `wave2b-integration` ✔ | A deleted config yaml or suite file retires it at sync; restoring the file brings it back. |
| 10 | fixed on `wave2b-integration` ✔ | Config identity is name + setup; migration step 6 re-keyed the 28 versions in place. |
| 11 | fixed on `wave1-integration` ✔ | Lint rejects a `contains` grader that lists nothing. Grading-time validation comes with 4.4's sync. |
| 12 | fixed on `wave3-integration` ✔ | `build_request` takes the root from `paths.root()`; the test fails on the old line. |
| 13–17 | not rechecked | #15 done on `wave3-integration`: `tools/port_hard_coding.py` and `tools/merge_imported_2026_12.py` are in `tools/history/`, marked not runnable; `tools/history/invalidate_missing_sampling.py` and `data/peek.py` have the same problem. |

---

## 6. Order

The work runs in waves of parallel sessions. Each session has its own worktree and branch, and no two sessions in a
wave write the same files. A wave starts from the previous wave's integration branch. §8 records each wave.

| Wave | Sessions (model) | Status |
|---|---|---|
| 1 | 4.2 + 4.1 ledger with #7, #8 (Opus) · 4.9 tests (Sonnet) · 4.6 specs with #6, #11 (Sonnet) | **done**, on `wave1-integration` |
| 2 | 4.4 lifecycle (Opus) · 4.8 dashboard (Sonnet) | **done**, deployed to `master` 2026-12-16 |
| 2b | 4.3 configs, suites, provenance (Opus) · 4.3 graders, judges, `grade_override` (Opus) · dashboard rules into `evalkit/views.py` (Sonnet) | **done**, deployed to `master` 2026-12-16 |
| 3 | 4.7 paths and hardware, #15 tools (Sonnet) · `golden` → `expected`/`reference` through the graders, all 57 task versions unchanged (Opus) | **done**, deployed to `master` 2026-12-16 |
| 3b | the variant-name pair onto one owner · Usage shows one judge line (Sonnet planned, ran on Opus) | **done**, deployed to `master` 2026-12-16 |
| 4 | 4.5 the queue owns the GPU: 4a the queue and the lease in SQLite (Opus), then 4b the dashboard reads them (Sonnet) | **4a, 4b and the pause fix in `wave4-integration`** (`92ab976`); ready to deploy (§8) |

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

### Wave 2 (done, `wave2-integration` at `65f79a1`, from `wave1-integration` at `305a4a7`)

| Session | Branch | Commits | Files it owned |
|---|---|---|---|
| Lifecycle, 4.4 (Opus) | `claude/lifecycle-55a3a3` | `382ea7e`, review fixes `28f28c7` | `evalkit/` except `graders/`, `tests/conftest.py`, existing tests it had to adapt, `tests/test_lifecycle_*`, README, DESIGN, SCHEMA, CLAUDE.md (Commands, Safety), `tools/` scripts that call `db.connect` |
| Dashboard, 4.8 (Sonnet) | `claude/dashboard-38c21a` | `810abdd`, `cd9e695`, review fixes `d778b48` | `dashboard/`, `tests/test_dashboard_*` |

**What changed.** `evalkit migrate` applies numbered steps (`evalkit/migrations.py`) and is the only command that
changes the schema; every other command refuses a database that is behind, and `migrate` refuses one that is ahead.
`evalkit sync` (`evalkit/sync.py`) runs on demand, cached by a fingerprint of tasks, suites, configs, models,
harnesses, the files outside the repo that config identities hash, and the sync's own code. `run` refuses while a
sync is due (`sync.SyncDue`); the queue runs every item with `--sync`. Read-only commands open the database
read-only. Tasks load from an index. Stored views count as current when their SQL matches the code. One root rule,
`evalkit/paths.py`, for the CLI, the queue, the estimates and the dashboard. The dashboard serves the views with real
HTTP statuses, needs a token (`data/dashboard-token`) for POSTs, is ES modules per tab, caches the queue's estimates,
shows out-of-date answers, and its run preview reads the `to_run` view plus `sync.due`.

**Decided in the briefs:** the queue syncs before each item, a manual `run` refuses; the dashboard's doc text and
the sync-due wiring were left to integration.

**Integration** (`65f79a1`): `dashboard/paths.py` removed in favour of `evalkit/paths.py`, and `queue_api.check_root`
with it; the preview's `sync_due` is `sync.due(con, root)`, shown in the Runs tab; `live()`'s `stale` keys renamed
`out_of_date` with the golden test; the dashboard tests build their database with `migrations.migrated` +
`sync.run`; README (dashboard), CLAUDE.md (deploy steps, no `queue.js`) and WORKING.md §7 updated. **549 tests
pass (slow ones included) ✔, `evalkit lint` clean ✔.** The Runs tab's sync-due tag was read, not rendered.

**Review.** Two independent reviewers, one per branch.
- Lifecycle, on copies of the live database: old and new code gave identical content in all 23 tables, 13 report
  variants, 28 dry-run pairs and 30 estimates; interrupted migrations leave the earlier version; a second `migrate`
  writes nothing ✔. Found and fixed in `28f28c7`, each with a failing test first: a collection dry run crashed on a
  second new suite version; stored views could be stale behind a `views_hash` marker (now checked by state); a dry
  run of a new config version showed it as reused; wrong messages for missing codes and newer databases; an older
  `migrate` overwrote a newer database's views; two copies of "which version is current" (now `db.set_current`);
  the running-run check outside the write lock; a hanging `--version` crashed the sync; `runqueue` and `estimate`
  took their root from `__file__`.
- Dashboard, against a migrated copy: answer counts and scores match `evalkit report` for all 21 suites ✔. Found and
  fixed in `d778b48`: out-of-date answers were hidden (the two Prelude configs' 60 core-skills answers, made with
  `-c 32768` before the config moved to `65536`); an empty token file turned the check off; negative
  Content-Length; a NUL in a static path gave 500; `OperationalError` treated as busy (now by error code only); the
  dashboard and queue could use different roots; `queue.js` deleted.

**Behaviour changes to know before deploying:** after the merge into `master`, run `evalkit migrate` and
`evalkit sync` once, then restart the queue worker and the dashboard (WORKING.md §7). A worker left running keeps
launching runs without `--sync`, and each fails while a sync is due. A missing database is no longer created by any
command but `migrate`. Suites need a description and a non-empty `tasks:`. `/api/leaderboard` needs `suite`. VRAM is
in GiB on the page. A `--version` that hangs is logged and that config's versions are left as they were.

**Left open:**
- Rules the dashboard still computes, which need owners in `evalkit/views.py`: the combined board's scoring and its
  out-of-date sum (`static/combined.js`), the variant headline config (`static/board.js`), the test-config and
  "can't take this suite" filters, the per-variant sums on Usage, `live()`'s to-run arithmetic and the
  running/stalled rule in `runs()`, and Usage's "Answers" total, which counts replaced and set-aside answers.
- `cc_judge.pending` (4.3); `harness.py:65` and `runqueue._stop_kept` catch `Exception`; `cli.py` is large.

**Deployed** to `master` on 2026-12-16 (fast-forward to `7f2ea60`, queue worker paused, nothing running). Backup
`data/evalkit-before-wave2-20261216.sqlite` (integrity ok). `evalkit migrate` went from schema 4 to 5 (superseded
252, invalid 56, error 160) and a second run found nothing to do ✔; `evalkit sync` ran once, then reported up to
date ✔. Row counts of `sample` (1,736), `grade` (2,031), `run`, `config_version`, `task_version`, `suite_version`,
`config` and `task` match the backup ✔. 549 tests pass on `master` ✔, `evalkit lint` clean ✔, a core-skills dry run
leaves the database byte-identical ✔, `evalkit report -s core-skills` shows the two Prelude configs' 60 out-of-date
answers the review predicted ✔. The judge skill matches `judging/SKILL.md` ✔. Worker and dashboard were not running,
so whatever starts next runs the new code.

### Wave 2b (done, `wave2b-integration`, from `master` at `7f2ea60`)

| Session | Model | Files it owns |
|---|---|---|
| configs: 4.3 configs, suites, provenance, #9, #10 | Opus | `evalkit/{db,configs,catalog,suites,sync,support,runner,estimate,structured,specs,lint,tasks}.py`, `models.yaml`, migration step 6; in `views.py` `dim_config`, `dim_config_version`, `dim_environment`, `answer_state`'s `imported` |
| graders: 4.3 graders, judges, `grade_override`, `cc_judge.pending` | Opus | `evalkit/graders/`, `cli.py`, `judging/`, migration step 7; in `views.py` `dim_grader`, `v_grade_latest`, `v_primary_grade`, `fact_grade`, `kind_sql`, `passed_sql` |
| views: dashboard rules into `views.py` (wave 2 "Left open"), Usage "Answers" bug, `report.primary_grades` | Sonnet | `dashboard/`, `evalkit/report.py`; new views appended to `views.py`, `leaderboard_sql`, `AGGREGATES`, `GROUPS` |

**Decided:** three sessions instead of two. Old grades are **not** carried over to the `<grader>@<hash8>` format: the
deterministic ones get regraded, the 422 Claude Code judgements wait for a re-judge, and `original_grade` and
`human` keep their versions because they can't be remade. Existing config versions are re-keyed in place under the
name + spec identity, so no answer goes out of date from that rule alone. Nobody removes or renames a view column.
No session edits a task or config yaml. The graders session doesn't copy `judging/SKILL.md` to `~/.claude/skills/`;
that happens at deploy.

**Branches.** configs `claude/dazzling-goldwasser-464288` (`73f0dbb`, `877719b`, review fixes `a997f41`); graders
`claude/xenodochial-roentgen-e861e3` (`99c0e52`, `c2309e4`, review fixes `ba8ffc7`, `703bc50`); views
`claude/festive-rubin-77b93f` (`b4f2c50`, review fixes `8a1ec62`).

**Edits outside a session's files, approved during the wave:** graders, `fact_answer.grading` (the judge names);
configs, `explore.py:628` and `migrations.rehash` (`db.setup_hash`, same values), `fact_run`/`fact_answer`
(`imported` from provenance, `provenance` last), `dim_scope_member` (retired suites), and
`tests/test_lifecycle_migrate.py` (one owner for the wave).

**What changed.** Config versions hash name + setup (`db.config_hash`); `db.setup_hash` keeps the setup-only rule for
explore. `evalkit sync` retires a config or suite whose file is gone (`config.retired`, `suite.retired`): a retired
config can't run (a named error), its answers keep their state, and the leaderboards tag it. `config_version.provenance`
(`native | imported:<source>`) replaces the four labels; views keep `imported`, derived from it. Grader versions are
`<grader>@<hash8>` over the grader's own code (`graders/version.py`, which refuses what it can't follow) and spec.
New judgements are `judge_api` or `judge_cc`; `judge_cc` hashes `judging/RULES.md` and its batch templates only, and
old `judge` grades count until re-judged. Corrections are rows of `grade_override` (step 7) with a reason, made by
`evalkit override`, `judge import --fix --reason` and `regrade --reason`; a regrade never writes over a person's
correction; `evalkit corrections --stranded` lists the ones a new grade replaced. `graders.judge_waiting` is the one
rule for what waits for the judge. The dashboard's combined board (`evalkit/combined.py`, `/api/combined`), variant
heads, can't-take and test filters, Usage sums and run progress come from evalkit; Usage's "Answers" counts valid
answers only.

**Review.** One independent reviewer per branch, on copies of the live database, old code against new.
- configs: every table, every view row by row, `evalkit report` for every suite, 23×15 estimates, 8 dry runs and the
  dashboard probe identical ✔. Found: retiring put a config's answers out of date while it stayed on the boards as
  active, a rerun crashed, its n/a data was lost (decided: retired = can't run, answers keep their state); a restore
  with an unreadable yaml; `sync` tracebacks when a deleted file is still referenced; plain `RuntimeError`s. Fixed
  in `a997f41`.
- graders: views, reports and per-answer grades identical before and after the regrade; the 1040 regraded grades
  identical in score, passed and details ✔. Found: `regrade` undid a person's correction; `version.code` hashed
  `repr`s with addresses or skipped helpers; any SKILL.md edit re-versioned every judgement; two "waiting for the
  judge" counts; corrections silently stranded by a new version. Fixed in `ba8ffc7`.
- views: every endpoint identical except the named changes; the combined board matched a fresh port of the old JS in
  110 of 110 selections, run progress the old SQL in 163 of 163 runs ✔. Found: a race between the combined board and
  a suite's board, stale ticks giving a 400 on every refresh, errors swallowed, the variant-name rule copied six
  times. Fixed in `8a1ec62` (the JS read, not run).

**Integration** (`c85423a` merges, `e4890ec`, `9c5de8f`): conflicts in `migrations.py` (both steps kept), `cli.py`
(both named errors caught) and SCHEMA.md; `runner.py` drops `include_judge`; Usage's judge count reads
`graders.judge_waiting`; `scope_summary` leaves out retired suites instead of `combined.listed_suites` checking files;
leaderboard rows carry `retired` and show a tag (test fails without it); fixtures hold `judging/RULES.md`. **676 tests
pass ✔, lint clean ✔.** On a copy of the live database: steps 6 then 7 (7 provenances set, 28 hashes re-keyed, 1
table), a second migrate and sync leave the file unchanged ✔; `evalkit report` for all 23 suites (with and without
`--all-versions`) and 12 dry runs identical to `master` before and after `evalkit grade` ✔; `grade` wrote 1040, a second
0 ✔; `judge status` 14 never judged + 136 out of date ✔; `/api/usage` 150 waiting, 1268 answers ✔. Not run: the pages
in a browser (Chrome not connected).

**To deploy** (WORKING.md §7, with the user's go-ahead, queue idle): back up; merge `wave2b-integration` into
`master`; `evalkit migrate`, `evalkit sync`, `evalkit grade` once; copy `judging/SKILL.md` to
`~/.claude/skills/evalkit-judge/`; restart the worker and the dashboard. Then the 136 out-of-date and 14 new Claude Code
judgements wait for a judging session.

**Left open:** the running/stalled rule in the dashboard's `runs()` (4.5); `live()`'s next-task rows; the variant-name
pair (`configs.display_name`, `views.variant_sql`); Usage lists `judge`, `judge_cc` and `judge_api` grades apart;
`tools/port_hard_coding.py` and `tools/merge_imported_2026_12.py` (#15); `harness.py:65` and `runqueue._stop_kept`
catch `Exception`; `cli.py` is large.

**Deployed** to `master` on 2026-12-16 (fast-forward to `eb4189a`; worker paused, no run open). Backup
`data/evalkit-before-wave2b-20261216.sqlite` (integrity ok). `migrate`: step 6 (3 columns, 7 provenances, 28 hashes
re-keyed), step 7 (1 table); `sync` once; `grade` wrote 1040, a second 0; a second `migrate` and `sync` did nothing ✔.
Against the backup: row counts equal except `grade` (+1040) ✔, the 1,445 primary grades identical in score and passed ✔,
`fact_answer` states identical for all 1,736 answers ✔, no config or suite retired ✔. `judge status`: 14 never judged,
136 out of date ✔. 676 tests pass on `master` ✔, lint clean ✔. The judge skill is installed from `judging/SKILL.md` ✔.
The worker and the dashboard were not running; whatever starts next runs this code. Not checked: the pages in a browser.

### Wave 3 (done, `wave3-integration`, from `master` at `b054485`)

| Session | Model | Files it owns |
|---|---|---|
| paths-hw: 4.7 paths, `site.toml`, `evalkit/hw.py`, #12, #15, `harness.py`'s catch | Sonnet | new `evalkit/hw.py`, the module that reads `site.toml`, `site.toml`; `evalkit/{paths,runner,configs,explore,explore_plan,runqueue,report,estimate,sync,code_state,harness}.py`; in `cli.py` only the root and `HELD_RC`; `dashboard/{server,machine,queue_api}.py`; `tools/` (not `tools/history/` beyond the two moved files); README's new site section, DESIGN.md; new `tests/test_site_*`, `tests/test_hw_*` |
| answer-reference: `golden` → `expected` / `reference` (§4.6, §5 "the meaning of `golden`") | Opus | `evalkit/{tasks,specs,lint,structured,db,migrations,views}.py`, `evalkit/graders/`, `judging/` (templates only, not RULES.md), every `tasks/*/task.yaml`, SCHEMA.md, NAMING.md, CLAUDE.md's task.yaml lines, README's task.yaml section; new `tests/test_answer_reference_*` |

**Decided.** The split goes through to the graders: a grader receives the exact `answer` or the judge's `reference`
by name, not one `golden` argument whose meaning depends on the grader. Grader versions may change; `evalkit grade`
then regrades the automatic grades (no GPU), and Claude Code judgements go out of date only if what the judge is
shown changes, which the session reports. **All 57 task versions stay unchanged**: renaming the key changes neither
what the model receives nor the answer key, so the version hash maps `answer`/`reference` to what it hashes today.
`site.toml` is tracked in git, so a run's HEAD records the machine values it used; config versions and environment
rows stay unchanged (same argv, same captured values). The 2b "Left open" items `configs.display_name` /
`views.variant_sql` and Usage's three judge lines go to wave 3b, because they cross files both wave 3 sessions own.
`runqueue._stop_kept`'s catch waits for 4.5.

**Names.** The answer-reference session chose `expected` over `answer` (approved): in the Words table "answer" is a
model reply (`fact_answer`, `answer_format`, exact's details), so a column `task_version.answer` would mean the opposite.

**Branches.** paths-hw `claude/wave3-paths-hw-182a7e` (`1f3713c`, `7075dea`, `bffc32c`, `44cf53b`, review fix
`df65cb8`); answer-reference `claude/wave3-answer-reference-f6eb02` (`d54f54e`, `ee14f42`: fixtures in four test files
it didn't own, approved after the fact).

**What changed.** `evalkit/paths.py` is the only place that finds the root and the running checkout (the dashboard's
start-up `sys.path` line is the one other `__file__`); #12: `build_request` honours `EVALKIT_ROOT`. A tracked `site.toml`
holds the default port and host, the llama-swap URL (`EVALKIT_LLAMA_SWAP` still replaces it), the dashboard port and
disks, the hwmon chips and the model hash lists; `evalkit/site_config.py` is its only, strict reader (`SiteError`).
`evalkit/hw.py` is the only caller of `nvidia-smi` and reader of `/proc/meminfo` and `/sys/class/hwmon`; source-scan tests
hold all three. `HELD_RC` is `runqueue.HELD_RC`. The sync fingerprint covers site.toml's `[server]` values only;
`code_state.CODE_PATHS` lists site.toml, so a run with an uncommitted edit is dirty. `harness.run`'s `watched` catches
`runner.REQUEST_ERRORS`. task.yaml's `golden` is `expected` (or `expected_script`; exact, numeric) or `reference` (the
judge); `graders.TASK_KEYS` says which grader reads which and `specs.check_task` holds every task to it (exact and
numeric need `expected`, `reference` must be text, `golden` is refused). Step 8 adds `task_version.expected` and
`.reference`, filled from `golden` by what the version's graders read it as (`migrations.GOLDEN_READ_AS`, frozen);
`golden` stays, no longer read, NULL in new versions. The version hash reads the new keys as `golden` (`tasks.HASHED_AS`).
Graders get `expected` / `reference` by name; the judge's unused `reference: true|false` option is gone.

**Review.** One independent reviewer per branch, on copies of the live database, old code against new.
- paths-hw: 15 config versions and the environment identical, a sync on the new code writes no config or environment
  row, 36 dry runs and 20 reports identical, `REQUEST_ERRORS` checked over 18 exception types, nothing new reaches the
  machine from tests ✔. Found: any byte of site.toml (a comment, the dashboard port) made a sync due and failed every
  queued run with SyncDue. Fixed in `df65cb8` (test fails without it).
- answer-reference: all 57 task versions identical; 1040 regraded grades with 0 differences in score or passed;
  `fact_answer`, `fact_grade`, `leaderboard`, `to_run`, `config_task_na` row for row and every report identical; 1596
  request bodies (380 with a grammar) and every judge input byte-identical; step 8 idempotent and recovers from a
  half-run; master's code refuses the schema-8 database for `grade` and `sync` ✔. Found nothing to fix; it named two
  version changes (below).

**Grader and judge versions.** Every automatic grader that took the unused 4th argument has a new version (exact,
check, harness_cases, python_tests, regex), so `evalkit grade` writes 1040 grades, all with the same score and passed.
`judge_cc` and `judge_api` versions change for all 3 judge specs because `judge.inputs`'s code changed; what the judge is
shown is byte-identical. No `judge_cc` or `judge_api` grade exists yet, so nothing goes out of date; anything judged on
`master` before this deploys would.

**Integration** (`9046f6c`, `544822a` merges, no conflicts; the README sections merged on their own): CLAUDE.md owner rows
for `paths.py`, `site.toml`/`site_config.py`, `hw.py` and `graders.TASK_KEYS`; DESIGN.md's two "golden" lines; the
`db.py` schema comment; paths to the moved tools in README, SCHEMA, `models.yaml`, `migrations.py`, a test docstring.
**763 fast and 4 slow tests pass ✔, lint clean ✔.** On a copy of the live database, the merged code: step 8 (2 columns,
17 `expected`, 5 `reference`), `sync` (tasks, models, machine, code changed; 51 tasks current, no new task version), `grade`
1040; a second migrate, sync and grade do nothing ✔. Against master on its own copy: task versions (id, hash, current),
config versions (28), environment (6), answers (1736) equal, grades +1040; `fact_answer`, `leaderboard`, `to_run` and the
reports of all 23 suites identical ✔; `judge status` 14 never judged, 136 out of date ✔. Not run: the pages in a browser.

**To deploy** (WORKING.md §7, with the user's go-ahead, queue idle): back up; merge `wave3-integration` into `master`;
`evalkit migrate` (step 8), `evalkit sync`, `evalkit grade` once; restart the worker and the dashboard. A worker on older
code refuses the schema-8 database. `site.toml` must stay in the checkout: `runner` fails at import without it.

**Left open:** `tasks._hashed_spec` hashes `reference` as itself only beside `expected`, as `golden` beside
`expected_script` (no collision; uneven); `cuda_driver` is always None (driver 620's banner doesn't match the pattern;
fixing it changes environment rows); `test_runqueue_*` stall when two full test runs share the machine; the
`/proc/stat` and `/proc/<pid>/status` readers; datasette's port and `servers/flung_server.py`'s 5910; `runqueue.ROOT` is
read at import, now also when `cli` is imported; `tools/history/invalidate_missing_sampling.py` and `data/peek.py`
(#15). Wave 3b: `configs.display_name` / `views.variant_sql`, Usage's three judge lines.

**Deployed** to `master` on 2026-12-16 (fast-forward to `7fd8763`; worker paused, no run open, no evalkit or llama-server
process). Backup `data/evalkit-before-wave3-20261216.sqlite` (integrity ok). `migrate`: step 8 (2 columns, 17 `expected`,
5 `reference`); `sync` (tasks, models, machine, code changed; 51 tasks current); `grade` wrote 1040; a second `migrate`,
`sync` and `grade` did nothing ✔. Against the backup: row counts equal except `grade` (+1040) ✔, task versions (id, hash,
current, golden) and config versions identical ✔, all 1,736 `fact_answer` rows (state, score, passed) and the
leaderboard identical ✔, no config or suite retired ✔. `judge status`: 14 never judged, 136 out of date ✔. Lint clean ✔.
The worker and the dashboard were not running; whatever starts next runs this code. Not checked: the pages in a browser.

### Wave 3b (done, `claude/wave3b-variant-usage` at `dabbc94`, from `master` at `bec6072`)

One session (planned as Sonnet; it ran on Opus, the model picked when it started). `configs.display_name` is the only
owner of the model variant: `db.upsert_config_version` takes a required `label` and stores it when it makes the config
row (`runner.run` passes `display_name`), so a config's first run shows its variant at once instead of its name until
the next sync; `db.upsert_hashed(con, "config", …)` now raises (its only callers are in `tools/history/`);
`views.variant_sql` is gone and `config_variant` reads `config.label`. `usage_grader` groups by `views.spec_type_sql`,
built from `graders.GRADES_AS`, so `judge`, `judge_cc` and `judge_api` grades are one `judge` line. No schema, task,
config or grader version changes. CLAUDE.md's Known duplicates keeps only the running/stalled rule (4b).

**Checks.** The session: the new checks failed on the old code; 767 fast tests and lint pass; on a copy of the live
database `config_variant` (15), `leaderboard_variant` (175), `usage_variant` (9) and `usage_grader` (7) identical old
against new, and with 7 `judge_cc` + 4 `judge_api` grades added only `usage_grader` changes (422 + 4 + 7 → `judge` 433) ✔.
Review: the diff read, every caller of `upsert_config_version` found (read); 767 fast tests and lint rerun ✔.

**Left open:** step 6 (the config split) makes config rows without a label, which sync fills. A database migrated
through step 6 whose config yaml is gone keeps an empty label: it shows as an empty variant (before: its name), and
such configs share one leaderboard row. No live config has an empty label.

**Deployed** to `master` on 2026-12-16 (fast-forward to `dabbc94`; queue paused with nothing waiting, no worker, no
evalkit or llama-server process, no run or study open). Backup `data/evalkit-before-wave3b-20261216.sqlite` (integrity
ok). `migrate --status`: schema 8, nothing pending. `sync`: code changed, 51 tasks current; a second sync up to date ✔.
Against the backup: `config_variant`, `leaderboard_variant`, `usage_variant`, `usage_grader` and `leaderboard`
identical; row counts of run, sample, grade, config, config_version and task_version equal ✔. Lint clean ✔. Not
checked: the pages in a browser.

### Wave 4 (planned): 4.5 one process owns the GPU

Two sessions in a row, with a review between them (WORKING.md §2, "Size"): 4a changes the engine and keeps the
dashboard working on the old shapes; 4b then moves the dashboard onto the new state. 4a starts from `master` once 3b is
merged (it is, at `dabbc94`): 3b changed `runner.py` and `db.py`, which 4a owns.

| Session | Model | Files it owns |
|---|---|---|
| 4a queue-lease: queue items, the GPU lease and the kept server in SQLite; `evalkit queue …`; #3's `kind` | Opus | `evalkit/{runqueue,runner,explore,cli,db,migrations,estimate}.py`; in `views.py` only `fact_run` and `explore_run`'s view (a live column, below); SCHEMA.md; README's queue sections and Commands; DESIGN.md's queue lines; CLAUDE.md's Commands block and `HELD_RC` line; WORKING.md §7's restart line; `tests/test_runqueue*.py`, `test_queue_runs.py`, `test_lifecycle_root.py`, `test_explore.py`, `conftest.py`'s queue fixtures; new `tests/test_queue_*` |
| 4b dashboard-lease: running/stalled and the queue page from 4a's state | Sonnet | `dashboard/{server,queue_api,machine}.py`, `dashboard/static/{runs_tab,live}.js`; `tests/test_dashboard_http.py`, `test_views_golden.py`'s `run_alive` patch; README's dashboard section; CLAUDE.md's "Known duplicates" paragraph |

**Decided** (approved 2026-12-16).
1. **Tables (migration step 9).** `queue_item` (one row per queue item: `kind` `suite_run | study`, suite or study,
   config, reps, notes, state, its place in line, the stop it was asked for (`pause | cancel`), times, `starts`, `ran_s`,
   `rc`, log path, the stored estimate); `queue_control` (one row: on hold or not); `lease` (one row per resource,
   `gpu` and `worker`: holder pid, what it holds it for (queue item, run, study, survey), acquired, renewed, expires);
   `kept_server` (one row at most: pid, argv, config, log, since). `run` and `explore_run` get `queue_item_id`, which
   replaces the "queue item N" text the worker writes into `--notes` (one meaning per column). The fake
   `suite = "explore"` goes: a study item has `kind = study` and no suite.
2. **The lease is the only "is it running" rule.** The process that runs models (`evalkit run`, `evalkit explore`,
   the survey) holds the `gpu` lease and renews it every few seconds. A lease that is not renewed expires within about
   30 s. Taking it is one conditional write, so two holders can't exist. The worker waits while someone else holds it,
   which replaces `other_runs()`'s `pgrep` and the "two idle polls" rule. A queue item's child takes over the lease
   the worker reserved for it. `fact_run` and the study view get a `live` column (status `running` and the lease
   still held for that run). A crashed run keeps `status = running` in its row, because results are append-only, and
   shows as stalled because nothing renews its lease. `estimate.busy_since` and `migrations.refuse_while_running`
   read the lease, so a crashed run no longer needs `EVALKIT_MIGRATE_IGNORE_RUNS`.
3. **`evalkit run` run directly takes the lease, or refuses** with a named error that names the holder. It doesn't
   wait or queue itself. Queueing stays `evalkit queue add`. (The alternative, `run` submitting to the queue, would
   change every habit and README example for little gain.)
4. **One way in.** `evalkit queue add | list | pause ID | resume ID | cancel ID | retry ID | remove ID | move ID ±1 |
   regroup | clear | hold | stop | release | work | start`. `python -m evalkit.runqueue` goes, and so does its
   `__main__`. The worker's tmux command becomes `evalkit queue work`. The two queue-wide actions are named:
   **hold**: the running item stops at its next clean boundary (between the suites of a collection, between
   candidates of a study) and nothing new starts. **stop**: hold, and pause the running item now (Ctrl-C; its answers
   are kept and resume continues it). `release` ends the hold. `HELD_RC` stays the exit code for "stopped at a
   boundary because of a hold". Children read the hold from `queue_control`, not from `EVALKIT_QUEUE_FILE`, so the
   two copies of `_queue_on_hold` (`cli.py`, `explore.py`) become one function in `runqueue`.
5. **The old file.** Step 9 copies `data/run-queue.json`'s items into `queue_item`, ids kept, so the
   `queue-item-<id>.log` names stay unique and history shows. It refuses if an item is running or the worker's
   heartbeat is fresh. It leaves the file in place, no longer read. `kept-server.json` isn't copied: deploy happens with
   no server kept.
6. **4a keeps the shapes the dashboard reads**, so 4a's full test run, the dashboard tests included, passes without
   touching `dashboard/`: `runqueue.read()` still returns `{items, paused, worker, next_id}` with the item keys
   `runs_tab.js` uses (`id, state, kind, study, suite, config, started, starts, ran_s, notes, pause, cancel, estimate,
   added, reps, paused_at, finished, rc, log`), and `add, remove, move, pause, resume, cancel, retry, clear_finished,
   set_paused, worker_alive, start_worker, server_key, names, _find` keep their signatures. These functions open
   their own write connection, because the dashboard's POST handler passes a read-only one.
7. **Not in wave 4:** datasette's port and `servers/flung_server.py`'s 5910 (machine values, a later small fix);
   `cli.py`'s size; the dashboard's `live()` next-task rows. `data/queue-gapfill.py` (gitignored, imports `runqueue`,
   uses `pgrep`) will stop working, and nobody fixes it.

**Brief 4a (Opus, base `master` at `dabbc94` or later).** Goal: §4.5 and the decisions above, items 1–6; #3 stays fixed. Done
looks like this: no code reads or writes `run-queue.json`, `run-queue.lock` or `kept-server.json`; no `pgrep` decides
anything in `evalkit/`; `evalkit queue …` is the only queue command; a run killed with SIGKILL shows `live = 0` within
the lease's lifetime, and the worker then starts the next item; `runqueue._stop_kept`'s `except Exception` is narrowed.
Files: the 4a row; `dashboard/` belongs to 4b, and 4a leaves it unchanged apart from the item-6 contract. Checks that
fail first: two processes taking the `gpu` lease at once (one wins); an expired lease frees it; a direct `evalkit run`
refuses while a queue item holds the GPU; hold stops a collection between suites and a study between candidates;
stop pauses the running item and its resume reuses its answers; step 9 copies a sample `run-queue.json` (all 7 states,
both kinds), is idempotent, and refuses with a running item; the slow queue tests (`test_queue_runs.py`: kept-server
reuse, pause stops the server) pass on `kept_server`. Ground rules and the report: WORKING.md §4.3–4.4.
Read first: this section, §4.5, §5 #3, the `run`/`explore_run` rows in SCHEMA.md, `evalkit/runqueue.py`'s
docstring.

**Review of 4a.** Three parts, the first two run in parallel as background Opus subagents of the orchestrator.
Each gets the branch, base `master`, this section's decisions (the spec) and WORKING.md §5. Neither gets 4a's report
or the orchestrator's view: they review the code, not its claims.

*Safety for both reviewers*:
- Everything runs in a throwaway root (`EVALKIT_ROOT`), on a backup-API copy of the live database and a copy of
  `data/run-queue.json`. Never the live `data/`.
- Set `EVALKIT_LLAMA_SWAP=http://127.0.0.1:9`. `free_llama_swap` would otherwise unload the machine's real models.
- Model replies come from `tests/fake_server.py` on free ports, never 5910, 5999 or 8080.
- Never `evalkit queue start`: its tmux session `evalkit-queue` is the real worker's. Run `evalkit queue work` as a
  plain background process on the throwaway root.
- Old code is a worktree at the base commit; new code is 4a's worktree. Each is run from its own root
  (`python -c 'import evalkit; print(evalkit.__file__)'`).
- Stop every process you start, by pid.

*Reviewer A, the migration and the data* (old code against new, each on its own copy):
1. **Step 9 on the copy.** Each of the 9 items (ids 55, 61, 56, 57, 62, 58, 63, 59, 60: 6 done, 3 cancelled, 6 suite
   and 3 study) arrives with its id, kind, state, order and every field the JSON has, or the reviewer names a field
   that was dropped and why. The next new item is #64. A second `migrate` changes nothing (file hash).
2. **Refusals.** Step 9 refuses a queue file with a running item, and one whose worker heartbeat is fresh. A
   `running` run row on schema 8 still blocks it unless `EVALKIT_MIGRATE_IGNORE_RUNS` is set. A failure half-way
   (kill the process inside the step) leaves schema 8 intact and a rerun finishes.
3. **Unchanged answers.** Row counts of every pre-existing table are equal. These are identical row for row:
   `fact_answer`, `fact_grade`, `leaderboard`, `leaderboard_variant`, `to_run`, `config_task_na`, `usage_*`.
   `fact_run` and the study view are identical apart from the new `live` column, which must be 0 everywhere. `evalkit report` for all
   23 suites, 12 dry runs, and `estimate.plan` for 23 suites × 15 configs are identical.
4. **The dashboard contract (decision 6).** On the same items, call `queue_api.queue()` (the function, no server) with
   old and new code. Same keys and the same values, apart from timestamps and `worker`. Then exercise every POST action
   through `queue_api.post` with the read-only connection the server passes.
5. **Old code against schema 9.** Old `evalkit run`, `sync` and `grade` refuse. Old `python -m evalkit.runqueue work`
   still starts and launches `evalkit run --sync`, which refuses. Report what a user would see.
6. **Read-only stays read-only.** `evalkit queue list`, `migrate --status`, `run --dry-run` and the dashboard's GET
   handlers leave the database file byte-identical, WAL included.

*Reviewer B, the runtime* (new code, a throwaway root with a fresh database plus the pipeline-check suites, as in
`tests/test_queue_runs.py`):
1. **End to end.** A queued `pipeline-check` item on a `command` stub config. Answers are written,
   `run.queue_item_id` is set, the `gpu` lease is taken and released, and the log is `queue-item-<id>.log`. Two
   items on the same server: the second adopts `kept_server` without a reload. A different server stops it first.
   An idle worker stops it.
2. **Hold, stop, release, pause, resume, cancel, retry.** Hold stops a collection between suites (item back to
   waiting) and a study between candidates (no test runs a study on stub servers today: if one cannot be built, drive `explore._run_stage`'s hold check directly and say so). Release
   continues it. Stop pauses the running item now; resume reuses its answers (no answer asked twice). Retry works on
   a suite item and a study item (#3).
3. **Crashes.**
   - SIGKILL the child: within the lease's lifetime `fact_run.live` drops to 0, the item becomes interrupted, and the
     worker starts the next item.
   - SIGKILL the worker while a child runs: the child keeps the GPU lease, and a new worker waits for it, then
     carries on.
   - SIGKILL with a kept server: the next item cleans up the dead `kept_server` row.
   - Power-loss shape (lease rows left, every process gone): a new worker starts cleanly.
4. **Races.**
   - Two processes take the `gpu` lease at once, 50 times: exactly one wins each time.
   - A direct `evalkit run` while the worker's item holds the GPU refuses with the named error and the holder.
   - A direct run first, then the worker: the worker waits.
5. **SQLite under load.** A run writing answers, the worker and child renewing leases, and a reader polling
   `/api/queue` and `/api/live` every 0.5 s for a few minutes. No `database is locked` escapes, no lease lapses while
   its holder is alive, and the reviewer reports the busy timeout and the renew and expiry intervals it finds.
6. **Tests.** Fast and slow suites pass from the worktree. No test touches tmux, port 8080 or the live `data/`
   (grep plus a run under `strace -f -e trace=connect,openat`, or say why that was skipped).

*The orchestrator* reads the diff for:
- behaviour no decision named;
- `pgrep` or `except Exception` left in `evalkit/`;
- a second copy of a rule (the lease, the hold, `HELD_RC`);
- edits outside the 4a row: only the two approved test files;
- docs (README queue sections, CLAUDE.md Commands, SCHEMA.md's new tables, WORKING.md §7).

Findings go back to the 4a session, which fixes them on its branch, and each fix starts with a test that fails.
Every number that differs between old and new needs a decision or a bug fix behind it.

**4a, first round.**
- Branch `claude/musing-perlman-f569cc`, commits `11b8468` and `4d23dc7` on `e639cca`, not merged.
- The session reports 801 fast tests, 6 slow tests and lint passing.
- Outside its row it edited three test files, each approved before the edit: `test_lifecycle_migrate.py` (the
  unfinished-run test now follows the lease rule), `test_dashboard_http.py` (the two `QFILE`/`LOCK` patches, with the
  constants deleted from `runqueue.py`) and `test_answer_reference_migrate.py` (step 8's entry only).
- Behaviour it changed and named:
  - queue runs record `run.queue_item_id`, and their notes no longer start with "queue item N:" (old rows are not
    backfilled);
  - on schema 9, a `running` row with no live lease no longer blocks `migrate`;
  - removed and cleared items keep their row (`removed_at`);
  - `busy_since` gives no countdown for a run that isn't live;
  - an uncommitted `DELETE` in `explore` that held the write lock while a candidate's server started is fixed.
- The live queue is on hold after the migration, because the file says `paused: true`, so nothing runs until
  `evalkit queue release`.

**Review of 4a, first round (2026-12-17).** Reviewer A and Reviewer B, plus the orchestrator's diff read. The first
Reviewer B was stopped by accident early on and was started again with the same brief.

- **Reviewer A, migration and data ✔.**
  - Step 9 on a copy: all 9 items with every field (study items drop `suite`/`config` by decision 1), in order;
    the hold is kept; the next item is #64.
  - A second migrate leaves the file hash unchanged. SIGKILL inside the step leaves schema 8 intact, and a rerun
    finishes.
  - Refusals: a live running item and a fresh heartbeat refuse; a `running` run row blocks unless
    `EVALKIT_MIGRATE_IGNORE_RUNS` names its id.
  - Old against new: all 26 earlier tables have equal row counts. 44 of 45 views are identical row for row;
    `fact_run` differs only by `live`, 0 on all 163 runs. All 23 reports, 12 dry runs and 345 estimates are
    byte-identical.
  - `queue_api.queue()` and 30 POST actions give identical results on old and new code.
  - Old code refuses schema 9 for `run`, `sync`, `grade` and `migrate`. An old worker, once its hold is released,
    fails its item (the child refuses the schema).
- **Reviewer B, runtime.** Stub servers in throwaway roots; strace showed no connection to 8080, 5910, 5999 or 8002
  and no open under the live `data/`.
  - ✔ End to end in 7 s: the second item adopts the kept server ("no reload"); an idle worker stops it in 0.2 s.
  - ✔ Hold, stop, release, cancel and retry. Hold stops a collection between suites in 2 s, and a real study on a
    stub `llama-server` between candidates (rc 75), and both continue after release. Stop pauses in 0.2 s, and
    resume reuses its answers: each task asked once.
  - ✔ Lease races 50/50 with one winner. A direct run refuses with the holder named, and the worker waits for a
    direct run.
  - Fast suite 801 passed. Slow suite 5 of 6; the hold test failed (finding 1).

Findings, sent to the 4a session to fix on its branch, each with a check that fails first:

| # | Severity | Finding | Found by |
|---|---|---|---|
| 1 | loses answers | `structured.insert_replacing` reads in a SAVEPOINT before it writes, so under WAL its write returns `database is locked` at once instead of waiting. Any queue write during a run (hold, add, pause, a dashboard POST) can crash the run: 2 of 3 items under dashboard-like writes every 2 s, and the slow hold test. Old code, exposed now that the queue writes to the same database. Fix: take the write lock first; check the other read-then-write transactions on the run path. Editing `structured.py` for this was approved. | B |
| 2 | two models at once | A run that lost its lease keeps running: nothing reads `Lease.lost`. A run stopped for 27 s lost the GPU to a second run, and after it continued both answered for 10 s. It must stop at its next boundary, as interrupted. | orchestrator, B confirmed |
| 3 | two models at once | The lease can lapse while its holder is alive: the busy timeout (60 s) exceeds `LEASE_S` (30 s). The worker ignores `renew()`'s result, and an `OperationalError` in it ends the worker and orphans its child. A 40 s write lock from another connection let the lease lapse and a second taker win. Renewals retry on busy (caught by error code, not all `OperationalError`) and never block past expiry. | orchestrator, B confirmed |
| 4 | two models at once | Killing an item's child leaves its model server running, because a server in use has no row. The next item loads a second server, a later one fails with `PortBusy`, and the idle worker never stops it. Existed before; fixed now that the table is there. | B |
| 5 | wrong state | A SIGKILLed child leaves its item `failed` (rc -9), which can't be resumed; the spec says interrupted. | B |
| 6 | wrong state | An orphaned child that finishes (rc 0) after its worker died is marked interrupted by `_reap`; only `run.status` still shows done. | orchestrator, B confirmed |
| 7 | wrong behaviour | After a worker crash `evalkit queue work` exits for up to 30 s ("another worker is running"), and a fresh power-loss state refuses for 25 s; it should wait. Under `queue start` the tmux session just ends. | B |
| 8 | wrong behaviour | Step 9 doesn't check `data/kept-server.json`: a live kept server is left with no row and no lease, and nothing stops it. | A |
| 9 | wrong behaviour | `python -m evalkit.runqueue …` exits 0 and does nothing; old habits and an old dashboard's Start fail without a word. | A |
| 10 | read-only rule | `read()`, `holder()` and `queue list` open write connections. On a WAL left by a crashed writer, `queue list` checkpoints and changes the file's bytes. | A |
| 11 | deploy | An old dashboard or CLI still running after `migrate` writes queue actions to `run-queue.json`, which nothing reads, and they are silently lost. Stop both before `migrate`. | A |
| 12 | nit | A malformed `run-queue.json` crashes step 9 with a traceback (it rolls back correctly) instead of a named error. | A |
| 13 | nit | The hold is read inline in `read()` and `_start_next` beside `on_hold()`. | B |

**Decided during the review:**
- A lease whose holder process no longer exists on this machine is free at once (`os.kill(pid, 0)` on the lease's
  own pid); otherwise a new worker waits instead of exiting. The same rule applies to the `gpu` lease.
- Every model server evalkit starts has a row while it runs, with its holder, not only when it is kept. Whoever
  takes the GPU stops a server whose holder is gone. This changes `kept_server` (decision 1).
- A run, study or survey that loses the lease stops at its next answer or candidate boundary, marked interrupted,
  so its item can be resumed.

**Accepted as they are:**
- Step 9 converts a running item whose process is dead (interrupted, or paused if a pause was asked) instead of
  refusing; the docs say so.
- Old runs keep `queue_item_id` NULL; the "queue item N" notes are not parsed.
- `queue_control.changed_at` is the migration time.
- Unknown keys in the queue file are dropped (none exist).

**4a, second round.** Commit `ff8c12d` fixes the 13 findings, each with a check that fails first. Outside the row
it changed only `structured.py` (`insert_replacing`, approved). Two things changed from the plan: `LEASE_S` is 60 s
(renewed every 5 s, a 2 s busy wait per try), and `kept_server` became `model_server`, one row per server evalkit
starts.

**Re-check of the fixes (2026-12-17).** A background Opus reviewer ran Reviewer B's scripts again, plus new ones,
in throwaway roots. The orchestrator read the diff.
- ✔ Fast suite 833 passed, slow suite 6 passed, lint ok, all from the worktree.
- ✔ Findings 1–10 and 12 fixed, each shown by a run:
  - `load.py` ran twice for 240 s each: 360 of 360 answers, no lock errors. The old `structured.py` fails
    `test_queue_concurrency`.
  - A stopped run that loses its lease exits as `interrupted` with a named `LeaseLost`, and the two runs are never
    both alive.
  - The lease held through a 40 s foreign write lock, on a direct run and on a queue item.
  - A killed child's server is stopped by the next GPU taker, or by the idle worker within 2 s.
  - A SIGKILLed child leaves its item `interrupted`; `live` drops to 0 in 0.6 s, and the next item starts.
  - An orphan that finishes leaves its item `done`. A second worker waits.
  - A live kept server and a malformed queue file make step 9 refuse with a named error.
- Findings 11 and 13 were only read.
- Lease races, 50 trials in each of 4 starting states: exactly one winner every time, or none while a live holder
  has it.
- The orchestrator's diff read: no `pgrep` or `except Exception` in `evalkit/`, one `HELD_RC`, nothing read from
  `run-queue.json` outside step 9, no edits outside the row apart from the approved ones.

Noticed, not blocking, not fixed:
- A foreign write lock longer than 60 s crashes a run, and its lease lapses at the same moment. Nothing measured came
  near that: `sync` held the lock for 0.03 s.
- A run that lost its lease keeps its model server until it reaches its next boundary, so two servers can exist for
  a moment (the decided rule).
- `_finish` doesn't check that the item is still the one this worker started. Only read, and contrived: it needs a
  worker stopped for more than 60 s while a second worker restarts its item.
- A queue item can read `running` with no GPU lease for up to one worker poll.

Merged into `wave4-integration` at `9d23203` (from `master` at `0f79ccd`). The code is identical to the reviewed
branch.

**4b (2026-12-17).** Branch `claude/wave4b-dashboard-lease-5d39d7`, commit `ad154f2` on `9d23203`, not merged. Ran
on Sonnet. No edits outside its row.
- `runs()` takes running or stalled from `fact_run.live`; `explorations()` lists `study_run WHERE live = 1`. The
  `pgrep` and 4-hour rules and `machine.run_alive` / `explore_alive` are gone. `evalkit_processes` is now only a
  display list.
- `/api/queue` has a `gpu` key (from `runqueue.holder` and `describe`). The Runs tab shows it and no longer parses
  `worker.status`.
- New POST actions `hold`, `release` and `stop`. The Runs tab has **Hold queue**, **Release hold** and **Stop now**
  (which asks for confirmation).
- CLAUDE.md now says there are no known duplicates.
- Behaviour it changed and named:
  - `pause` and `resume` over POST need an `id`. Without one they used to mean hold and release; now they get 400.
  - The running item's "Stop for good" button is `cancel-run`, so it doesn't clash with Stop now.
- The orchestrator's checks:
  - ✔ Fast suite 853 passed in the foreground. The session's 7 failures came from running pytest in the background,
    where children ignore SIGINT.
  - ✔ Lint passes.
  - ✔ The diff is read, and no caller of the deleted functions is left.
  - Not checked: `runs_tab.js` hasn't run in a browser (no browser connection, no node).

Merged into `wave4-integration` at `cf7b603`. The tree is identical to `ad154f2`, which passed the fast suite.

**Found after the merge: a pause can hang for 60 s under load (4a's code).**
- Symptom: the slow test `test_a_paused_run_stops_its_server_instead_of_keeping_it` fails now and then. The item is
  still `running` 60 s after `pause`.
  - It failed in 1 of 3 full slow-suite runs on `wave4-integration` while the machine's load average was 8.
  - It failed in 1 of 5 and 1 of 27 runs alone, with 8 and 16 busy CPU processes.
  - It passes when the machine is idle. 4b changed no queue code, so this comes from 4a.
- What the logs show:
  - The child stores its first answer (the test sees it) but never prints `[1/30]`. It hangs between
    `insert_replacing`'s commit and the progress line: the `SELECT` of the sample, then `graders.grade_sample`.
  - Its own GPU lease renewal prints "the database is locked", and so does the worker's renewal. So a connection
    holds the write lock, or waits on it, for about the 60 s busy timeout, and Ctrl-C from `pause` can't stop the
    child in that time.
- Ruled out by reading: `graders._insert` commits, so `grade_sample` leaves no write open.
- The lock holder wasn't caught: the `/proc/locks` snapshots were cut off before the test database's lines.
- On a real model this would stall the queue and could let a lease lapse.
- Repro: run the test with `--basetemp`, under CPU load, in a loop (orchestrator scratchpad `pz/`). The child's log
  is `data/logs/queue-item-1.log` under the basetemp.

**Cause and fix (orchestrator, 2026-12-17), commit `09928ab` on the 4a branch.**
- The cause is a self-deadlock in the child. The test pauses as soon as it sees the first answer, which is when the
  run is grading it. Ctrl-C landed between `graders._insert`'s INSERT and its commit, so the run's connection kept a
  write open. The run then left its `Server` block, before `_run_todo`'s `finally` commits. `Server.__exit__` wrote
  `model_server` through a connection of its own, which waited for that open write until the busy timeout.
- Before schema 9 the server's state was a file, so nothing waited.
- `explore`'s two `Server` blocks had the same exposure (`Probe.store`).
- Fix: `Server(..., con=)` takes the caller's connection, and an error exit rolls back its open write before the
  server's row changes. The runner and both `explore` blocks pass it.
- Outside the 4a row: `tests/test_lifecycle_sync.py`, whose fake `Server` now accepts keywords.
- Checks:
  - ✔ A new test in `test_queue_servers.py` (a grade left uncommitted, then `KeyboardInterrupt`) failed with
    "database is locked" in `Server.__exit__`, and passes now.
  - ✔ The slow pause test passes 40 of 40 runs under the load that failed it in 1 of 5 and 1 of 27 runs before.
  - ✔ Merged into `wave4-integration` at `401488b`: fast suite 854 passed, slow suite 6 passed, lint ok.
- `test_whoever_takes_the_gpu_stops_a_server_whose_holder_is_gone` took 60 s. Its "orphan" was the test's own child,
  which stayed a zombie after SIGTERM, so `_stop_pid` waited its full 60 s. In production the orphan's parent is gone,
  so this was test-only. ✔ Commit `89ebbd2` reaps it from a thread: 0.55 s. Merged as `92ab976`, which is now the
  head of `wave4-integration`.

**Next: deploy** (queue idle, the user's go-ahead), as "To deploy" below says. The follow-up doc is not committed.

**Brief 4b (Sonnet, base `wave4-integration` after 4a is reviewed).** Goal: the dashboard computes nothing about
liveness. `runs()` and `explorations()` read `live` from the views, and the `pgrep` + 4-hour rules and
`machine.run_alive` / `explore_alive` go (`evalkit_processes` stays as a display list). The Runs tab names the two
queue actions, **Hold queue** and **Stop now** (hold + pause the running item), and shows who holds the GPU from the
lease instead of parsing `worker.status`'s "waiting…" prefix. Remove the "running/stalled" duplicate from CLAUDE.md's
Known duplicates. Checks: a run row with an expired lease shows stalled and one with a live lease shows running, with
no process lookup; Stop now calls 4a's `stop`; POST still needs the token. Not changed: `/api/live`'s shape for
`live.js` beyond the liveness field. Ground rules and the report: WORKING.md §4.3–4.4.

**To deploy** (after 4b, queue idle, the user's go-ahead): back up; merge `wave4-integration`; `evalkit migrate`
(step 9); `evalkit sync`; the user starts the worker with `evalkit queue start` (or `evalkit queue work` in tmux
`evalkit-queue`) and restarts the dashboard. A worker on older code can't run against schema 9.
