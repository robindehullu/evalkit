# Database schema

One SQLite file, `data/evalkit.sqlite`. Two layers:

1. **Tables** (normalized, the source of truth). Facts are append-only: an answer or grade is never changed,
   a correction is a new row. Dimension tables describe things and are refreshed by `evalkit sync` from the repo:
   `tasks/`, `suites/`, `configs/`, `models.yaml` (a run that is due a sync refuses to start).
2. **Views** for querying: a star schema with one wide fact view per grain and one flat view per dimension.
   `evalkit migrate` and `evalkit sync` store them when the view SQL in the file differs from the code's; every
   connection also gets the code's views as temporary views, so a reader always sees the views of the code it runs.

The schema has a number, `meta.schema_version`. `evalkit migrate` applies the numbered steps in
`evalkit/migrations.py`; `db.SCHEMA` is the tables as of schema 5 and does not change, later changes are steps.
Other `meta` keys: `sync_inputs` (the fingerprint of the repo files the last sync read, per part), and
`hash_rules_v2`..`v4`, `config_versions` (when the schema 4 rehash and split ran).

## Star schema (query these)

```mermaid
erDiagram
    fact_answer }o--|| dim_config : config_id
    fact_answer }o--|| dim_config_version : config_version_id
    dim_config_version }o--|| dim_config : config_id
    fact_answer }o--|| dim_task_version : task_version_id
    fact_answer }o--|| dim_suite_version : suite_version_id
    fact_answer }o--|| dim_environment : environment_id
    fact_answer }o--|| dim_model : model_id
    fact_answer }o--|| dim_date : day
    fact_answer }o--|| fact_run : run_id
    fact_grade }o--|| fact_answer : sample_id
    fact_grade }o--|| dim_grader : "grader, grader_version"
    dim_task_version }o--|| dim_task : task_id
    dim_config }o--o| dim_model : model_id
```

