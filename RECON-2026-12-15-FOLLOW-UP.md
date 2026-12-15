# evalkit reconnaissance follow-up: proposed changes

This follows [RECON-2026-12-15.md](RECON-2026-12-15.md). That review only listed problems. This document proposes
what to change and records what has already changed. Section and bug numbers (§3, #9) refer to the review.

Status is as of commit `638942f`, plus the branch `recon-fixes` (worktree `.claude/worktrees/recon-fixes`), which is
not yet committed or merged into `master`. **✔** means I checked it by running something: the tests, `git status`, a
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
| `recon-fixes` (uncommitted) | **Runs and studies record uncommitted code.** `run` and `explore_run` get `evalkit_dirty` and `evalkit_diff_sha` (`evalkit/code_state.py`), which cover `evalkit/`, `harnesses/`, `servers/`, `pyproject.toml` and `uv.lock` of the checkout the code runs from. A dirty run prints a warning. A `pipeline-check` run on the stub server in a throwaway root recorded `638942f`, dirty 1 and the hash ✔. | §3 wrong code version, §0.7 |
| | **One module for llama-server arguments** (`evalkit/server_args.py`): flag spellings from the build's `--help` (`-c`/`--ctx-size`, `-ctk`/`--cache-type-k`…), and get/has/drop/put. `apply_change`, `support.config_support`, `explore._ctx` and the planner's survey use it. Every existing study gets the same candidates as before ✔. | #4, §2 four argv parsers (partly) |
| | Queue `retry` on a study queues the study again. | #3 |
| | `evalkit ui` no longer passes `-i`; the argv is built in `cli.datasette_argv` and tested by datasette's own `--get`. | #1 |
| | `evalkit explore --dry-run` changes nothing. The survey of a planned study moved behind its own flag, `--survey`, which stops a kept server, runs llama-fit-params and writes nothing. README, DESIGN, SCHEMA and CLAUDE.md follow. | #5 |
| | 20 new tests: 46 pass ✔, `evalkit lint` is clean ✔. | §9 |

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

**Status: not started.** Cause 1.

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

**Status: not started.** Cause 2. This needs 4.1 to land in the same change, because the views read these columns.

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

**Status: done for task and suite yaml.** Config and study yaml remain. Cause 2.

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

**Status: started** (46 tests ✔ on `recon-fixes`). Cause 5.

Still to add:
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
| 1 | fixed on `recon-fixes` ✔ | The old argv fails datasette's own check; the new one passes. |
| 2 | fixed | `exclude` no longer exists. |
| 3 | fixed on `recon-fixes` ✔ | `retry` queues a study again; 4.5 still replaces the fake `suite = "explore"`. |
| 4 | fixed on `recon-fixes` ✔ | 5 of 7 new tests failed on the old code. All flag spellings now match. |
| 5 | fixed on `recon-fixes` ✔ | `--dry-run` stops nothing; the survey is `--survey`. The dry run still migrates the database when it opens it (4.4). |
| 6 | open (read) | `estimate_starts` still uses `len(study.get("consider") or [])`. |
| 7 | open (read) | `import collections` and `def collections()` both still in `dashboard/server.py`. |
| 8 | open | `support.py` reads `-c` through `server_args` now; `catalog.py:78` still reads only `-c` and prefers `info.context`. Merge into `support.py` as part of 4.1. |
| 9 | fixed for tasks | Suites and configs: 4.3. |
| 10 | open | 4.3. |
| 11 | open (read) | 4.6. |
| 12 | open (read) | 4.7. |
| 13–17 | not rechecked | #15 (tools using pre-schema-4 columns): move them to `tools/history/` and mark them as not runnable. |

---

## 6. Order

1. **Small bug fixes** from §5, each with its test. #1, #3, #4 and #5 are done on `recon-fixes`; #6, #7 and #11
   remain. They're cheap and unblock nothing else.
2. **4.2 + 4.1 together:** explicit answer state, then one ledger over it. This is the biggest win, and 4.8 needs it.
3. **4.3** for configs, graders and runs, then **4.4** (migrations), which 4.3's schema changes should be the
   first users of.
4. **4.7**, then **4.5**: the queue needs one place for ports and paths before it owns the GPU.
5. **4.8**: the dashboard on top of the ledger.
6. **4.6** for configs and studies, and **4.9**'s remaining tests, alongside each step.

## 7. What not to change

- **Keep SQLite and the stdlib HTTP server.** Performance is fine (dashboard under 0.3 s at 1.7k answers). The
  problems come from duplicated rules and implicit state, not from the stack.
- **Keep the database names** (`sample`, `config_version`). The glossary changes the words in the UI and docs, not
  the tables.
- **Don't re-point old answers to other tasks or configs,** even when the prompt was identical. A record that was
  never edited is worth more than the GPU time a rerun costs.
