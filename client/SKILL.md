---
name: evalkit
description: Work with evalkit, Robin's benchmark of local LLMs, from any device over SSH to the desktop. Use when Robin asks how a local model scored or how fast it runs on the desktop, which local model is best, to compare models or configs, to read answers or reports, to check, fill or pause the benchmark queue, to open the evalkit dashboard, or to add a task, model or config to evalkit. For grading answers that wait for a judge, use evalkit-judge.
---

# evalkit from a client device

evalkit lives only on the desktop, in `~/bench/evalkit`: the code, the model servers and the one database with every
result. A client (the MacBook, the Legions) has no copy of the results and needs no install. It runs commands there
over SSH.

**On the desktop itself** (`~/bench/evalkit/data/evalkit.sqlite` exists), drop the `ssh` part of every command, and
follow the repo's `CLAUDE.md`.

## Connect

```bash
ssh desktop 'cd ~/bench/evalkit && .venv/bin/evalkit list suites'
```

- No `desktop` alias, or it points to an old address: use `robindehullu@192.168.0.103`. The current address is in the
  shared memory note `devices.md`.
- No answer: the desktop may be off or the address may have changed. Tell Robin; don't guess at other hosts.
- Use `.venv/bin/evalkit` with its path: it is not on the `PATH`.

The examples below leave out `ssh desktop 'cd ~/bench/evalkit && …'` and write `evalkit` for `.venv/bin/evalkit`.

## What you may do

| | Commands |
|---|---|
| **Freely**: these change nothing | `list`, `report`, `show`, `corrections`, `structured`, `lint`, `judge status`, `migrate --status`, `run … --dry-run`, `explore <study> --report`, `explore <study> --adopt <group>` (without `--write`), the queue's `list`, `sqlite3 -readonly` |
| **When Robin asked for it** | adding, pausing, resuming or cancelling a queue item; grading; editing tasks, suites or configs (`explore <study> --adopt <group> --write` too) |
| **Ask first, every time** | `queue start`, or releasing a paused queue (the waiting items then take the GPU); starting or stopping a model server; `explore --survey`; `migrate` |
| **Never** | `evalkit run` by hand for a real run (use the queue); changing the database with SQL; copying the live database file; making the dashboard reachable on the network |

The GPU is shared: a benchmark, a game stream or Isaac may be using it. Look at `nvidia-smi` and the queue before you
propose a run.

## Read results

```bash
evalkit list suites                      # what is measured; collections are at the end
evalkit list configs                     # the models, each as a named way to run it
evalkit report -s core-skills-text       # one suite or collection; --by task | category | suite | label
evalkit show <answer id>                 # one answer in full, with its grades
```

For a ranking, ask the `leaderboard` view. Send SQL through stdin, so that it needs no extra quoting:

```bash
ssh desktop 'sqlite3 -readonly -box ~/bench/evalkit/data/evalkit.sqlite' <<'SQL'
SELECT config, answers, expected, ROUND(score, 3) AS score, ROUND(pass, 3) AS pass
FROM leaderboard WHERE scope = 'core-skills-text' ORDER BY score DESC;
SQL
```

For anything else, query the view `fact_answer` (one row per answer: `config`, `suite`, `task_id`, `score`, `passed`,
`gen_tps`, `vram_peak_mib`, `content`) **with `WHERE counts`**. Without it you also count replaced, invalid and
out-of-date answers. The other views and more example queries are in `SCHEMA.md`.

Before you draw a conclusion:

- **Compare the same questions.** In `leaderboard`, `expected` is how many answers the config should have. When it
  differs between two configs, some questions are n/a for one of them (no vision, too little context), so their
  scores are over different questions. Pick a scope that both can take, such as `core-skills-text`.
- **Look for missing answers.** `answers` below `expected` means the suite is not finished for that config.
- **Don't add up `--by label` rows.** A task has several labels, so its answers appear in several rows.
- **Small differences mean little.** Most suites ask each question 2 or 3 times. Give the number of answers with the
  score.
- **Some suites don't measure quality.** `pipeline-check` and `harness-check` test evalkit itself. `speed-memory`
  measures speed and memory, and has no grades.

## The queue

Every real run goes through the queue, which runs one item at a time. Its command depends on the evalkit version, so
**run `evalkit --help` first** and see whether it lists `queue`:

| To | `queue` is listed | `queue` is not listed |
|---|---|---|
| see the items and the worker | `evalkit queue list` | `.venv/bin/python -m evalkit.runqueue list` |
| add a run | `evalkit queue add -s <suite> -c <config>` | `.venv/bin/python -m evalkit.runqueue add -s <suite> -c <config>` |
| pause, resume or cancel one item | `evalkit queue pause <id>` | `.venv/bin/python -m evalkit.runqueue pause <id>` |
| let the running suite finish and start nothing new | `evalkit queue hold` | `.venv/bin/python -m evalkit.runqueue pause` (no id) |
| let the queue go on (ask first) | `evalkit queue release` | `.venv/bin/python -m evalkit.runqueue resume` (no id) |

To add a run:

1. `evalkit run -s <suite> -c <config> --dry-run` shows how many answers are still to run. At 0, there is nothing to
   queue.
2. `git status --short`. If `evalkit/`, `dashboard/`, `harnesses/` or `configs/` have uncommitted changes, tell Robin
   before you go on: the run would be recorded under the wrong code.
3. Add the item, then list the queue. Adding starts the worker by itself unless the queue is on hold. If the list
   says the queue is on hold, or that a worker is needed, nothing starts: say so, and ask whether to release the
   queue or start the worker (`evalkit queue start`).

An item's output is in `data/logs/queue-item-<id>.log`. Pausing keeps the answers made so far.

## The dashboard

It listens only on the desktop itself, on purpose, because its queue buttons control the GPU. Open a tunnel from the
client, then go to http://127.0.0.1:8002:

```bash
ssh -N -L 8002:127.0.0.1:8002 desktop
```

If the tunnel works but the page doesn't load, the dashboard is not running. Offer to start it on the desktop, in tmux
so that it keeps running after you disconnect:

```bash
ssh desktop 'tmux new-session -d -s evalkit-dashboard -c ~/bench/evalkit ".venv/bin/python dashboard/server.py"'
```

Reading needs no login. The queue buttons ask for the token in `data/dashboard-token` on the desktop. Let Robin read it
and paste it into the page; don't print it in the chat.

## Change evalkit

Adding a task, model or config, or changing code, is work in the repo on the desktop. Best is a Claude Code session
there (`ssh -t desktop`, then `claude` in `~/bench/evalkit`), because it loads the repo's rules by itself. For a small
edit over SSH, read these on the desktop first:

- `CLAUDE.md`: the rules, always.
- `README.md`, "Adding a task" or "Adding a model": the steps.
- `NAMING.md`: the names.

Editing a task or a config's setup makes a new version. Its earlier answers then count as out of date and run again,
which can take hours of GPU time. Say so before you edit. A new build of the engine is the exception when a study shows
it gives the same predictions: README.md, "A new build of the engine".

## Grading

`evalkit judge status` shows what waits for a judge. Grade with the `evalkit-judge` skill, in a Claude Code session and
never with an API key. Its commands also run on the desktop.

## This file

The source is `client/SKILL.md` in the evalkit repo. The installed copy, `~/.claude/skills/evalkit/`, reaches every
device through the Syncthing folder `claude-skills`. Edit the source and copy it over the installed one; an edit to
only the installed copy is lost at the next copy.
