# evalkit

Benchmarks for the local LLMs on the desktop: versioned tasks, suites, configs and graders, all results in one
SQLite database (`data/evalkit.sqlite`). Design and concepts: [DESIGN.md](DESIGN.md).
Tables, query views and example SQL: [SCHEMA.md](SCHEMA.md). Naming rules: [NAMING.md](NAMING.md).

## Quick start

```bash
cd ~/bench/evalkit
uv sync --extra judge --extra ui        # once
.venv/bin/evalkit list suites
.venv/bin/evalkit run -s speed-memory -c qwen4-35b-a3b-q4kxl-ngram-iq4nl-ssd
.venv/bin/evalkit run -s quality-easy -c gemma-4-26b          # llama-swap configs need `systemctl --user start llama-swap`
.venv/bin/evalkit judge status                         # answers waiting for an LLM judge
.venv/bin/evalkit judge export [-s SUITE]              # blind batch -> data/judge/<batch>/items.md (graded in Claude Code)
.venv/bin/evalkit judge import data/judge/<batch> --model claude-opus-5-5
.venv/bin/evalkit report -s quality-easy --by label
.venv/bin/evalkit ui                                   # Datasette on 127.0.0.1:8001
```

## Adding a task

Make a folder under `tasks/<area>/<id>/` with a `task.yaml`:

```yaml
id: r_example              # unique
title: ...
labels: [reasoning, math]  # free-form; suites select on these
difficulty: easy           # easy | medium | hard
answer_format: answer_line # optional: ask for a final "ANSWER: ..." line
prompt: ...                # or prompt_file: prompt.md
golden: 42                 # or golden_script: golden.py (prints JSON on its last line)
grader: {type: exact}      # exact | numeric | regex | contains | python_tests | judge | human | none, or a list
```

Then `evalkit sync`. Editing any file in the folder makes a new task version; old results stay attached to the old one.

## Rules

- Keep generation `params` identical across a suite family (pipeline-check < quality-easy < quality-all) so larger suites reuse samples.
- Never edit results by hand. A grader fix = new grader version = `evalkit grade` adds new grade rows.
- One GPU job at a time: check `tmux ls` / `nvidia-smi` before a run.
- LLM judging goes through a Claude Code session (judge export/import), not an API key. The grader writes one
  JSON line per item to `grades.jsonl` and never opens `key.json` (it maps items to models).
  The API judge (`evalkit grade --judge`) still exists but is not used.
- Grades are append-only. To correct one, add a row with grader_version `<old>+fixN`; the latest row wins.

## The November head-to-head in evalkit

- `core-skills` (was round 1): 34 tasks generated from `~/bench/llm-eval/h2h.py` by `tools/history/h2h_round1.py`.
  `tools/selftest_core_skills.py` checks the graders; `tools/agreement.py` compares evalkit's grades with the
  original ones. Text-only models run `core-skills-text`.
- `hard-coding-32k`, `hard-coding-oneshot-64k`, `hard-coding-64k` (were rounds 2 and 3): harness tasks that run the
  original scripts in `harnesses/h2h/` (patches in `PATCHES.md`), ported by `tools/port_hard_coding.py`.
- The original answers are configs `<model>-imported-2026-11`, with their grades as grader `original_grade`.
