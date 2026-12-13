# evalkit design

A small benchmark framework for local LLMs (and anything with an OpenAI-compatible endpoint).
Everything lands in one SQLite database, so results can be queried, compared, regraded and later shown in a frontend.

## Goals

1. Tests are easy to add and edit: one folder per task, plain YAML plus optional files.
2. Golden answers and every run are stored: raw request, raw response, timings, memory.
3. Grading is separate from generation and can be recomputed at any time (bug in a grader -> `regrade`).
4. Curated suites select tasks by label; suites can include other suites (supersets), and work is never repeated:
   a sample is keyed by task version + config + generation params + repetition, not by suite.
5. Every variable that could change a result is captured: model file hashes, server build, full command line,
   sampling, hardware/driver state.
6. Graders: deterministic (exact, numeric, regex, code tests), LLM judge (Claude), and human.
7. A frontend can be added later on top of the same database (Datasette works from day 1).

## Concepts

| Concept | Where | Identity |
|---|---|---|
| Task | `tasks/**/<id>/task.yaml` (+ files) | `id` in the YAML; **version = sha256 of all files in the folder** |
| Suite | `suites/<name>.yaml` | name; resolved to a set of task ids + generation params |
| Config | `configs/<name>.yaml` | name; **fingerprint = hash of the resolved spec** (incl. file hashes, server version) |
| Environment | captured at run time | hash of the hardware/software snapshot |
| Run | one `evalkit run` invocation | id |
| Sample | one model answer | `(task_version, config, params_hash, rep)` - unique for successful samples |
| Grade | one score for one sample by one grader | `(sample, grader, grader_version)`; regrades add rows |

### Task versions
Editing any file in a task folder creates a new version on the next `evalkit sync`. Old samples stay linked to the
version they actually ran. Reports use the current version by default (`--all-versions` to include old ones).

### Superset suites and reuse
A suite has a task selection and generation params (`max_tokens`, `reasoning_effort`, sampling overrides).
`reps` is NOT part of the sample key: rep 1 and 2 from a 2-rep suite are reused by a 3-rep suite.
Rule of thumb: keep generation params identical across a family of suites (quick, standard, full) and vary only the
selection and reps; then every larger suite reuses everything the smaller one already ran.

### Configs
A config describes how answers are produced:
- `endpoint.type: llama-server`: evalkit starts the binary with the given args, on its own port, and stops it afterwards.
- `endpoint.type: openai`: an already running OpenAI-compatible endpoint (llama-swap, vLLM, remote API).
The fingerprint includes sha256 of every `.gguf` referenced (cached; known hashes from `~/llm/models*.txt` are used),
`llama-server --version`, the full argv and the sampling defaults. Changing any of these makes a new config row.

### Graders
Graders are registered Python classes; `grader_version` = hash of the grader's source (plus, for the judge, the
judge model, effort, prompt template and schema). A grade row stores score (0..1), passed (bool), details (JSON),
and for judges the raw judge response, token usage and cost.

- `exact`, `numeric`, `regex`, `contains`: deterministic, run automatically after generation.
- `python_tests`: extracts the last ```python block, runs the task's `tests.py` against it under resource limits and an
  import allow-list; score = fraction of tests passed.
- `judge`: Claude (default `claude-opus-5-5`, effort `high`) with the task's rubric and the golden/reference answer,
  structured JSON output. Blind: the judge never sees the model or config name. Not run automatically (it costs
  money): `evalkit grade --judge`, optionally `--batch` (Message Batches API, half price, results within ~1 h).
- `human`: `evalkit human` walks through ungraded samples and stores your score.

## Database
See `evalkit/db.py` for the schema. Main views:
- `v_grade_latest`: newest grade per (sample, grader name).
- `v_sample`: sample + task + config + latest grade, one row per sample - what reports and the frontend read.

## Commands
```
evalkit sync                       # load tasks/suites/configs, register new task versions
evalkit list tasks|suites|configs
evalkit run -s SUITE -c CONFIG [--reps N] [--dry-run]
evalkit grade [--judge] [--batch] [--suite S]     # grade samples missing a current-version grade
evalkit regrade --grader NAME [--suite S]          # force a new grade row with the current grader
evalkit human [--suite S]
evalkit report -s SUITE [-c CONFIG ...] [--by label|task]
evalkit show SAMPLE_ID
```
