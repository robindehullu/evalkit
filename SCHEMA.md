# Database schema

One SQLite file, `data/evalkit.sqlite`. Two layers:

1. **Tables** (normalized, the source of truth). Facts are append-only: an answer or grade is never changed,
   a correction is a new row. Dimension tables describe things and are refreshed by `evalkit sync` from the repo:
   `tasks/`, `suites/`, `configs/`, `models.yaml` (a run that is due a sync refuses to start).
2. **Views** for querying: a star schema with one wide fact view per grain and one flat view per dimension.
   `evalkit migrate` and `evalkit sync` store them when the view SQL in the file differs from the code's; every
   connection also gets the code's views as temporary views, so a reader always sees the views of the code it runs.

The schema has a number, `meta.schema_version`. `evalkit migrate` applies the numbered steps in
`evalkit/migrations.py`. A new database gets `db.SCHEMA` from the baseline (schema 11) and then every later step. A database older than schema 11 is migrated with an older checkout first (commit `b8ad32e`).
Other `meta` keys: `sync_inputs` (the fingerprint of the repo files the last sync read, per part).

## Star schema (query these)

```mermaid
erDiagram
    fact_answer }o--|| dim_config : config_id
    fact_answer }o--|| dim_config_version : config_version_id
    dim_config_version }o--|| dim_config : config_id
    fact_answer }o--|| dim_task_version : task_version_id
    fact_answer }o--|| suite_version : suite_version_id
    fact_answer }o--|| environment : environment_id
    fact_answer }o--|| dim_model : model_id
    fact_answer }o--|| fact_run : run_id
    fact_grade }o--|| fact_answer : sample_id
    fact_grade }o--|| dim_grader : "grader, grader_version"
    dim_task_version }o--|| task : task_id
    dim_config }o--o| dim_model : model_id
```

| View | Grain | Holds |
|---|---|---|
| `fact_answer` | one model answer (a sample) | ids of every dimension, `imported` and `provenance` (of its config version), the answer's state and what counts (see [What counts](#what-counts)): `state`, `valid`, `is_newest`, `counts`, `counts_all_versions`, `done`, `outdated_task`, `outdated_config`, `outdated_format` (always 0: answer-format states were deleted), `outdated_limit`, `na` (why it is n/a) and `na_kind`, `grading`; status, `error_kind`, `error_detail`, `superseded_by`, `superseded_note`, `invalid_code`, `invalid_note`; tokens, tok/s, `duration_s` (from sending the task to the finished answer) and `finished_at`, draft acceptance, VRAM/RSS/RAM peaks, CPU %, GPU power avg/peak, GPU energy (J) and J/token, GPU temp peak, GPU util and clock, the primary grade (score, passed, grader), answer text and reasoning, `engine_build` (its run's, as in `fact_run`) |
| `fact_grade` | one grade | sample, grader + version, judge model, score, passed (by the grader's pass rule), details, `is_latest`; score, passed and details with the grade's latest correction applied, `override_id` and `override_reason` naming it (NULL: not corrected) |
| `fact_run` | one run | suite version, config and config version (and how many versions the config has), `engine_build` (the build it used: `run.engine_build`'s commit, else, for runs from before schema 11, its version's build as `dim_config_version` shows it), `imported` and `provenance`, environment, duration, load time, samples (`samples_ok` still valid, `samples_replaced` superseded or invalid, `samples_failed` error), tokens, energy, VRAM peak, mean score of its answers, when its last answer finished; `live`: status running and the GPU lease held for it (a crashed run keeps status running and is not live) |
| `dim_model` | model | family, developer (+ country), architecture, total/active params, context, modalities, license |
| `dim_config` | config (one per `configs/<name>.yaml`) | current version (else its newest), number of versions, display label (the name it is shown with), status (preferred / archived / test / active) and its note, `retired` (its yaml is gone), the current version's model, quant, variant, engine + build, context, and what it can take (`vision`, `support_context`) and `thinking`, from `config` |
| `dim_config_version` | one exact setup of a config (v1, v2 ...) | config, version, is_current, `config_retired`, model, quant, variant, engine + build, `engine_type` (the adapter), context, sampling, argv, `provenance` and `imported` (provenance is not `native`) |
| `dim_task_version` | one version of a question | category, title, prompt, the answer key (`expected`, `reference`, and `golden` as stored before schema 8), grader spec, harness; what it needs (`needs`: a JSON array of capabilities, `support.CAPABILITIES`; `needs_context`: tokens) and `gradable` (a grader that grades) |
| `dim_scope_member` | member of a scope | a scope is a suite (its own only member) or a collection (its member suites, in order); kind, position, suite, its current version. A retired suite is no scope |
| `dim_grader` | grader version | grader kind (automatic, judge, imported: `graders.KIND`), pass rule (`graders.PASS_RULE`) |

The primary grade in `fact_answer` (view `v_primary_grade`) is the first grader in the task's spec that has a grade
(latest version, with its latest correction from `grade_override`); none in a suite that does not grade
(`grade: false`). A spec of type `judge` is graded under the names `judge_cc` and, before that name existed,
`judge`; the newest of them counts (`graders.GRADES_AS`). `v_grade_latest` is the latest grade per answer and
grader name, corrected the same way. `passed` follows the grader's pass rule: `full_score` (score ≥ 1, the
automatic graders) or `verdict` (the stored verdict: the judge, imported original grade).

