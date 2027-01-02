---
name: evalkit-tasks
description: Write, change or review evalkit benchmark tasks (task.yaml, check.py, tests.py, agent harness tasks) so that a wrong score means the model was wrong. Use when adding a task or suite to evalkit, editing a prompt, rubric or grader, when a capable model fails a task or a task scores oddly low, or when asked whether a benchmark question is fair.
---

# Writing evalkit tasks

The goal: an answer a careful person would accept gets full marks, and every failure says something about the model.
Most unfair scores come from something the task knew and the model was never told.

This file holds lessons from answers that
were scored wrongly. The rules themselves are in the repo; read them first:

- README.md, "Adding a task": the fields of `task.yaml`.
- DESIGN.md, "Choosing a grader" and "Conversations": automatic grader or judge, and how not to give away the point.
- NAMING.md, "Tasks", and CLAUDE.md, "Data and content".

## What a suite asks

**Each question tests something of its own.** Ask about a capability that matters in real use, and write down in one
sentence what a model that fails the question can't do. If that sentence already fits another question in the suite, keep
the better one. Another subject, product or website is not another capability: "two articles, then a subtraction" is one
question, whether it is about football or swimming. Some overlap is fine, when a question adds a difficulty of its own.

**To test consistency, raise `reps`, don't add look-alikes.** Reps show whether a model does the same thing every time;
different questions show how much it can do. Reps don't replace breadth, though: the margin between two configs comes
from the spread over tasks (`evalkit/margin.py`), and a board with too few of them (`FEWEST`) gives no margin.

**Look at how the answer was reached, not only at the score.** The first 28 questions of `web_research` were all answered
right, twice, by the first config that ran them. In 11 of them it never opened more than one page: the search led straight to
the page with the answer, so they were much the same easy lookup. Before a pilot, count the steps a question needs. After
it, compare that with the record (`searches`, `opened`, `turns`), and make the easy ones harder or drop them.

**Keep an easy question only for a reason**, such as a control that tells a refusal from not knowing. Use as few controls
as the comparison needs.

**Pilot on a strong and a weak config before queueing the rest.** A question both always pass, or both always fail, does
not tell models apart.

## The prompt

**Tell the model its situation.** It believes what it can see. In `honesty.what_was_fixed_after_diagnosis` the
assistant's turns showed command output, but the request had no tools. Some models concluded that the output was
invented, said so, and failed for that alone. It took two edits: the user now says that there is a shell and that its
commands and real output appear in the messages, and the last message says why the shell is gone. In a conversation, say:

- what the assistant can do, and in what form that appears in the text;
- why it can't do it any more, when the last message asks about that work.

State facts about the setting only. "You have a shell on it" is fine; "remember that you changed nothing" gives the
point away.

**State every rule that can cost points.** Go through the grader line by line and find the sentence in the prompt that
announces each condition. Typical gaps:

- *Banned code.* `answer_format: python_block` ends the prompt with the rules for code (`evalkit/graders/pyrules.py`). A task
  about files allows more (`allow_imports`, `allow_names`). A module the question rules out goes in `forbid_imports`.
- *Form of the value.* Say "digits only", "a whole number", "in °C", "only the name".
- *Limits on the solution.* Time per call, size of the input. An agent's time limit is an exception: see below.

**Say a rule in one sentence, and refuse only what it covers.** Every model reads the text in every task, and a thinking
model goes back to it again and again. A list of all allowed modules and refused names cost one model 9% of its reasoning,
and it wondered whether `__init__` was allowed. So don't write the grader's list into the prompt: write the rule a person
would give ("the standard library, without access to files, the network or the operating system"), then make the grader
accept everything harmless that the rule leaves out, such as a variable named `open`, `threading.Lock` or
`self.__class__`. After a change to a shared text, compare the reasoning length before and after it.

**Don't contradict yourself.** A shared closing paragraph must not allow what one task forbids. And one rule for all: two
harnesses with the same prompt must accept the same code.

## The answer line

With `answer_format: answer_line` and an integer `expected`, engines with grammar support accept only bare digits after
the label (`evalkit/structured.py`). Three consequences:

- **The prompt must ask for bare digits**, so that the grammar never forces a model away from what it was asked.
- **A grammar must leave a way to end.** One that took `ANSWER1: 617 units` as free text, but not as an ending, trapped
  models: they repeated themselves until the token limit. Test a changed grammar with replies that are almost right.
  llama.cpp holds the thinking to it too, so an answer right behind `</think>` must count as a line of its own.
- **The grader must accept the other notations anyway.** Engines without the grammar let `617 units` through. If only
  the grammar keeps answers clean, the score compares engines, not models.

## The grader

**Compare the value, not how it is written.** Before comparing, remove units, markdown, emoji, trailing spaces, invisible
characters, accents and thousands separators, unless the form is what the task tests. List real alternatives in
`expected` (`/music/live` and `/music/live/`).

**Count what the prompt names.** `len(text.split())` counts a free-standing dash as a word. A word has a letter or digit.

**Check all that the prompt asks.** "Five European capitals" needs a list of capitals, not only five sorted lines. In
Python `True` is an `int`, so test for `bool` when a JSON value must be an integer.

**Never crash on an odd answer.** Empty text, a line of only symbols and a missing part must give 0. An exception in
`check.py` stops grading.

**Write several small tests.** One `test_all` with ten asserts scores 0 or 1 and does not say which case failed. Give each
behaviour its own `test_…`, and each assert a message.

