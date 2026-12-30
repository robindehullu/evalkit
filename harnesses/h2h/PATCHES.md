# harnesses/h2h

Copies of the November head-to-head harnesses that came before evalkit (2026-12-13): h2h2.py ran round 2
(now suites agent-small-repos, contract-recall-1000-clauses and hard-python-regex-json-tilings), h2h3.py ran round 3
(now agent-sql-spreadsheet, hard-python-strings-literals and contract-recall-2000-clauses); the tasks3_*.py files are
round 3 task definitions. evalkit runs them through evalkit/harness.py.

Changes from the originals (sha256 prefixes of the originals: h2h2 168c99830844c46d, h2h3 66c7542551d0d1a2):

1. h2h2.py: answers may import sys (for setrecursionlimit), as round2-regraded.jsonl did. Now for every task of both
   harnesses, and the prompts say so (see 4).
2. h2h3.py: TOKEN_PREFIX, so token counting also works against a llama-server evalkit runs itself
   (the original always went through the llama-swap path /upstream/<model>/).
3. Both: only the code that the hidden tests load is guarded and graded (`keep_graded`). The model's own tests and
   scratch files are removed first; the record keeps them. The visible tests check what they load (`loaded`). Before,
   h2h3 removed test files only, and h2h2 nothing: a solution that passed everything scored 0 because the model's edited
   test file imported `time`.
4. Both: the rules for the model's code are evalkit's own (`evalkit/graders/pyrules.py`), the same as for the short coding
   tasks: the prompt says them in one sentence, and nothing is refused that the sentence does not cover. The original
   guard refused harmless code without saying so: `sys`, `unicodedata`, `getattr`, `__class__`, a variable named `open`.
   Agents are not told that there is a turn limit, on purpose: a real agent is not told either.
5. Both: each hidden test has its own time (`case_time`), and its result is written down as it comes. One that hangs or
   crashes the process costs only itself. Before, a limit on the whole test run could lose every result.
6. h2h2.py: the contract prompt asks for numbers in digits only and places by name, and `grade_long`, now shared with
   round 3, compares values without units, markdown and punctuation: `617 units` is 617.
7. Both: the record keeps the whole reply, not its last 1500 or 3000 characters, so it can be graded again.

Changes 3 to 7 are of 2026-12-26 and made new versions of all 13 tasks. The November results belong to the older versions.

Since 2026-12-30 evalkit sends the chat requests itself (`evalkit/harness.py`): it cuts a reply that loops, and gives every
task one hour in all instead of `AGENT_WALL` (30 minutes in h2h2) and h2h2's 1,300 s per request. The files here are
unchanged, so the tasks keep their versions.

The harness files set the reply budget that counts, as in November: h2h2 `MAX_TOKENS`
(32768, or 64000 when `hard-python-regex-json-tilings` overrides it), h2h3 `SINGLE_TOKENS` 64000 for a single-shot
reply and `AGENT_REPLY` 48000 for an agent reply. Suite `max_tokens` is part of the answer key; it is not
passed into the harness. The h2h3 suites say 64000 because that is the single-shot and recall budget; agent
replies (`agent-sql-spreadsheet`) still use 48000.