Views that the report, the dashboard, the runner and the estimate read (each rule is defined only here):

| View | One row per | Holds |
|---|---|---|
| `answer_state` | answer | the state columns of `fact_answer` without the measurements (cheap to join), and the `provenance` of its config version |
| `config_task_na` | config × current question it cannot take | why (`na`: "no vision", "prompt does not fit in its 8k context", "no Dutch") and `na_kind` (the capability it lacks: vision, long_context, language); rule in `support.na_sql` |
| `config_na_kind` | config × kind of question it cannot take | kind and why |
| `suite_version_slot` | suite version × question version × rep | params hash, whether the suite grades |
| `to_run` | suite version × config × slot still to run | the slots of the questions the config can take that have no `done` answer, for configs that are not retired; `outdated_format` when an answer counts but is rerun with the enforced answer format |
| `scope_slot` | scope × slot | each (question version, params, rep) once per scope, under the first member suite that asks it |
| `scope_expected` | scope × config | answers it can give in the scope (`expected`) and its questions |
| `scope_answer` | scope × answer in one of its slots | the scope, the member suite that asks it (`scope_suite`) and every `fact_answer` column |
| `leaderboard`, `leaderboard_task`, `leaderboard_category`, `leaderboard_group` | scope × config (× task / category / category group, `catalog.CATEGORY_GROUPS`) | over the answers that count: answers, graded, score, pass, tok/s, `task_duration_s` (how long doing a task once takes: the geometric mean over a task's reps, then the mean over tasks), `duration_per_solved_s` (that divided by the score), tokens, VRAM, energy, draft acceptance, out of date, imported, `builds` (how many builds of the engine its answers come from); `leaderboard` also `expected` and `retired` (the config's yaml is gone) (`views.leaderboard_sql` gives other groupings: suite, label, all versions; with `off` it drops the questions of the capabilities a leaderboard has switched off). The views themselves count every question a config can take, so check `expected` before you compare two configs |
| `leaderboard_task_mean` | scope × task | the mean over configs of each config's score (how hard the question is) |
| `benchmark_item`, `benchmark_score`, `benchmark_config` | gradable question × params (× config, × suite) | the combined board's input (`evalkit/combined.py` picks the questions and scores them for the models selected): items from every graded suite, each config's mean score and graded reps, `timed` (the duration and score of each of those answers, for `evalkit/curve.py`), and its speed |
| `config_summary` | config | its description over all versions for the combined board: model, developer, quant, status, `variant` (`config.label`), `vision` and `thinking`; `effort`, and `base_variant` (`config_variant.variant`); `imported` only when every version is imported, `has_imported` when any is |
| `scope_summary` | suite or collection, retired ones left out | description, reps, number of questions; a collection's suites in order (`collection`, a JSON array) |
| `leaderboard_variant` | scope × config on its leaderboard | its model variant (`config_variant`): `label` (the variant's name) and `vision`. Which config stands for it is `margin.order`. Test configs have no row |
| `config_variant` | config | its model variant: `variant`, the label of the config whose file made it for a further effort, else its own, and `vision`. Thinking and effort do not split a variant |
| `scope_cannot_take` | scope × config | configs that cannot take any question of the scope (not test or archived configs), with why (its first question's reason) |
| `usage_day`, `usage_total`, `usage_grader`, `usage_config`, `usage_variant`, `usage_model` | day / total / grader / config / model variant / model | the Usage page, test configs (status `test`) left out of all of them. `answers` counts the answers that still count (`fact_answer.valid`: not replaced, set aside or failed); tokens and energy sum every reply a server gave, replaced ones too, because the machine made them; `active_hours` is how long models worked on tasks, failed requests included, but not loading, idling, studies or parallel tests; `usage_grader` counts grades per spec type, so `judge` and `judge_cc` grades are one `judge` line (`graders.GRADES_AS`); `usage_variant` adds up the configs of a model variant and weights their speed by replies (`speed_replies`), archived configs left out; `usage_model` adds up the variants of a model (`usage_variant.model`, from `config_summary`) the same way. What waits for the judge is not a view: the page reads `graders.judge_waiting` |
| `task_mean` | question version × params | how the model variants (`config_variant`) do on a question: `score` (graded answers), `task_duration_s` and `tokens`, each the mean over the variants of the variant's own value over its answers that count; `variants` and `answers` say how many. Archived and test configs are left out |
| `run_answer` | run × answer it shows | what a run shows as its answers: those of its config version that count in its suite version (`kept`, made by earlier runs too) and its own, failed ones too; `run_id` made it, `for_run` shows it |
| `run_todo` | run × slot still to run | the `to_run` view for the run's suite version and config, with `failed` (failed in this run, which does not retry it) and `answered` |
| `run_progress` | run | `total` answers its suite version asks of its config, `to_run` (the runner's count), `done = total - to_run`, `out_of_date`, `reused`, `score` of its kept answers, `last`, when its newest answer finished, and `rep_started_at`, when the rep it is working on started (its previous one ended, or its model had loaded; NULL until then) |

## Tables (normalized)

| Table | What |
|---|---|
| `sample` | every answer: request, raw response, answer, reasoning, timings, resource measurements, `extra` (harness records); `status` ok (the server replied) or error, `error_kind` (server_down, server_error, timeout, token_limit, harness, request: a key of table `error_kind`) and `error_detail` (the message, for people); `ended_by` (how an answer that is no error ended: model, context, token_cap, loop, time_limit, agent_limit, a key of table `ended_by`; NULL: not known) beside `finish_reason` (the server's or the harness's own word); `outdated_limit` (1: asked again because of a limit that is gone, see [What counts](#what-counts)); `reasoning` (for a harness task that of every reply, NULL before schema 21); `superseded_by` (the answer that replaced it) and `superseded_note` (why, as text: the notes of answers replaced before schema 5, such as "superseded by sample 1233: newer version of the config (config id 4 -> 21)"), `invalid_code` (why it is set aside, `invalid_reason`) and `invalid_note`; triggers `sample_status_insert` and `sample_status_update` refuse any status but ok and error |
| `invalid_reason` | the codes an answer can be set aside with, and what each means (`db.INVALID_REASONS`) |
| `error_kind` | the kinds an answer can fail with, and what each means. `evalkit migrate` stores the kinds of `db.ERROR_KINDS`; a writing connection refuses a database that lacks one |
| `ended_by` | the ways an answer can end, and what each means (`db.ENDED_BY`), stored like `error_kind` |
| `grade` | every grade (automatic, judge, imported original): `grader` is the grader name (`exact`, ..., `judge_cc`; `judge` for judgements from before that name), `grader_version` its version (`<grader>@<hash8>`, NAMING.md; older forms on older grades), score, passed, details, and for a judge its model, raw reply, tokens and cost. Unique per answer, grader and version. Never changed: a correction goes into `grade_override` |
| `grade_override` | a correction of one grade (`grade_id`): the corrected `score`, `passed` and `details` (NULL when none were given), the `reason`, who made it (`made_by`: a user name, or `claude-code:<model>` for `judge import --fix`) and when (`created_at`). The views read the latest correction of a grade instead of the grade. Written by `evalkit override` and `evalkit judge import --fix`. Grades corrected before this table have a `+fix…` or `+r…` version suffix |
| `run` | one `evalkit run` of one plain suite (or an import): suite, `suite_version_id`, `collection` (when started through one), config, environment, argv, git commit; `evalkit_dirty` 1 when evalkit's code had uncommitted changes (NULL: not recorded, before 2026-12-15) and `evalkit_diff_sha`, a hash of those changes (`evalkit/code_state.py`); `queue_item_id`, the queue item it ran for (NULL: started by hand, or before schema 9, when the worker wrote "queue item N" into `notes` instead); `engine_build` (JSON: the build that ran, as `configs.resolve` gave it: version lines, commit, dirty; NULL for an engine without one and for runs before schema 11, whose version names their build); `status` stays `running` in the row of a run that crashed: whether it is going is `fact_run.live` |
| `task_version` | a question's full content at one version (all files, prompt, answer key); hash = content without names. A change that `tasks/kept_versions.yaml` declares keeps the row, with the hash and files it was made with. `prompt` is the last user message; the turns before it, when the task has any, are `conversation` in `spec`. The answer key: `expected` (JSON: what an automatic grader compares an answer against, task.yaml `expected`) and `reference` (JSON text: the prose the judge is shown, task.yaml `reference`); NULL when the task has none. `golden` is the one key both were before schema 8, kept as stored and no longer read; versions made since leave it NULL |
| `task`, `category` | the question and its category (current names). Labels live on `task_version.labels` |
| `suite`, `suite_version`, `suite_version_task` | a suite (`kind` suite or collection; `retired` 1 when its file is gone: a suite keeps its current version, a collection loses its members), each exact set of question versions + params it has had, and the link to those questions |
| `suite_member` | the member suites of each collection, in order |
| `config` | one config: its name (the yaml file), its role (`status`, `status_note`), the name it is shown with (`label`; with `vision` and `thinking` it is the model variant), `retired` (1 when its yaml is gone; the last role and label stay), and what it can take (`vision`, `context` in tokens, `languages`: a JSON list of codes, NULL when the maker's list is not known), `thinking` (0 when it answers without thinking), `effort` (off, low, medium, high, xhigh or max; NULL when the yaml does not state it) and `effort_of` (the config whose file made this one with `efforts`; NULL for a file's own). Sync writes a row per yaml and per further effort, so a config exists before its first run. Readers use the last sync and say when one is due |
| `version_kept` | the older config versions whose answers are kept after a change of context alone (`evalkit keep-answers`): `config_version_id`, the hash of the setup they are kept for (`for_hash`), the evidence (`reason`) and when (`kept_at`) |
| `config_version`, `config_version_info` | one exact setup of a config: version number, resolved spec (engine, build, settings, arguments, variables, file hashes by role, sampling; `launch`: the command, paths and port it was first started with, and the files it was started with (`write`, Engine.launch_files: Strata's run config), not part of the hash), hash = `db.config_hash(config name, spec)` (which leaves out the build; the spec keeps the build the version was first stored with, a run has its own), is_current, `provenance` (`native`, or `imported:<source>` for answers imported from elsewhere; not part of the hash); and what it is (model, quant, variant, engine) |
| `model`, `developer` | from `models.yaml` |
| `environment` | hardware/OS/driver snapshot per run |
| `file_hash` | cache of model file sha256s |

Studies (`evalkit/explore.py`) have tables of their own, outside the star schema and the leaderboards:

| Table | One row per | Holds |
|---|---|---|
| `explore_run` | one run of a study (`explore/<name>.yaml`) | study, hash of its candidates, spec (below), rounds, environment, git commit with `evalkit_dirty` and `evalkit_diff_sha` (as in `run`), status (running / done / interrupted / failed), `queue_item_id` (the queue item that started it; a resumed study keeps its row). View `study_run`: every column of `explore_run` and `live` (running, and the GPU lease is held for it, as in `fact_run`) |
| `explore_candidate` | one combination of the study's options in one group | group (`grp`), name, axes, `is_reference`, base config, config hash (`db.setup_hash`) and resolved spec, as in `config_version`; `out_after_round`, `out_code` (`dropped`, `failed`, `same_as`, `beaten_by`, `not_faster`) and `out_reason` (the same fact in words) |
| `explore_measure` | one probe of one candidate in one round | probe (`load`, `first`, `decode:<question>` (the last part of a `speed-memory` task id), `long`, `prefill:<tokens>`, `end`, `abort`, and the quality probes below), status/error, `duration_s`, load time, prompt/gen tokens and tok/s, draft counts, VRAM, RSS (`rss_anon_mib` own memory, `rss_file_mib` mapped files), system RAM in use, model files in the page cache (`resident_mib`, per file in `extra`), GPU power, the greedy answer text (`text`), and in `extra` the server's weight/KV buffer split |

An `explore_run`'s spec is the study's yaml as it stood when the run started, plus what the run decided with, written
once when it starts, so a resumed run decides as it did even after later studies add history (a resumed planned run
replaces `consider`, `options` and `plan` with those of the study file it continues with):
- `probe`: the probe settings (depths, decode questions, score text), part of the run's hash (`study_hash`);
- `objective`: the study's, as the run uses it;
- `variant`: the model variant the study covers (`explore.variants`); absent in runs from before a study covered one;
- `facts` and `plan` (a planned study): the survey's facts per group (`explore_plan.survey`) and per group every
  option kept or skipped and why (`explore_plan.plan`);
- `compare`: what speeds are compared with (`explore_race.compare_spec`): `gain` (the gain that matters), `z` (standard
  errors two speeds must differ by), `max_rounds`, `min_candidates` (how many candidates an engine needs before its
  spread is used), `gpus` (the GPUs the history was taken on) and `engines`, per engine `sd`, the standard deviation
  from round to round of the difference between two candidates' values on the objective (a fraction), and `candidates`,
  how many it was seen over;
- `noise` and `beat_noise`: in runs from before `compare`, the largest change per engine and speed between rounds 1 and
  2, and that it was the margin. New runs still store `beat_noise`: for an engine without enough history, a candidate
  ahead of the reference runs every round;
- `score_fresh` (`--new`): only scores made in this run count.

The quality probes are `explore_measure` rows too (`evalkit/explore.py`, `evalkit/scoring.py`):

| Probe | Round | Holds |
|---|---|---|
| `dist` | the candidate's last pass-1 round | llama.cpp only: next-token distributions of a fixed text for the KL check, measured in pass 2. `prompt_tokens` is the positions, `duration_s` how long it took, `extra` the warm-up, the token ids (`tokens`) and per position the listed token ids (`ids`) and their log p (`logprobs`) |
| `score` | 0 | a setup's score on the fixed text (`explore/text/<version>/`). `prompt_tokens` is the positions scored, `duration_s` how long it took. `extra` (`scoring.Score.extra`): `text` (version), `text_hash`, `ids_hash` (of the token ids: two scores compare only when it and `text_hash` are equal), and per segment of the text `name`, `first` (context length of its first scored position), `lp` (log p of the real next token per position) and `top` (per position the most likely tokens, one flat list `[id, log p, id, log p, ...]`). A score is kept per setup (`explore_candidate.hash`) and text hash, so a later study reuses it; the `score_fresh` key of the run's spec (`--new`) lets only its own count |
| `recall` | the candidate's last pass-1 round | the 64k recall task (`contract-recall-2000-clauses`) answered once in pass 2, for a setup that changes the KV type, the context or the position handling. `text` is the answer, `prompt_tokens` and `gen_tokens` as in a decode probe, `extra` holds `task`, `score` (the share of questions answered correctly, compared with the reference's), `passed` and the grader's `details` |

A `score` or `recall` that failed is a row with status `error`: the candidate stays not measured.

Parallel tests (`evalkit/parallel.py`, `parallel/<name>.yaml`) measure speed with several requests at once. Their tables
are outside the star schema too: nothing in them is an answer, makes a config version or reaches a leaderboard.

| Table | One row per | Holds |
|---|---|---|
| `parallel_run` | one run of a parallel test | `test` (its name), `test_hash` (of what it asks; a run that is not done continues only with the same hash), `spec` (JSON: description, configs, levels, context, seed, per workload its `max_tokens` and `text_hash`, and `requests` per level), environment, git commit with `evalkit_dirty` and `evalkit_diff_sha` (as in `run`), `argv`, notes, status (running / done / interrupted / failed), `queue_item_id`. View `parallel_test_run`: every column and `live` (running, and the GPU lease is held for it, as in `fact_run`) |
| `parallel_setup` | config of a run | `position` in the test, `config` (its name), `hash` (`db.setup_hash`) and resolved `spec` of the config as changed for the highest level (`Engine.for_parallel`; NULL when the engine cannot), `engine_build` (JSON, as in `run`), `load_s`, `server_log` and `served_parallel` (requests the server takes at once, `Engine.served_parallel`; NULL: it does not say) of its latest server start, `outcome` (a key of `parallel.OUTCOMES`: `done`, `fewer`: the server takes fewer requests at once than the highest level, and only the levels up to `served_parallel` ran, `not_able`: the engine cannot answer several requests at once, `start_failed`: the server did not start for the highest level, `stopped`: it stopped answering; NULL: not finished) and `detail` (the error, for people) |
| `parallel_request` | request of a level that ran | `workload`, `level` (requests at once), `n` (its place in the level, from 0) and `client`; `started_at`, `ttft_s` (to the first generated text, reasoning included; NULL when it failed or wrote none), `duration_s` (to the end of the reply), all timed by evalkit; `prompt_tokens`, `cached_tokens` (NULL: the server does not say) and `gen_tokens` from the reply's usage; `error_kind` (a key of table `error_kind`; NULL: it succeeded) and `error_detail`; `vram_peak_mib`, the highest GPU memory in use from the start of its level to its end, and `gpu_power_avg_w` while it ran (NULL when it was shorter than a reading), both of the whole GPU |

The requests of a level are written together when the level is complete, so a level is there in full or not at all; one
that ended early because its server stopped answering has the requests that were made. Speeds and waits per level are not
stored: `parallel.level_numbers` computes them from the requests (its module says how), and `parallel.summary` gives a
whole run.

## The queue and the GPU

The run queue and who uses the GPU (`evalkit/runqueue.py`, `evalkit queue ...`; README "The run queue"). Since
schema 9; before it they were `data/run-queue.json` with its lock, `data/kept-server.json` and process lookups.

| Table | One row per | Holds |
|---|---|---|
| `queue_item` | queue item | `kind` (`suite_run` with `suite` and `config`, `study` with `study`, `parallel` with `parallel`, the name of a parallel test, or `pause`: the queue pauses when it gets there), `poweroff` (a pause that then powers the machine off: the token of its authorization, `evalkit/poweroff.py`; NULL: it only pauses), `reps`, `notes`, `state` (waiting, postponed, running, done, failed, cancelled, interrupted), `position` (its place in line), `front` (added with `--front`), `stop_asked` (what becomes of it once it has stopped, asked while it ran: postpone, requeue (the queue was stopped: back in line) or cancel), `pid` (the process of its running part), times (`added_at`, `started_at` of its latest part, `finished_at`, `postponed_at`, `requeued_at`), `starts`, `ran_s` (over all its parts), `rc` (the exit code of its latest part), `outcome` (how its latest part ended, written by its own process as it let the GPU go: done, failed, interrupted; the worker records the item's state from it, and from `rc` when there is none: killed by a signal is interrupted), `log`, `estimate` (JSON, stored when added or requeued), `removed_at` (taken off the list when a finished item is cancelled, or a failed or interrupted one is retried; the row stays, runs point at it). Ids are never reused (AUTOINCREMENT): `data/logs/queue-item-<id>.log` |
| `queue_control` | the queue (one row) | `paused` (1: nothing new starts; the running item finishes), `changed_at` |
| `lease` | resource (`gpu`, `worker`) | who holds it: `holder_pid`, `purpose` (`queue_item`: reserved by the worker for the item it starts; `run`, `study`, `survey`, `parallel`; `worker`), `queue_item_id`, the `run_id`, `explore_run_id` or `parallel_run_id` it is held for now, `acquired_at`, `renewed_at`, `expires_at`. Held while `expires_at` is ahead and the `holder_pid` process exists (`runqueue.held`): a holder that was killed or crashed frees it at once, one that is alive but stops renewing (stopped, hung) loses it 60 s after its last renewal. The views see only the expiry (`runqueue.live_sql`); the worker deletes the rows of holders that are gone each time it polls. A holder renews every 5 s; a renewal that finds the database locked waits at most 2 s and tries again. Taken with one conditional write, so a resource has one holder |
| `model_server` | model server evalkit started that may still run (`runner.Server`) | `pid` (its process group), `argv` and `env` (JSON), `config`, `log`, `started_at`, `holder_pid` (the evalkit process using it; NULL while a collection keeps it for its next suite), `kept_at`. Whoever takes the GPU stops the servers whose holder is gone (a run killed outright) |

Schema 12 drops columns and tables with no reader (`task_label`, `setup_rekey`, `accepted_build`,
`config_support`, `config_version_info.imported`, `task.current_version_id`, `run.suite_spec`,
`run.foreign_vram_mib`) and folds what a config can take onto `config`. Schema 13 adds
`explore_candidate.out_code`. Schema 14 rehashes `config_version.hash` without the engine build.
Schema 15 adds the tables of the parallel tests, `queue_item.parallel` and `lease.parallel_run_id`, and rebuilds
`queue_item` and `lease`, whose CHECK lists did not allow the kind and the purpose `parallel`. Schema 17 rebuilds
`queue_item` for a hold in the queue and adds `queue_item.poweroff`. Schema 18 renames: a hold is a pause of the queue
(kind `pause`, `queue_control.paused`) and a paused item is postponed (state, `stop_asked`, `postponed_at`,
`requeued_at`). It drops `held_at` and the outcome `held`, which nothing writes any more. Schema 19 adds
`config.thinking`, schema 20 `config.languages`, schema 21 `sample.ended_by` with its table (filled once for the older answers). Schema 22 adds `sample.outdated_limit` and takes the reply caps of graded suites out of `params_hash` (`sample`, `run`, `suite_version`; `params` keeps what was sent).
Schema 23 adds `config.effort` ("off" at once for configs that do not think) and `config.effort_of`. Schema 24 adds
`version_kept` and `config_version.kept`. Schema 25 changes no table: it marks (`outdated_limit`) the answers an
agent's limit on turns or total tokens cut, with the other reps of their task.

## Measurement notes

- GPU power, energy, utilization and clock are whole-GPU readings (nvidia-smi every 0.5 s while the request runs).
  Anything else using the GPU at the same time is included; the queue runs one job at a time to keep them clean.
- Energy is GPU board power only (not CPU, RAM or the rest of the PC); for very short answers it is dominated by
  the 0.5 s sampling step.
- Provenance: where answers come from is one field, `config_version.provenance`: `native` (made by evalkit here) or
  `imported:<source>`. The views derive every `imported` column from it (`fact_answer`, `fact_run`,
  `dim_config_version`, the leaderboards) and show it as `provenance` beside it. A database that
  predates evalkit's own runs can hold `imported:h2h-round-1` (endpoint type `legacy` in their spec) and
  `imported:h2h-rounds-2-3` (endpoint type `imported`); migration step 6 set them from those endpoint types, which stay
  in the hashed specs. Imported answers have no resource measurements.
- Config versions: a config (`config`, one per yaml) has one `config_version` per exact setup it has had: v1, v2 ...
  in the order they first ran (imported answers are versions too). A version's identity is the config's name and its
  resolved setup (`db.config_hash`), so two yamls that resolve to the same setup are two configs with versions of
  their own. Changing the yaml (args, files; not a new engine build) makes the next version on its first run; answers and runs
  point at the version that made them (`config_version_id`). Every sync and run start sets
  `config_version.is_current` = 1 on the version the yaml resolves to now, and `kept` = 1 on the older versions whose
  answers are kept for that setup (a row in `version_kept`).
- Retired configs and suites: a sync that finds a config's yaml (in `configs/` or `configs/archive/`) gone sets
  `config.retired` = 1. It means the config cannot run again, not that its results are wrong: its last current
  version stays current, so every answer keeps its state, and its vision and context stay, so its n/a and
  coverage stay; it has nothing in `to_run`, `evalkit run` refuses it (`catalog.Retired`), and the estimate says
  `retired`. A suite or collection whose file is gone gets `suite.retired` = 1: it keeps its current version, is no
  scope (`dim_scope_member`), and is not run; a collection loses its members. Rows are never deleted: restoring the
  file and syncing clears `retired` (a config's only once its yaml resolves) and leaves everything as it was. A
  renamed config yaml is a new config; the old name is retired with its answers.
- Answer key: `task_version.expected` and `task_version.reference`. `golden` is kept as stored from before schema 8
  and is no longer read; the hash reads `expected` and `reference` as `golden` (`tasks.HASHED_AS`).
- Migrations and running work: no step runs while a process holds the GPU lease (code from before the step would keep
  writing the old shape); a crashed run holds none once its lease has expired.

## What counts

Defined once, in the views (`evalkit/views.py`); DESIGN.md says why.

- `valid`: the server replied (status ok), no later answer replaced it (`superseded_by` NULL) and it is not set
  aside (`invalid_code` NULL).
- `is_newest`: the newest valid answer per config, question version, params and rep (a config holds answers of
  several versions: imported rows, older setups).
- Out of date: `outdated_task` (an older version of the question), `outdated_config` (an older, non-imported
  version of the config, unless the answer is kept: `config_version.kept`, and the old context touched no rep of the
  question (`views.kept_sql`); a retired config keeps its last current version), `outdated_format` (always 0: answer-format
  states were deleted), `outdated_limit` (it, or another rep of its task, was held back by a reply limit evalkit no longer
  sets; stored once by schema 22, and by schema 25 for agents' limits on turns and total tokens; 0 for every later answer).
- `na`: the config cannot take the question (`config_task_na`).
- `counts` = valid, newest, not `outdated_task`, not n/a. Leaderboards and `evalkit report` count only these; an
  answer out of date by its config or a limit keeps counting until a rerun replaces it. `counts_all_versions`
  drops the `outdated_task` condition (`report --all-versions`).
- `done` (the runner reuses it): valid, current question version, not `outdated_limit`, made by the config's
  current, non-imported version or kept for it. `to_run` = a suite version's slots × config, minus n/a, minus `done`.
- `grading`: graded, awaiting_judge, awaiting_grader (no grade yet), not_graded (its suite does not grade or its
  task has no grader); NULL when it is not valid (an error, replaced or set aside). An answer judged only by an
  older judge version is `graded` here: what waits for the judge, out-of-date judgements included, is
  `graders.judge_waiting` (the current version is a hash of code and rules that SQL cannot compute).

## Example queries

```sql
-- all answers of one run, with grade
SELECT task_id, rep, score, passed, gen_tokens, content FROM fact_answer WHERE run_id = 36;

-- the questions of the current short-questions suite
SELECT t.task_id, t.title FROM suite s JOIN suite_version_task x ON x.suite_version_id = s.current_version_id
JOIN dim_task_version t ON t.task_version_id = x.task_version_id WHERE s.name = 'short-questions';

-- score, speed and energy per model on short-questions, by category
SELECT m.model, f.category, COUNT(*) answers, ROUND(AVG(f.score), 3) score, ROUND(AVG(f.gen_tps)) tok_s,
       ROUND(AVG(f.gpu_joule_per_token), 2) j_per_tok
FROM fact_answer f JOIN dim_model m USING (model_id)
WHERE f.suite = 'short-questions' AND f.counts GROUP BY 1, 2 ORDER BY 2, 3 DESC;

-- answers still waiting for an LLM judge
SELECT sample_id, task_id, config FROM fact_answer WHERE valid AND grading = 'awaiting_judge';

-- the leaderboard of a suite or collection, and what a config still has to run in it
SELECT config, answers, expected, score, pass FROM leaderboard WHERE scope = 'short-questions' ORDER BY score DESC;
SELECT t.suite, t.task_id, t.rep FROM to_run t JOIN dim_scope_member m ON m.suite_version_id = t.suite_version_id
WHERE m.scope = 'short-questions' AND t.config = 'qwen3.8-27b-q4km-mtp';
```

Reading it from elsewhere: `sqlite3 data/evalkit.sqlite`, pandas (`pd.read_sql("SELECT * FROM fact_answer", con)`),
DuckDB (`ATTACH 'data/evalkit.sqlite' (TYPE sqlite)`), `evalkit dashboard`, or `evalkit ui` (Datasette).
