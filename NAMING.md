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
- When a thing is renamed, record the old name in `tools/names_*.py`. Renaming keeps all results (names are not
  part of the version hash).

## Tasks

`<category>.<subject>`, in folder `tasks/<category>/<subject>/`.

- category: one of `math`, `reasoning`, `coding`, `instructions`, `honesty`, `vision`, `writing`, `knowledge`,
  `agent` (multi-turn with tools), `hard_coding` (single-shot, large), `long_context`, `censorship`, `web_research` (looking a
  fact up on saved websites; the subject starts with the site: `shop_…`, `town_…`, `docs_…`, `wikipedia_…`).
  Add a category to `CATEGORY_TEXT` and to one of the `CATEGORY_GROUPS` (the leaderboard columns) in
  `evalkit/catalog.py` when a new kind of task appears.
- subject: what is asked, 2-6 words: `semver_compare`, `fake_premise_invented_treaty`, `fix_inventory_order_bugs`.
- Labels: the category plus topic words (`combinatorics`, `dutch`), lowercase with `_` between words. Labels
  never name a suite: suites list their tasks.
- Each question exists once. A suite that needs it, also with other settings, references it; never copy it.
- The answer key is named for who reads it: `expected`, what `exact` compares an answer against, and `reference`,
  prose the judge is shown. Not `golden`, which meant both until schema 8 and stays only as the database column
  `task_version.golden`.

## Suites

`<kind of task>-<what is asked>`: `short-math`, `agent-small-repos`, `contract-recall-1000-clauses`. The name says what
the tasks are, never where they came from or their settings (reply budget, seed). Words that say nothing about the
content (`core`, `quality`, `all`) don't go in a suite name.

One suite holds one kind of task. Tasks of one kind that need different params are separate suites, named for their
content (`hard-python-regex-json-tilings`, `hard-python-strings-literals`). The suites of a collection share the
start of their name (`short-…`, `agent-…`): the dashboard groups them by it. A collection is named for what it
combines (`short-questions`, `agent-coding`, `hard-tasks`); `full-benchmark` combines every graded suite, except those of
categories kept apart from the skills (`catalog.APART`).

The pages show a suite by its description up to the first sentence end or ` (`, so that part must tell it apart from
every other suite.

## Configs

`<model>-<size>[-<variant>]-<weights quant>[-<serving details>]`, most important first:
`qwen4-35b-a3b-iq4xs-ngram-iq4nl-ram`, `prelude-9b-sft-v0.2-q8-think`, `gemma-4-26b-a4b-q4km-mtp`.
Answers imported from elsewhere go under the config that reproduces their setup (same model files, server entry and
sampling), with what differed recorded in that config's `imported:` block; their rows are marked imported. Only when
no such config exists: `<model>-imported-<yyyy-mm>`, described under `imported_configs` in `models.yaml`.

## Studies

`explore/<model>-<quant>[-<question>].yaml`: a study tunes one model variant, so its name says the quant when the
model has more than one: `qwen4-35b-a3b-iq4xs-engines`, `qwen3.8-flash-next-expert-cache`. Checked by
`evalkit lint` like configs (lowercase words joined by `-`, no history names). A study's groups are named for the engine or base setup they compare (`llama`, `strata`, `akf-kv4`); an axis, an
option and a level are named for what they change (`table`, `moe_cache`, `2g`). Quote a level named `on`, `off`,
`yes`, `no` or a number: yaml turns it into true/false or a number, and lint rejects that.

## Parallel tests

`parallel/<model>[-<quant>]-<question>.yaml`: how engines hold up with several requests at once, named for the model and
for what the configs differ in: `qwen4-35b-a3b-engines`, `qwen3.8-27b-q4km-drafters`. Checked by `evalkit lint` like
studies. Say "parallel test" (never "load test": load means loading a model), "level" for the number of requests at
once and "workload" for the kind of request. A workload is named for what is sent, in one word: `chat`, `long`.

## Harnesses

`harnesses/<name>/`: what the model works on or does, in two words: `project_agent`, `single_program`, `document_recall`,
`web_research`. Never a date, a round or a version: git keeps those. A saved website is named for what it is: `shop`, `town`.

## Graders

Grader type names say where the grade comes from: `exact`, `value`, `python_tests`, `judge`,
`original_grade` (copied from the harness that first produced the answer), `harness_cases`.
Each type's options (`field`, `all`, `pattern`, `rubric`, ...) are listed in `GRADERS` in `evalkit/specs.py` and checked
by `evalkit lint`.

A grade is stored under a grader name: the type itself, except `judge`, whose grades are stored as `judge_cc`
(a Claude Code session). Grades stored as `judge` are from before that name.

A grader version is `<grader name>@<hash8>`: `exact@1a2b3c4d`, `judge_cc@5e6f7a8b`. It says nothing else (no
dates, rounds or suffixes): a correction is a `grade_override` row, not a new version. An imported
`original_grade` keeps the name of the file it came from. Versions from before this rule
(`<hash12>-<hash8>`, `j-…`, `cc-…`, `+fix…`, `+r…`) stay on the grades that have them.