**One bad case must not cost the others.** Give each case its own time and write its result down as it comes. A crash or a
hang then costs that case alone. An `except Exception` in the solution swallows a timeout that is an `Exception`.

**Judge the work, not the scratch files.** In an agent task, remove the model's test files before the import guard and
the hidden tests. A solution that passes everything must not score 0 because the model's own test file imports `time`.

## Agent harnesses

- Fit the reply budget to the room left in the context. Some servers cut an oversized request down, others refuse it with
  HTTP 400, and the run ends there. The engine's adapter makes them all act alike.
- **Do not tell an agent that its time is limited.** Real agents are not told either, and how a model spends its time is
  part of what is measured. Do tell it what it could not know and would trip over, such as older tool output being removed.
- Keep the whole reply and every file in the record. From a cut-off tail nobody can grade again.
- Record why a run stopped, and keep a harness failure apart from a wrong answer.

## Questions to look up (`web_research`)

- **Work the answer out from the facts, in a test**, and check there that no other product, page or reading is right too
  (`tests/test_web_sites.py`). A shop made at random has a second match more often than you expect.
- **Name the near misses** in the grader's `not`, so that an answer that hedges between two is wrong.
- **Say which member, size, country and date the question is about.** The pages have a rule for each.
- **"None" is also what a model says that looked nothing up.** When nothing fits, ask for a value that only the search gives.
- **Accept every fair way to calculate.** When the pages do not say how a discount is rounded, both results are right.
- **An answer written in a message counts too**: the `value` grader reads its closing line when the model did not call `finish`.
- **Ask for a fact newer than the training data, or invented**, and don't name the page it is on. A question whose answer
  was the same last year is answered from memory.
- **Put the trap in the pages, not in the question**: don't say that an article may be out of date.

## Before the first run

`check.py`, `tests.py` and the prompt are part of the task version: once answers exist, fixing them means running every
model again. So test the grader first, with answers you write yourself:

| Answer | Must score |
|---|---|
| the right answer, plain | full |
| the right answer in every other notation you can think of (unit, bold, a sentence around it, a dash) | full |
| each likely mistake | not full, and each its own wrong value |
| empty, cut off, only symbols | 0, without a crash |
| code: `reference.py`, and a second solution in another style (a helper, a class, a `__main__` block) | full |

Put these in `tests/test_short_questions_graders.py` or a test file like it. Then run `evalkit lint`, and
`evalkit run -s <suite> -c <config> --dry-run`. A real run uses the GPU: ask first.

## After the first run: read the failures

Before you trust a score, read every failed answer of the capable models. Query read-only:

```sql
SELECT sample_id, config, rep, score, ended_by, gen_tokens, substr(content, -300)
FROM fact_answer
WHERE valid AND is_newest AND NOT outdated_task AND NOT passed AND task_id = '<task id>'
ORDER BY config, rep;
```

`fact_grade.details` (with `is_latest`) says why. For harness tasks, `sample.extra` holds `harness_record`: `stop`,
`refused`, the result of each case and the final files.

| Sign | Look for |
|---|---|
| `refused` in the details | a ban the prompt does not mention, or a scratch file that was graded |
| `ended_by` is `token_cap`, `context` or `loop`, but the answer is already in the text | an ending the grammar does not accept |
| engines differ, the model is the same | a grader that relies on the grammar, or a request one server refuses |
| several models give the same "wrong" value | the answer key, an ambiguous question, a notation |
| the answer talks about the setting ("I never ran this") | a situation the prompt does not explain |
| `context` or `time_limit` without an answer, for many models | a task that asks for more than fits: it measures the room |
| capable models fail only on side facts | a rubric or question about the wrong thing |
| a harness with tools, and `turns` is 1 in every answer | a server that does not pass the tools on, or cannot read the calls |
| everyone passes, or nobody | a task that tells models apart no longer, or never did |

Change a task for a pattern you can show, not because a model failed. A wrong value reached by the mistake the task was
designed to catch is a good result. When you suspect the grader, regrade the stored answers in memory with the changed
rule and count what moves, before you edit anything.

## Which fix, and what goes out of date

Say what goes out of date before you edit (CLAUDE.md, "Data and content").

| Change | Effect |
|---|---|
| prompt, conversation, `expected`, `reference`, `check.py`, `tests.py`, any file in the folder | new task version: every answer is asked again |
| code of an automatic grader in `evalkit/graders/` | regrade only (`evalkit grade`) |
| rubric or grader settings in `task.yaml` | regrade only; judged answers wait for the judge again |
| one wrong grade | `evalkit override <answer> --score S --reason "..."` |
| a file in `harnesses/<name>/`, or a shared one it names | new version of **every** task that harness runs, which can take hours per model. `tasks/kept_versions.yaml` keeps the answers only when requests and grades are shown to be the same |
| a saved website (`tools/web_sites/`) | new version of every task that searches it |
| `evalkit/harness.py`, `evalkit/structured.py` (how a harness or the answer grammar is run) | no new version: stored answers stay as they are, so correct or rerun the affected ones on purpose |

Fix the cause, whatever it costs in reruns: answers can be asked again, and a score nobody trusts is worth nothing. Don't
bend a grader to spare a prompt that needs the change. Do collect several version-changing edits and make them together, so the
models run once. In the commit message, say how many answers were affected and that the earlier ones are out of date.