| View | Grain | Holds |
|---|---|---|
| `fact_answer` | one model answer (a sample) | ids of every dimension, `imported` and `provenance` (of its config version), the answer's state and what counts (see [What counts](#what-counts)): `state`, `valid`, `is_newest`, `counts`, `counts_all_versions`, `done`, `outdated_task`, `outdated_config`, `outdated_format`, `na` (why it is n/a) and `na_kind`, `grading`; status, `error_kind`, `error_detail`, `superseded_by`, `superseded_note`, `invalid_code`, `invalid_note`; tokens, tok/s, wall time, draft acceptance, VRAM/RSS/RAM peaks, CPU %, GPU power avg/peak, GPU energy (J) and J/token, GPU temp peak, GPU util and clock, the primary grade (score, passed, grader), answer text and reasoning, `engine_build` (its run's, as in `fact_run`) |
| `fact_grade` | one grade | sample, grader + version, judge model, score, passed (by the grader's pass rule), details, `is_latest`; score, passed and details with the grade's latest correction applied, `override_id` and `override_reason` naming it (NULL: not corrected) |
| `fact_run` | one run | suite version, config and config version (and how many versions the config has), `engine_build` (the build it used: `run.engine_build`'s commit, else, for runs from before schema 11, its version's build as `dim_config_version` shows it), `imported` and `provenance`, environment, duration, load time, samples (`samples_ok` still valid, `samples_replaced` superseded or invalid, `samples_failed` error), tokens, energy, VRAM peak, mean score of its answers, time of its last answer; `live`: status running and the GPU lease held for it (a crashed run keeps status running and is not live) |
| `dim_model` | model | family, developer (+ country), architecture, total/active params, context, modalities, license |
| `dim_config` | config (one per `configs/<name>.yaml`) | current version (else its newest), number of versions, display label (its model variant), status (preferred / archived / test / active) and its note, `retired` (its yaml is gone), the current version's model, quant, variant, engine + build, context, and what it can take (`vision`, `support_context`, from `config_support`) |
| `dim_config_version` | one exact setup of a config (v1, v2 ...) | config, version, is_current, `config_retired`, model, quant, variant, engine + build, `engine_type` (the adapter), context, sampling, argv, `provenance` and `imported` (provenance is not `native`) |
| `dim_task` / `dim_task_version` | question / one version of it | category, title, old name (`aka`), prompt, the answer key (`expected`, `reference`, and `golden` as stored before schema 8), grader spec, harness; what it needs (`needs_vision`, `needs_context` in tokens, `long_context`) and `gradable` (a grader that grades) |
| `dim_suite_version` | exact question set | suite, version, description, reps, generation params, number of questions |
| `dim_collection` | collection member | collection, position, member suite and its current version |
| `dim_scope_member` | member of a scope | a scope is a suite (its own only member) or a collection (its member suites, in order); kind, position, suite, its current version. A retired suite is no scope |
| `dim_environment` | machine state | host, kernel, CPU, RAM, GPU, driver, power limit, CUDA; `provenance` (imported when the runs made in it are) and `imported_from` (the import's own description, `$.legacy` in its spec) |
| `dim_grader` | grader version | grader kind (automatic, judge, human, imported: `graders.KIND`), pass rule (`graders.PASS_RULE`) |
| `dim_date` | day | week, month |

The primary grade in `fact_answer` (view `v_primary_grade`) is the first grader in the task's spec that has a grade
(latest version, with its latest correction from `grade_override`); none in a suite that does not grade
(`grade: false`). A spec of type `judge` is graded under the names `judge_api` and `judge_cc` (the newest of them
counts) and, before those names existed, `judge`, which counts only while the answer has no grade under the new
names (`graders.GRADES_AS`). `v_grade_latest` is the latest grade per answer and grader name, corrected the same
way. `passed` follows the grader's pass rule: `full_score` (score ≥ 1, the automatic graders), `half_score`
(score ≥ 0.5, human) or `verdict` (the stored verdict: the judges, imported original grade).

Views that the report, the dashboard, the runner and the estimate read (each rule is defined only here):

| View | One row per | Holds |
|---|---|---|
| `answer_state` | answer | the state columns of `fact_answer` without the measurements (cheap to join), and the `provenance` of its config version |
| `config_task_na` | config × current question it cannot take | why (`na`: "no vision", "prompt does not fit in its 8k context") and `na_kind` (vision, long_context); rule in `support.na_sql` |
| `config_na_kind` | config × kind of question it cannot take | kind and why |
| `suite_version_slot` | suite version × question version × rep | params hash, whether the suite grades |
| `to_run` | suite version × config × slot still to run | the slots of the questions the config can take that have no `done` answer, for configs that are not retired; `outdated_format` when an answer counts but is rerun with the enforced answer format |
| `scope_slot` | scope × slot | each (question version, params, rep) once per scope, under the first member suite that asks it |
| `scope_expected` | scope × config | answers it can give in the scope (`expected`) and its questions |
| `scope_answer` | scope × answer in one of its slots | the scope, the member suite that asks it (`scope_suite`) and every `fact_answer` column |
| `leaderboard`, `leaderboard_task`, `leaderboard_category` | scope × config (× task / category) | over the answers that count: answers, graded, score, pass, tok/s, wall, tokens, VRAM, energy, draft acceptance, out of date, imported, `builds` (how many builds of the engine its answers come from: more than one when a build was accepted as the same, `evalkit/builds.py`); `leaderboard` also `expected` and `retired` (the config's yaml is gone) (`views.leaderboard_sql` gives other groupings: suite, label, all versions) |
| `leaderboard_task_mean` | scope × task | the mean over configs of each config's score (how hard the question is) |
| `benchmark_item`, `benchmark_score`, `benchmark_config`, `benchmark_coverage` | gradable question × params (× config, × suite) | the combined board's input (`evalkit/combined.py` picks the questions and scores them for the models selected): items from every graded suite, each config's mean score and graded reps, its speed, and the share of its askable answers that are graded |
| `config_variant` | config | its model variant (`config.label` as stored: `configs.display_name` decides it when the config's row is made and sync keeps it current) and status |
| `config_summary` | config | its description over all versions for the combined board: model, developer, quant, status, `variant`; `imported` only when every version is imported, `has_imported` when any is |
| `scope_summary` | suite or collection, retired ones left out | description, reps, number of questions; a collection's suites in order (`collection`, a JSON array) |
| `leaderboard_variant` | scope × config on its leaderboard | the model variant (the config's label, from `config_variant`) and `variant_rank`: 1 for the config that heads the variant (preferred, else not archived, else archived; ties by name). Test configs have no row |
| `scope_cannot_take` | scope × config | configs that cannot take any question of the scope (not test or archived configs), with why (its first question's reason) |
| `usage_day`, `usage_total`, `usage_grader`, `usage_config`, `usage_variant` | day / total / grader / config / model variant | the Usage page. `answers` counts the answers that still count (`fact_answer.valid`: not replaced, set aside or failed); tokens, time and energy sum every reply a server gave, replaced ones too, because the machine made them; `usage_grader` counts grades per spec type, so `judge`, `judge_api` and `judge_cc` grades are one `judge` line (`graders.GRADES_AS`); `usage_variant` adds up the configs of a label and weights their speed by replies, archived configs left out. What waits for the judge is not a view: the page reads `graders.judge_waiting` |
| `run_answer` | run × answer it shows | what a run shows as its answers: those of its config version that count in its suite version (`kept`, made by earlier runs too) and its own, failed ones too; `run_id` made it, `for_run` shows it |
| `run_todo` | run × slot still to run | the `to_run` view for the run's suite version and config, with `failed` (failed in this run, which does not retry it) and `answered` |
| `run_progress` | run | `total` answers its suite version asks of its config, `to_run` (the runner's count), `done = total - to_run`, `out_of_date`, `reused`, `score` of its kept answers and `last`, when its newest answer started |

## Tables (normalized)

| Table | What |
|---|---|
| `sample` | every answer: request, raw response, answer, reasoning, timings, resource measurements, `extra` (harness records); `status` ok (the server replied) or error, `error_kind` (server_down, timeout, token_limit, harness, request: a key of table `error_kind`) and `error_detail` (the message, for people); `superseded_by` (the answer that replaced it) and `superseded_note` (why, as text: the notes of answers replaced before schema 5, such as "superseded by sample 1233: newer version of the config (config id 4 -> 21)"), `invalid_code` (why it is set aside, `invalid_reason`) and `invalid_note`; triggers `sample_status_insert` and `sample_status_update` refuse any status but ok and error; `structured` (answer-format state, `evalkit/structured.py`) |
| `invalid_reason` | the codes an answer can be set aside with, and what each means (`db.INVALID_REASONS`) |
| `error_kind` | the kinds an answer can fail with, and what each means. Every connect adds the kinds of `db.ERROR_KINDS`, so a new kind needs no schema change |
| `grade` | every grade (automatic, judge, human, imported original): `grader` is the grader name (`exact`, ..., `judge_api`, `judge_cc`; `judge` for judgements from before those two), `grader_version` its version (`<grader>@<hash8>`, NAMING.md; older forms on older grades), score, passed, details, and for a judge its model, raw reply, tokens and cost. Unique per answer, grader and version. Never changed: a correction goes into `grade_override` |
| `grade_override` | a correction of one grade (`grade_id`): the corrected `score`, `passed` and `details` (NULL when none were given), the `reason`, who made it (`made_by`: a user name, or `claude-code:<model>` for `judge import --fix`) and when (`created_at`). The views read the latest correction of a grade instead of the grade. Written by `evalkit override`, `evalkit regrade` and `evalkit judge import --fix`; `carried_from` names the correction of the replaced grade when a new grade gave the same result and took it over (`graders._insert`). Grades corrected before this table have a `+fix…` or `+r…` version suffix |
| `run` | one `evalkit run` of one plain suite (or an import): suite, `suite_version_id`, `collection` (when started through one), config, environment, argv, git commit; `evalkit_dirty` 1 when evalkit's code had uncommitted changes (NULL: not recorded, before 2026-12-15) and `evalkit_diff_sha`, a hash of those changes (`evalkit/code_state.py`); `queue_item_id`, the queue item it ran for (NULL: started by hand, or before schema 9, when the worker wrote "queue item N" into `notes` instead); `engine_build` (JSON: the build that ran, as `configs.resolve` gave it: version lines, commit, dirty; NULL for an engine without one and for runs before schema 11, whose version names their build); `status` stays `running` in the row of a run that crashed: whether it is going is `fact_run.live` |
| `task_version` | a question's full content at one version (all files, prompt, answer key); hash = content without names. The answer key: `expected` (JSON: what an automatic grader compares an answer against, task.yaml `expected` or what `expected_script` printed) and `reference` (JSON text: the prose the judge is shown, task.yaml `reference`); NULL when the task has none. `golden` is the one key both were before schema 8, kept as stored and no longer read; versions made since leave it NULL |
| `task`, `category`, `task_label` | the question, its category and labels (current names) |
| `suite`, `suite_version`, `suite_version_task` | a suite (`kind` suite or collection; `retired` 1 when its file is gone: a suite keeps its current version, a collection loses its members), each exact set of question versions + params it has had, and the link to those questions |
| `suite_member` | the member suites of each collection, in order |
| `config` | one config: its name (the yaml file), its role (`status`, `status_note`), its model variant (`label`) and `retired` (1 when its yaml is gone; the last role and label stay) |
| `config_support` | per config yaml (also configs that never ran): what it can take, from `support.config_support`: `vision`, `context` (tokens). Refreshed by every sync. A reader that does not sync (report, estimate, dashboard) calls `views.with_yaml_support`: on its connection only, a TEMP table of the same name holds what the yamls say now, and TEMP copies of the views read it. Nothing is written |
| `config_version`, `config_version_info` | one exact setup of a config: version number, resolved spec (engine, build, settings, arguments, variables, file hashes by role, sampling; `launch`: the command, paths and port it was first started with, and the files it was started with (`write`, Engine.launch_files: Strata's run config), not part of the hash), hash = `db.config_hash(config name, spec)`, is_current, `provenance` (`native`, or `imported:<source>` for answers imported from elsewhere; not part of the hash); and what it is (model, quant, variant, engine; `imported`, a copy of provenance ≠ `native` that sync writes for readers outside evalkit) |
| `accepted_build` | another build of a config version's engine that counts as its setup (`evalkit builds accept`, `evalkit/builds.py`): `config_version_id`, `hash` (`db.config_hash` of the setup on that build; `db.version_for` gives the version for it), `spec` (that setup, for a later re-key), the study that compared them (`explore_run_id`, `candidate_id`), `kl`, `top1_same`, `speed_ratio` and `prefill_ratio` (the other build's speed over the version's own), `accepted_at` |
| `model`, `developer` | from `models.yaml` |
| `setup_rekey` | a stored setup written in another format, the same setup with the same answers: `table_name` (`config_version` or `explore_candidate`) and `row_id`, `old_hash`, `old_spec`, `new_hash`, `reason`, `rekeyed_at` |
| `environment` | hardware/OS/driver snapshot per run |
| `file_hash` | cache of model file sha256s |

Exploration studies (`evalkit/explore.py`) have tables of their own, outside the star schema and the leaderboards:

| Table | One row per | Holds |
|---|---|---|
| `explore_run` | one run of a study (`explore/<name>.yaml`) | study, hash of its candidates, spec (below), rounds, environment, git commit with `evalkit_dirty` and `evalkit_diff_sha` (as in `run`), status (running / done / interrupted / failed), `queue_item_id` (the queue item that started it; a resumed study keeps its row). View `study_run`: every column of `explore_run` and `live` (running, and the GPU lease is held for it, as in `fact_run`) |
| `explore_candidate` | one combination of the study's options in one group | group (`grp`), name, axes, `is_reference`, base config, config hash (`db.setup_hash`) and resolved spec, as in `config_version` |
| `explore_measure` | one probe of one candidate in one round | probe (`load`, `first`, `decode:<question>` (the last part of a `speed-memory` task id), `long`, `prefill:<tokens>`, `turn:prefix` and `turn` (a study whose objective is `turn`: the code prefix read into the prompt cache, then the turn on top of it, whose prompt tokens and tok/s are the new input's), `end`, `abort`, and the quality probes below), status/error, load time, prompt/gen tokens and tok/s, draft counts, VRAM, RSS (`rss_anon_mib` own memory, `rss_file_mib` mapped files), system RAM in use, model files in the page cache (`resident_mib`, per file in `extra`), GPU power, the greedy answer text (`text`), and in `extra` the server's weight/KV buffer split |

An `explore_run`'s spec is the study's yaml as it stood when the run started, plus what the run decided with, written
once when it starts, so a resumed run decides as it did even after later studies add history:
- `probe`: the probe settings (depths, decode questions, score text; `turn` in a turn study), part of the run's
  hash (`study_hash`);
- `objective`: the study's, as the run uses it: a turn objective holds the mix it ranks on (`new_tokens`,
  `out_tokens` per turn, with `sessions`, `turns` and `configs` when taken from the agent tasks' answers,
  `explore_plan.turn_mix`, or `from: study`);
- `variant`: the model variant the study covers (`explore.variants`); absent in runs from before a study covered one;
- `facts` and `plan` (a planned study): the survey's facts per group (`explore_plan.survey`; `architecture`, the
  model's as its engine names it, is absent in runs surveyed before it was a fact) and per group every option kept
  or skipped and why (`explore_plan.plan`);
- `priors` (a planned study): what the plan read about each option from earlier planned runs
  (`explore_plan.history_priors`): per group and option a list of evidence, each with `run`, `study`, `started_at`,
  `group` (the earlier run's), `level`, `build` (the engine commit, 12 characters), `architecture` and
  `same_architecture`, `effect` (this study's objective against that run's reference, `explore.merit`; null when that
  run did not measure a speed it reads), `quality` (`explore.judge`) and `score` (`difference`, `margin`) or null.
  Absent in runs from before priors; a resumed run keeps what it stored;
- `noise`: the history adaptive rounds read (`explore_plan.engine_noise`): `gpus` (the GPUs it was taken on),
  `min_candidates` (how many candidates with two complete rounds an engine needs before its noise is used) and
  `engines`, per engine and speed (`decode`, `long`, `prefill:<depth>`, `turn:prefill`, `turn:decode`) `max`, the largest relative change between
  rounds 1 and 2 of one candidate in the study runs stored on the same GPUs, and `candidates`, how many it was seen
  over. Absent in runs from before adaptive rounds, which run every round;
- `score_fresh` (`--new`): only scores made in this run count.

The quality probes are `explore_measure` rows too (`evalkit/explore.py`, `evalkit/scoring.py`):

| Probe | Round | Holds |
|---|---|---|
| `dist` | the round it was measured in; 0 from `evalkit explore --quality` (`rep` 2: the reference again, for the noise floor) | llama.cpp only: next-token distributions of a fixed text for the KL check. `prompt_tokens` is the positions, `wall_s` the time, `extra` the warm-up, the token ids (`tokens`) and per position the listed token ids (`ids`) and their log p (`logprobs`) |
| `score` | 0 | a setup's score on the fixed text (`explore/text/<version>/`). `prompt_tokens` is the positions scored, `wall_s` the time. `extra` (`scoring.Score.extra`): `text` (version), `text_hash`, `ids_hash` (of the token ids: two scores compare only when it and `text_hash` are equal), and per segment of the text `name`, `first` (context length of its first scored position), `lp` (log p of the real next token per position) and `top` (per position the most likely tokens, one flat list `[id, log p, id, log p, ...]`). A score is kept per setup (`explore_candidate.hash`) and text hash, so a later study reuses it; the `score_fresh` key of the run's spec (`--new`) lets only its own count |
| `recall` | 1 | the 64k recall task (`long-context-recall-64k`) answered once, for a setup that changes the KV type, the context or the position handling. `text` is the answer, `prompt_tokens` and `gen_tokens` as in a decode probe, `extra` holds `task`, `score`, `passed` (the verdict explore reads) and the grader's `details`. Written after the `end` snapshot, so its long prompt is not in the RAM held |

A `score` or `recall` that failed is a row with status `error`: the candidate stays not measured.

## The queue and the GPU

The run queue and who uses the GPU (`evalkit/runqueue.py`, `evalkit queue ...`; README "The run queue"). Since
schema 9; before it they were `data/run-queue.json` with its lock, `data/kept-server.json` and process lookups.

| Table | One row per | Holds |
|---|---|---|
| `queue_item` | queue item | `kind` (`suite_run` with `suite` and `config`, or `study` with `study`), `reps`, `notes`, `state` (waiting, paused, running, done, failed, cancelled, interrupted), `position` (its place in line), `front` (added with `--front`), `stop_asked` (pause or cancel, asked while it ran), `pid` (the process of its running part), times (`added_at`, `started_at` of its latest part, `finished_at`, `paused_at`, `resumed_at`, `held_at`), `starts`, `ran_s` (over all its parts), `rc` (the exit code of its latest part), `outcome` (how its latest part ended, written by its own process as it let the GPU go: done, held, failed, interrupted; the worker records the item's state from it, and from `rc` when there is none: killed by a signal is interrupted), `log`, `estimate` (JSON, stored when added or resumed), `removed_at` (taken off the list by remove or clear; the row stays, runs point at it). Ids are never reused (AUTOINCREMENT): `data/logs/queue-item-<id>.log` |
| `queue_control` | the queue (one row) | `on_hold` (1: nothing new starts, the running item stops at its next boundary), `changed_at` |
| `lease` | resource (`gpu`, `worker`) | who holds it: `holder_pid`, `purpose` (`queue_item`: reserved by the worker for the item it starts; `run`, `study`, `survey`; `worker`), `queue_item_id`, the `run_id` or `explore_run_id` it is held for now, `acquired_at`, `renewed_at`, `expires_at`. Held while `expires_at` is ahead and the `holder_pid` process exists (`runqueue.held`): a holder that was killed or crashed frees it at once, one that is alive but stops renewing (stopped, hung) loses it 60 s after its last renewal. The views see only the expiry (`runqueue.live_sql`); the worker deletes the rows of holders that are gone each time it polls. A holder renews every 5 s; a renewal that finds the database locked waits at most 2 s and tries again. Taken with one conditional write, so a resource has one holder |
| `model_server` | model server evalkit started that may still run (`runner.Server`) | `pid` (its process group), `argv` and `env` (JSON), `config`, `log`, `started_at`, `holder_pid` (the evalkit process using it; NULL while kept), `kept_at` (when a `--keep-server` run left it running for the next run). The next run with the same `argv` and `env` takes a kept server over; whoever takes the GPU stops the servers whose holder is gone (a run killed outright); the worker, when idle, stops the kept one |

Migration step 9 (`migrations._queue_lease`) made these tables and copied the items of `data/run-queue.json` (ids,
order, hold and next id kept; an item left running by a crash became paused or interrupted, as the old worker would
have made it). The file stays and is no longer read; one that is not such a queue stops the step with a message
(`QueueFileUnreadable`). It refuses while that queue has a running item or a live worker, or while the server
`data/kept-server.json` names still runs (that file is not copied, so nothing would stop it).

Migration step 10 (`migrations._engine_specs`) rewrote the spec of every native config version and study candidate in
the format of `evalkit/engines` and re-keyed it in place: same ids, versions and current flags, so no answer changed
state. `setup_rekey` keeps what was stored. It stops (`SetupNotConverted`) at an argument it cannot place, and
(`HashCollision`) when two versions would become one. A study interrupted before it still resumes: its candidates match by their new hashes.

## Measurement notes

- GPU power, energy, utilization and clock are whole-GPU readings (nvidia-smi every 0.5 s while the request runs).
  Anything else using the GPU at the same time is included; the queue runs one job at a time to keep them clean.
- Energy is GPU board power only (not CPU, RAM or the rest of the PC); for very short answers it is dominated by
  the 0.5 s sampling step.
- Provenance: where answers come from is one field, `config_version.provenance`: `native` (made by evalkit here) or
  `imported:<source>`. The views derive every `imported` column from it (`fact_answer`, `fact_run`,
  `dim_config_version`, the leaderboards) and show it as `provenance` beside it. The two November imports are
  `imported:h2h-round-1` (`tools/history/h2h_round1.py`, endpoint type `legacy` in their spec) and
  `imported:h2h-rounds-2-3` (`tools/history/port_hard_coding.py`, endpoint type `imported`); step 6 set them from those
  endpoint types, which stay in the hashed specs. Imported answers have no resource measurements.
- Config versions: a config (`config`, one per yaml) has one `config_version` per exact setup it has had: v1, v2 ...
  in the order they first ran (imported answers are versions too). A version's identity is the config's name and its
  resolved setup (`db.config_hash`), so two yamls that resolve to the same setup are two configs with versions of
  their own. Changing the yaml (args, files, server build) makes the next version on its first run; answers and runs
  point at the version that made them (`config_version_id`). Every sync and run start sets
  `config_version.is_current` = 1 on the version the yaml resolves to now. Until 2026-12-14 (schema 4) each setup
  was its own `config` row; `migrations.split_config_versions` (step 4) converted that, keeping the ids as version
  ids. Until schema 6 the hash left the name out; step 6 re-keyed every version in place (same id, version and
  current flag).
- Retired configs and suites: a sync that finds a config's yaml (in `configs/` or `configs/archive/`) gone sets
  `config.retired` = 1. It means the config cannot run again, not that its results are wrong: its last current
  version stays current, so every answer keeps its state, and its `config_support` row stays, so its n/a and
  coverage stay; it has nothing in `to_run`, `evalkit run` refuses it (`catalog.Retired`), and the estimate says
  `retired`. A suite or collection whose file is gone gets `suite.retired` = 1: it keeps its current version, is no
  scope (`dim_scope_member`), and is not run; a collection loses its members. Rows are never deleted: restoring the
  file and syncing clears `retired` (a config's only once its yaml resolves) and leaves everything as it was. A
  renamed config yaml is a new config; the old name is retired with its answers.
- Answer key: until schema 8 a task had one key, `golden`, that exact and numeric compared answers with and the judge
  showed as its reference. `migrations._expected_reference` (step 8) added `task_version.expected` and
  `task_version.reference` and filled them from `golden` by what the version's graders read it as (exact, numeric:
  `expected`; judge: `reference`; both when its graders did both). Task versions keep their ids and hashes: the hash
  reads `expected` and `reference` as `golden` (`tasks.HASHED_AS`).
- Answer states: until schema 5 a replaced answer had status `superseded` (the replacing answer named in the text
  of `sample.error`), a set-aside one status `invalid` (its reason in that text), and errors only text.
  `migrations.migrate_answer_state` (step 5) moved them into `superseded_by` + `superseded_note` (the text, kept), `invalid_code` +
  `invalid_note` and `error_kind`, in one transaction that writes `schema_version` 5 last.
- Migrations and running work: no step runs while a process holds the GPU lease (code from before the step would keep
  writing the old shape); a crashed run holds none once its lease has expired. On a database from before the lease
  (schema 8 and older) the rule is a run with status running; `EVALKIT_MIGRATE_IGNORE_RUNS=<ids>` names crashed runs
  it may leave.

## What counts

Defined once, in the views (`evalkit/views.py`); DESIGN.md says why.

- `valid`: the server replied (status ok), no later answer replaced it (`superseded_by` NULL) and it is not set
  aside (`invalid_code` NULL).
- `is_newest`: the newest valid answer per config, question version, params and rep (a config holds answers of
  several versions: imported rows, older setups).
- Out of date: `outdated_task` (an older version of the question), `outdated_config` (an older, non-imported
  version of the config; a retired config keeps its last current version), `outdated_format` (made before its answer
  format was enforced, `structured = stale`).
- `na`: the config cannot take the question (`config_task_na`).
- `counts` = valid, newest, not `outdated_task`, not n/a. Leaderboards and `evalkit report` count only these; an
  answer out of date by its config or answer format keeps counting until a rerun replaces it. `counts_all_versions`
  drops the `outdated_task` condition (`report --all-versions`).
- `done` (the runner reuses it): valid, current question version, not `outdated_format`, made by the config's
  current, non-imported version. `to_run` = a suite version's slots × config, minus n/a, minus `done`.
- `grading`: graded, awaiting_judge, awaiting_human (that grader of its task has not graded it), awaiting_grader (no
  grade yet), not_graded (its suite does not grade or its task has no grader); NULL when it is not valid (an
  error, replaced or set aside). An answer judged only by an older judge version is `graded` here: what waits for
  the judge, out-of-date judgements included, is `graders.judge_waiting` (the current version is a hash of code and
  rules that SQL cannot compute).

## Example queries

```sql
-- all answers of one run, with grade
SELECT task_id, rep, score, passed, gen_tokens, content FROM fact_answer WHERE run_id = 36;

-- the questions of the current core-skills suite
SELECT t.task_id, t.title FROM suite s JOIN suite_version_task x ON x.suite_version_id = s.current_version_id
JOIN dim_task_version t ON t.task_version_id = x.task_version_id WHERE s.name = 'core-skills';

-- score, speed and energy per model on core-skills, by category
SELECT m.model, f.category, COUNT(*) answers, ROUND(AVG(f.score), 3) score, ROUND(AVG(f.gen_tps)) tok_s,
       ROUND(AVG(f.gpu_joule_per_token), 2) j_per_tok
FROM fact_answer f JOIN dim_model m USING (model_id)
WHERE f.suite = 'core-skills' AND f.counts GROUP BY 1, 2 ORDER BY 2, 3 DESC;

-- answers still waiting for an LLM judge
SELECT sample_id, task_id, config FROM fact_answer WHERE valid AND grading = 'awaiting_judge';

-- the leaderboard of a suite or collection, and what a config still has to run in it
SELECT config, answers, expected, score, pass FROM leaderboard WHERE scope = 'core-skills' ORDER BY score DESC;
SELECT t.suite, t.task_id, t.rep FROM to_run t JOIN dim_scope_member m ON m.suite_version_id = t.suite_version_id
WHERE m.scope = 'core-skills' AND t.config = 'qwen3.8-27b-q4km-mtp';
```

Reading it from elsewhere: `sqlite3 data/evalkit.sqlite`, pandas (`pd.read_sql("SELECT * FROM fact_answer", con)`),
DuckDB (`ATTACH 'data/evalkit.sqlite' (TYPE sqlite)`), or `evalkit ui` (Datasette, with a JSON API for every view).
