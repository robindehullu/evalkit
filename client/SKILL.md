---
name: evalkit
description: Work with evalkit, a benchmark of local LLMs, from any device over SSH to the machine it runs on. Use when the user asks how a local model scored or how fast it runs there, which local model is best, to compare models or configs, to read answers or reports, to check, fill or pause the benchmark queue, to open the evalkit dashboard, or to add a task, model or config to evalkit. For grading answers that wait for a judge, use evalkit-judge.
---

# evalkit from a client device

evalkit lives on one machine, the **host**: the code, the model servers and the one database with every result. A
client, such as a laptop, has no copy of the results and needs no install. It runs commands on the host over SSH.

Two values differ per user. Replace them in every command below:

| Placeholder | Meaning |
|---|---|
| `<host>` | the host's SSH alias or `user@address` |
| `<repo>` | the evalkit checkout on the host, such as `~/evalkit` |

Look for them in the user's own instructions or memory (a line such as "evalkit: host `gpu-box`, repo `~/evalkit`" in
`~/.claude/CLAUDE.md`). If they are not there, ask the user and offer to save that line. Never write them into this file.

**On the host itself** (`<repo>/data/evalkit.sqlite` exists), drop the `ssh` part of every command, and follow the
repo's `CLAUDE.md`.

## Connect

```bash
ssh <host> 'cd <repo> && .venv/bin/evalkit list suites'
```

- No answer: the host may be off or its address may have changed. Tell the user; don't guess at other hosts.
- Use `.venv/bin/evalkit` with its path: it is not on the `PATH`.

The examples below leave out `ssh <host> 'cd <repo> && …'` and write `evalkit` for `.venv/bin/evalkit`.

## What you may do

| | Commands |
|---|---|
| **Freely**: these change nothing | `list`, `report`, `show`, `corrections`, `lint`, `judge status`, `migrate --status`, `run … --dry-run`, `explore <study> --report`, `explore <study> --adopt <group>`, `parallel <test> --report`, `parallel <test> --dry-run`, the queue's `list`, `sqlite3 -readonly` |
| **When the user asked for it** | adding, postponing, requeueing or cancelling a queue item; grading; editing tasks, suites or configs |
| **Ask first, every time** | `queue start`, or resuming a queue that is paused (the waiting items then take the GPU); starting or stopping a model server; `explore --survey`; `migrate` |
| **Never** | `evalkit run`, `explore` or `parallel` by hand for a real run (use the queue); changing the database with SQL; copying the live database file; making the dashboard reachable on the network |

The GPU is shared: a benchmark or another program may be using it. Look at `nvidia-smi` and the queue before you
propose a run.

## Read results

```bash
evalkit list suites                      # what is measured; collections are at the end
evalkit list configs                     # the models, each as a named way to run it
evalkit report -s short-questions            # one suite or collection; --by task | category | suite | label
evalkit show <answer id>                 # one answer in full, with its grades
```

For a ranking, ask the `leaderboard` view. Send SQL through stdin, so that it needs no extra quoting:

```bash
ssh <host> 'sqlite3 -readonly -box <repo>/data/evalkit.sqlite' <<'SQL'
SELECT config, answers, expected, ROUND(score, 3) AS score, ROUND(pass, 3) AS pass
FROM leaderboard WHERE scope = 'short-questions' ORDER BY score DESC;
SQL
```

For anything else, query the view `fact_answer` (one row per answer: `config`, `suite`, `task_id`, `score`, `passed`,
`gen_tps`, `vram_peak_mib`, `content`) **with `WHERE counts`**. Without it you also count replaced, invalid and
out-of-date answers. The other views and more example queries are in `SCHEMA.md`.

Before you draw a conclusion:

- **Compare the same questions.** In `leaderboard`, `expected` is how many answers the config should have. When it
  differs between two configs, some questions are n/a for one of them (no vision, too little context), so their
  scores are over different questions. Compare on a suite both can take, or read `expected` before ranking.
- **Look for missing answers.** `answers` below `expected` means the suite is not finished for that config.
- **Don't add up `--by label` rows.** A task has several labels, so its answers appear in several rows.
- **Small differences mean little.** Most suites ask each question 2 or 3 times. Give the number of answers with the
  score.
- **Some suites don't measure quality.** `speed-memory` measures speed and memory, and has no grades.

**Several requests at once** is a separate measurement, a parallel test (`parallel/<test>.yaml` in the repo), and not in
`leaderboard`. `evalkit parallel <test> --report` gives tokens/s in all and per request at each level. Its level 1 is
not the config's normal speed: that server was set up for the highest level.

