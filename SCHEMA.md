# Database schema

One SQLite file, `data/evalkit.sqlite`. Two layers:

1. **Tables** (normalized, the source of truth). Facts are append-only: an answer or grade is never changed,
   a correction is a new row. Dimension tables describe things and are refreshed by `evalkit sync` (and at the
   start of every run) from the repo: `tasks/`, `suites/`, `configs/`, `models.yaml`.
2. **Views** for querying: a star schema with one wide fact view per grain and one flat view per dimension.
   Views are recreated on every connect, so they always match the code.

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
| `fact_answer` | one model answer (a sample) | ids of every dimension, `imported`, `is_newest`, status, tokens, tok/s, wall time, draft acceptance, VRAM/RSS/RAM peaks, CPU %, GPU power avg/peak, GPU energy (J) and J/token, GPU temp peak, GPU util and clock, the primary grade (score, passed, grader), answer text and reasoning |
| `fact_grade` | one grade | sample, grader + version, judge model, score, passed, details, `is_latest` |
| `fact_run` | one run | suite version, config and config version, environment, duration, load time, samples (`samples_ok` still counted, `samples_replaced` superseded/invalid, `samples_failed` error), tokens, energy, VRAM peak |
| `dim_model` | model | family, developer (+ country), architecture, total/active params, context, modalities, license |
| `dim_config` | config (one per `configs/<name>.yaml`) | current version, number of versions, display label (its model variant), status (preferred / archived / test / active) and its note, and the current version's model, quant, variant, engine + build, context |
| `dim_config_version` | one exact setup of a config (v1, v2 ...) | config, version, is_current, model, quant, variant, engine + build, context, sampling, argv, imported or not |
| `dim_task` / `dim_task_version` | question / one version of it | category, title, old name (`aka`), prompt, reference answer, grader spec, harness |
| `dim_suite_version` | exact question set | suite, version, description, reps, generation params, number of questions |
| `dim_collection` | collection member | collection, position, member suite and its current version |
| `dim_environment` | machine state | host, kernel, CPU, RAM, GPU, driver, power limit, CUDA |
| `dim_grader` | grader version | grader kind: automatic, llm, human, imported |
| `dim_date` | day | week, month |

The primary grade in `fact_answer` is the first grader in the task's spec that has a grade (latest version),
the same rule `evalkit report` uses.

## Tables (normalized)

| Table | What |
|---|---|
| `sample` | every answer: request, raw response, answer, reasoning, timings, resource measurements, `extra` (harness records) |
| `grade` | every grade (deterministic, judge, human, imported original) with its grader version |
| `run` | one `evalkit run` of one plain suite (or an import): suite, `suite_version_id`, `collection` (when started through one), config, environment, argv, git commit; `evalkit_dirty` 1 when evalkit's code had uncommitted changes (NULL: not recorded, before 2026-12-15) and `evalkit_diff_sha`, a hash of those changes (`evalkit/code_state.py`) |
| `task_version` | a question's full content at one version (all files, prompt, reference answer); hash = content without names |
| `task`, `category`, `task_label` | the question, its category and labels (current names) |
| `suite`, `suite_version`, `suite_version_task` | a suite (`kind` suite or collection), each exact set of question versions + params it has had, and the link to those questions |
| `suite_member` | the member suites of each collection, in order |
| `config` | one config: its name (the yaml file) |
| `config_version`, `config_version_info` | one exact setup of a config: version number, resolved spec (incl. model file hashes, server build, argv), hash, is_current; and what it is (model, quant, variant, engine, imported) |
| `model`, `developer` | from `models.yaml` |
| `environment` | hardware/OS/driver snapshot per run |
| `file_hash` | cache of model file sha256s |

Exploration studies (`evalkit/explore.py`) have tables of their own, outside the star schema and the leaderboards:

| Table | One row per | Holds |
|---|---|---|
| `explore_run` | one run of a study (`explore/<name>.yaml`) | study, hash of its candidates, spec incl. probe settings, rounds, environment, git commit with `evalkit_dirty` and `evalkit_diff_sha` (as in `run`), status (running / done / interrupted / failed) |
| `explore_candidate` | one combination of the study's options in one group | group (`grp`), name, axes, `is_reference`, base config, config hash and resolved spec (argv, file hashes) |
| `explore_measure` | one probe of one candidate in one round | probe (`load`, `first`, `decode:<prompt>`, `long`, `prefill:<tokens>`, `end`, `abort`), status/error, load time, prompt/gen tokens and tok/s, draft counts, VRAM, RSS (`rss_anon_mib` own memory, `rss_file_mib` mapped files), system RAM in use, model files in the page cache (`resident_mib`, per file in `extra`), GPU power, the greedy answer text (`text`), and in `extra` the server's weight/KV buffer split |

## Measurement notes

- GPU power, energy, utilization and clock are whole-GPU readings (nvidia-smi every 0.5 s while the request runs).
  Anything else using the GPU at the same time is included; the queue runs one job at a time to keep them clean.
- Energy is GPU board power only (not CPU, RAM or the rest of the PC); for very short answers it is dominated by
  the 0.5 s sampling step.
- Imported answers (`imported = 1` in `fact_answer`, `fact_run`, `dim_config_version`) have no resource measurements.
- Config versions: a config (`config`, one per yaml) has one `config_version` per exact setup it has had: v1, v2 ...
  in the order they first ran (imported answers are versions too, `imported = 1`). Changing the yaml (args, files,
  server build) makes the next version on its first run; answers and runs point at the version that made them
  (`config_version_id`). Every sync and run start sets `config_version.is_current` = 1 on the version the yaml
  resolves to now. `fact_answer.is_newest` marks the newest ok answer per config, question version, params and rep;
  leaderboards and `evalkit report` count only those. Ok answers of an older, non-imported version have
  `fact_answer.stale` = 1, like answers whose answer format is now enforced (`structured = stale`): they keep
  counting until a rerun replaces them, then their status becomes `superseded`. Until 2026-12-14 (schema 4) each
  setup was its own `config` row; `db.split_config_versions` converted that, keeping the ids as version ids.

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
WHERE f.suite = 'core-skills' AND f.status = 'ok' GROUP BY 1, 2 ORDER BY 2, 3 DESC;

-- answers still waiting for an LLM judge
SELECT f.sample_id, f.task_id, f.config FROM fact_answer f JOIN dim_task_version t USING (task_version_id)
WHERE f.status = 'ok' AND f.score IS NULL AND t.grader_spec LIKE '%judge%';
```

Reading it from elsewhere: `sqlite3 data/evalkit.sqlite`, pandas (`pd.read_sql("SELECT * FROM fact_answer", con)`),
DuckDB (`ATTACH 'data/evalkit.sqlite' (TYPE sqlite)`), or `evalkit ui` (Datasette, with a JSON API for every view).
