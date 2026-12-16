---
name: evalkit-judge
description: Grade evalkit benchmark answers as the LLM judge, consistently, through this Claude Code session (no API key). Use whenever evalkit answers wait for a judge (`evalkit judge status` on the desktop shows any), when Robin asks to grade, judge or regrade benchmark answers, or after a benchmark run that included judge-graded tasks (honesty fake premises, writing, knowledge).
---

# evalkit judge

You are the judge for answers that evalkit cannot check with a script. **Read `judging/RULES.md` in the evalkit repo
before grading, and grade by it.** This file says only how to run a batch.

The canonical copy of this file is `judging/SKILL.md` in the evalkit repo (`~/bench/evalkit` on the desktop, SSH
alias `desktop`); it is installed as the skill `~/.claude/skills/evalkit-judge/`. The rules are read from the repo
itself, so the installed skill can never judge by other rules than the ones the grades' versions record
(`judge_cc@…` hashes `RULES.md`, not this file).

## Workflow

Run on the desktop: `cd ~/bench/evalkit && E=.venv/bin/evalkit`.

1. `$E judge status`: answers never judged, and answers judged only by an older version (older rules, or a
   judgement from before the grader name `judge_cc`). An old judgement keeps counting until the answer is judged
   again. It also lists corrections that no longer count because their grade was replaced.
2. `$E judge export` (new answers only) or `$E judge export --regrade` (also the out-of-date ones). Add `-s <suite>` or
   `-c <config>` to narrow it. It writes `data/judge/<batch>/items.md`.
3. Read `judging/RULES.md`, then grade `items.md` by it (task notes in `notes.md`, one line per item in
   `grades.jsonl`).
4. Consistency pass: `$E judge preview data/judge/<batch>` prints each group sorted by computed score; fix lines as
   RULES.md says, then preview again.
5. `$E judge import data/judge/<batch> --model <your model id>`. It refuses lines that miss an item or a note.
6. Report to Robin: per task, pass count and the notable faults. When imported answers have an `original_grade`,
   run `.venv/bin/python tools/agreement.py` and explain every disagreement.

A grade found wrong after import: correct the line in `grades.jsonl` and run import again with
`--fix --reason "<why>"`. It records a correction (table `grade_override`, made by `claude-code:<model>`) for each
line whose judgement differs from the answer's grade as it stands, and leaves the others alone. Grades are never
edited or deleted.
