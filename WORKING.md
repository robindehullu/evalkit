# How to make a large change with parallel sessions

This is the way of working that carried out wave 1 of
[RECON-2026-12-15-FOLLOW-UP.md](RECON-2026-12-15-FOLLOW-UP.md). Use it for any change too big for one session:
several proposals at once, or one that touches the schema, the queue and the dashboard together. A small fix
doesn't need any of this. Make it in one session.

There are two roles:
- **The orchestrator** is one session. It plans, writes the briefs, reviews, integrates and deploys. It writes
  little code itself.
- **Worker sessions** each make one part of the change, in their own git worktree and on their own branch.

## 1. Start from a committed base

Commit everything the work builds on before the first session starts. A session branches from a commit, so
uncommitted work is invisible to it. Wave 1 began by committing `recon-fixes` and fast-forwarding `master` to it.

## 2. Plan in waves, and give every file one owner

- **A wave** is a set of sessions that can run at the same time. A part that needs another part's result goes in a
  later wave. Order the waves by dependency: the ledger (4.1 + 4.2) came before the dashboard that reads it.
- **Within a wave, each file has one owner.** Write the owned files into each brief. Two sessions never edit the
  same file at the same time, so merging the wave needs no conflict resolution.
- **A session that needs a change in a file it doesn't own asks the orchestrator first.** It doesn't just make the
  edit. The orchestrator says yes only when no other running session owns the file, names the exact functions, and
  sets conditions. In wave 1, the ledger session was allowed to edit `graders/__init__.py` and two functions in
  `cli.py`, on three conditions: one rule called from both places, a test for it, and both files named in its
  report.
- **Size.** One session should make one coherent change of at most about 2–3k changed lines. Split a part that
  has its own internal order into sessions that follow each other, with a review between them. Example: 4.4
  (migrations) and then 4.3 (versioning), because 4.3 is the first user of 4.4's migrations.

## 3. Choose the model by risk

| Work | Model |
|---|---|
| Schema changes, data migrations, versioning, anything the queue or the GPU depends on | Opus |
| Tests, specs and lint, the dashboard, mechanical moves across many files | Sonnet |

## 4. Write a brief that stands on its own

A worker starts with no knowledge of this conversation. Its brief contains:

1. **The goal.** Name the proposal sections it implements (§4.2, bug #7), and say what done looks like.
2. **Its base branch** (`wave<N>-integration`) and **the files it owns.** List the files that other sessions own
   right now, and the files later waves will rewrite, so it leaves them alone.
3. **The ground rules**, the same in every brief:
   - Never open `data/evalkit.sqlite` with code that writes to it. Read-only queries are allowed, or a copy.
   - Never start or stop servers, the queue or the worker.
   - Never push.
   - Follow CLAUDE.md, the owner table included.
   - Every bug fix starts with a test that fails.
   - The full `pytest` and `evalkit lint` pass before it reports.
4. **The report it ends with:**
   - its commits;
   - what it checked by running something (✔) and what only by reading (read);
   - any behaviour that changes, even slightly;
   - what it left open;
   - what it needs from files it doesn't own.

## 5. Review every branch before it merges

- **Read the diff yourself.** Look most of all for behaviour that changed without anyone deciding it. Wave 1
  found one: a harness timeout that came after the model had done work had quietly become `ok`. Before, it was an
  error.
- **For schema or data changes, start an independent reviewer** (a subagent). Give it the code, not your
  conclusions. It runs the migration on a copy of the live database and compares the old code's output with the
  new code's: row counts, leaderboards, dry runs, estimates. Make the copy with
  `sqlite3.connect("file:data/evalkit.sqlite?mode=ro", uri=True)` and the backup API. Ask it to try the failure
  cases too: a run on the old code during the migration, a migration that fails halfway, and readers that never
  sync.
- **Send the findings back to the session that wrote the code.** It fixes them on its own branch. The orchestrator
  fixes only the seams between branches (see 6).
- **Every number that changes needs a reason.** Each one is either a bug fix or a decision you can name.

## 6. Integrate on a branch, not on master

1. Create `wave<N>-integration` from the previous integration branch.
2. Merge the wave's branches into it. Start with the least coupled one; merge the one that changes the most shared
   code last.
3. Fix the seams in one integration commit: a call whose signature changed, or a test written against the old
   columns. Say in the commit message what each fix reconciles.
4. Run the full `pytest` and `evalkit lint` from the integration worktree.
5. The next wave branches from this integration branch.

Running checks in a worktree:
- `.venv/bin/python` is an editable install. Run it from the worktree root, and it imports that worktree's
  `evalkit`. Check with `python -c 'import evalkit; print(evalkit.__file__)'`.
- Run lint against the worktree, whose `data/` is empty:
  ```bash
  EVALKIT_ROOT=$PWD ../../../.venv/bin/python -c "import sys;sys.argv=['evalkit','lint'];from evalkit.cli import main;main()"
  ```

## 7. Deploying is a separate step

The queue worker runs code from the main checkout, so **merging into master deploys the code.** Since wave 2, no
command migrates as a side effect: new schema code refuses the live database until `evalkit migrate` has run, and a
run refuses while a sync is due.

Deploy only when the queue is idle, and only with the user's go-ahead:
1. The user puts the queue on hold (`evalkit queue hold`; the worker stops once nothing runs) and stops the
   dashboard, which runs the old code and keeps writing where it always did: what it writes after the migration
   is lost (wave 4: the old queue file).
2. Back up `data/evalkit.sqlite`.
3. Merge the integration branch into `master`.
4. Run `evalkit migrate` once, then `evalkit sync` once.
5. The user releases the queue (`evalkit queue release`, which starts a worker on the new code if items wait) and
   starts the dashboard. Without a schema step, steps 1 and 5 are not needed for the queue: a running worker moves
   to the new code by itself between items.

## 8. Write down each wave

The orchestrator owns the follow-up document. After each wave it records:
- the sessions, their branches and the files each owned;
- the integration fixes;
- what the review found;
- the numbers it checked;
- what is left open.

It also updates the status of each proposal and bug. The next wave's briefs point to that record instead of
repeating it.

## 9. Keep the orchestrator lean

- Large reads and reviews go to subagents or worker sessions. The orchestrator keeps their conclusions, not the
  file dumps.
- Talk to a session through messages to that session. Starting a new one for follow-up questions loses its
  context.
- Don't poll. The app reports when a session finishes its turn.
- Check what the plan has used and tell the user now and then. Every session has its own context window, but they
  all draw on the same plan limits.
