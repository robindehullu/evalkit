# evalkit

Benchmarks for the local LLMs on the desktop: versioned tasks, suites, configs and graders, all results in one
SQLite database (`data/evalkit.sqlite`). Design and concepts: [DESIGN.md](DESIGN.md).

## Quick start

```bash
cd ~/bench/evalkit
uv sync --extra judge --extra ui        # once
.venv/bin/evalkit list suites
.venv/bin/evalkit run -s perf -c qwen4-xl-nl-ssd
.venv/bin/evalkit run -s quick -c gemma-4-26b          # llama-swap configs need `systemctl --user start llama-swap`
.venv/bin/evalkit grade -s quick --judge [--batch]     # Claude judge; needs ANTHROPIC_API_KEY in ~/.config/evalkit/env
.venv/bin/evalkit report -s quick --by label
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

- Keep generation `params` identical across a suite family (smoke < quick < standard) so larger suites reuse samples.
- Never edit results by hand. A grader fix = new grader version = `evalkit grade` adds new grade rows.
- One GPU job at a time: check `tmux ls` / `nvidia-smi` before a run.
- Judge credentials live only in `~/.config/evalkit/env` (chmod 600), never in the repo.
