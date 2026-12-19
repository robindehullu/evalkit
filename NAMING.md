# Naming rules

Every name in evalkit should say what the thing is, so someone who never saw the history can read a report.
`evalkit lint` checks the rules that a script can check; the rest is for review.

## General

- Lowercase ASCII. Words joined with `-` in suite and config names, with `_` inside task subjects.
- Name the content, not the history: no `round1`, `r1_`, `v2`, `new`, `legacy`, `test2`, `final`, `a`/`b`.
  A date is fine when the date *is* the content (`...-imported-2026-11`).
- No single-letter prefixes or codes (`r_`, `c_`, `xl`, `nl`) unless they are the real name of the thing
  (`q4kxl` is the name of a quant).
- Every task has a `title`, every suite and config a `description`, written for someone new.
- When a thing is renamed, record the old name: tasks carry `aka: <old id>` in task.yaml; suites and configs list
  it in `tools/names_*.py`. Renaming keeps all results (names are not part of the version hash).

## Tasks

`<category>.<subject>`, in folder `tasks/<category>/<subject>/`.

- category: one of `math`, `reasoning`, `coding`, `instructions`, `honesty`, `vision`, `writing`, `knowledge`,
  `agent` (multi-turn with tools), `hard_coding` (single-shot, large), `long_context`.
  Add a category to `CATEGORIES` in `evalkit/lint.py` when a new kind of task appears.
- subject: what is asked, 2-6 words: `semver_compare`, `fake_premise_list_fastsort`, `fix_inventory_orders`.
- Labels: the category plus topic words (`combinatorics`, `dutch`), lowercase with `_` between words. Labels
  never name a suite: suites list their tasks.
- Each question exists once. A suite that needs it, also with other settings, references it; never copy it.
- The answer key is named for who reads it: `expected` (or `expected_script`), what `exact` and `numeric` compare an
  answer against, and `reference`, prose the judge is shown. Not `golden`, which meant both until schema 8 and stays
  only as the database column `task_version.golden`.

## Suites

`<what it measures>[-<scope>][-<budget>]`: `core-skills`, `core-skills-text`, `quality-easy`, `speed-memory`,
`hard-coding-64k`. The budget part is the reply/context budget when two suites differ only by it.

Small blocks are named `<group>-<part>` (`core-math`, `core-honesty`); collections name what they combine
(`core-skills`, `hard-coding`, `everything-text`).

## Configs

`<model>-<size>[-<variant>]-<weights quant>[-<serving details>]`, most important first:
`qwen4-35b-a3b-iq4xs-ngram-iq4nl-ram`, `prelude-9b-sft-v0.2-q8-think`, `gemma-4-26b-a4b-q4km-mtp`.
Answers imported from elsewhere go under the config that reproduces their setup (same model files, server entry and
sampling), with what differed recorded in that config's `imported:` block; their rows are marked imported. Only when
no such config exists: `<model>-imported-<yyyy-mm>`, described under `imported_configs` in `models.yaml`.

## Studies

`explore/<model>-<quant>[-<question>].yaml`: a study tunes one model variant, so its name says the quant when the
model has more than one: `qwen4-35b-a3b-iq4xs-engines`, `qwen3.8-flash-next-expert-cache`. Studies that mixed quants
before that rule are in `explore/history/` (their runs and reports stay in the database). Checked by `evalkit lint` like configs (lowercase words joined by
`-`, no history names). A study's groups are named for the engine or base setup they compare (`llama`, `strata`, `akf-kv4`); an axis, an
option and a level are named for what they change (`table`, `moe_cache`, `2g`). Quote a level named `on`, `off`,
`yes`, `no` or a number: yaml turns it into true/false or a number, and lint rejects that.

## Graders

Grader type names say where the grade comes from: `exact`, `python_tests`, `judge`, `human`,
`original_grade` (copied from the harness that first produced the answer), `harness_cases`.
Each type's options (`field`, `all`, `pattern`, `rubric`, ...) are listed in `GRADERS` in `evalkit/specs.py` and checked
by `evalkit lint`.

A grade is stored under a grader name: the type itself, except `judge`, whose grades are stored as `judge_cc`
(a Claude Code session) or `judge_api` (the API). Grades stored as `judge` are from before that split.

A grader version is `<grader name>@<hash8>`: `exact@1a2b3c4d`, `judge_cc@5e6f7a8b`. It says nothing else (no
dates, rounds or suffixes): a correction is a `grade_override` row, not a new version. `human` grades are `human`,
and an imported `original_grade` keeps the name of the file it came from. Versions from before this rule
(`<hash12>-<hash8>`, `j-…`, `cc-…`, `+fix…`, `+r…`) stay on the grades that have them.