## The queue

Every real run goes through the queue, which runs one item at a time. Its command depends on the evalkit version, so
**run `evalkit --help` first** and see whether it lists `queue`:

| To | `queue` is listed | `queue` is not listed |
|---|---|---|
| see the items and the worker | `evalkit queue list` | update evalkit: the queue is only under `evalkit queue` |
| add a run | `evalkit queue add -s <suite> -c <config>` | update evalkit |
| add a parallel test | `evalkit queue add -p <test>` | update evalkit |
| set one item aside, put it back in line, or cancel it | `evalkit queue postpone <id>`, `requeue <id>`, `cancel <id>` | update evalkit |
| let the running suite finish and start nothing new | `evalkit queue pause` | update evalkit |
| stop the queue after one item, or at the end | `evalkit queue add --pause [--after <id>]` | update evalkit |
| let the queue go on (ask first) | `evalkit queue resume` | update evalkit |

To add a run:

1. `evalkit run -s <suite> -c <config> --dry-run` shows how many answers are still to run. At 0, there is nothing to
   queue.
2. `git status --short`. If `evalkit/`, `dashboard/` or `harnesses/` have uncommitted changes, tell the user before
   you go on: the run would be recorded under the wrong code. Do the same for the configs, which are in the folder that
   `[files] dir` in `site.local.toml` names (its own git repo), else in `configs/`.
3. Add the item, then list the queue. Adding starts the worker by itself unless the queue is paused. If the list
   says the queue is paused, or that a worker is needed, nothing starts: say so, and ask whether to resume the
   queue or start the worker (`evalkit queue start`).

The machine can power off at a pause: `evalkit queue add --pause --poweroff`, or `evalkit queue poweroff <id>` for a pause
that is there. Both ask for the sudo password, so never run them yourself and never ask for the password: give the user
the command to run in a terminal (`ssh -t`), or point them to the power button on the pause in the dashboard's Runs tab.

An item's output is in `data/logs/queue-item-<id>.log`. Postponing or stopping a run keeps the answers made so
far. If `evalkit queue --help` lists `hold` and `release`, that evalkit is older than these names: update it.

## The dashboard

It listens only on the host itself, on purpose, because its queue buttons control the GPU. Open a tunnel from the
client, then go to http://127.0.0.1:8002 (8002 is the default; the host's `site.toml` or `site.local.toml` sets it):

```bash
ssh -N -L 8002:127.0.0.1:8002 <host>
```

If the tunnel works but the page doesn't load, the dashboard is not running. Offer to start it on the host, in tmux
so that it keeps running after you disconnect:

```bash
ssh <host> 'tmux new-session -d -s evalkit-dashboard -c <repo> ".venv/bin/evalkit dashboard"'
```

To let the user read how a model answered and why it got its score, link the Results tab:
`http://127.0.0.1:8002/#results/<suite>/<task id>?config=<config>` (leave out parts from the right for a whole suite).

Reading needs no login. The queue buttons ask for the token in `data/dashboard-token` on the host. Let the user read
it and paste it into the page; don't print it in the chat.

## Change evalkit

Adding a task, model or config, or changing code, is work in the repo on the host. Best is a Claude Code session
there (`ssh -t <host>`, then `claude` in `<repo>`), because it loads the repo's rules by itself. For a small
edit over SSH, read these on the host first:

- `CLAUDE.md`: the rules, always.
- `DESIGN.md`, "Choosing a grader", before writing a task: automatic grading by default, the judge only for the most
  critical questions.
- `README.md`, "Adding a task" or "Step 1: find the best way to run a model": the steps.
- `NAMING.md`: the names.

Editing a task or a config's setup makes a new version. Its earlier answers then count as out of date and run again,
which can take hours of GPU time. Say so before you edit. A new build of the engine keeps the version and its answers
(`evalkit set-aside` for a build shown to be wrong, or for runs whose speed was distorted):
README.md, "Step 1: find the best way to run a model".

## Grading

`evalkit judge status` shows what waits for a judge. Grade with the `evalkit-judge` skill, in a Claude Code session in
`<repo>` on the host (the skill lives in the repo) and never with an API key.

## This file

The source is `client/SKILL.md` in the evalkit repo. Install it on each client as `~/.claude/skills/evalkit/SKILL.md`.
Edit the source and copy it over the installed one; an edit to only the installed copy is lost at the next copy.
