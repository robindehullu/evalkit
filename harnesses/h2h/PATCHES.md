# harnesses/h2h

Copies of the November head-to-head harnesses from ~/bench/llm-eval (2026-12-13): h2h2.py ran round 2
(now suites agent-small-repos, contract-recall-1000-clauses and hard-python-regex-json-tilings), h2h3.py ran round 3
(now agent-sql-spreadsheet, hard-python-strings-literals and contract-recall-2000-clauses); the tasks3_*.py files are
round 3 task definitions. evalkit runs them through evalkit/harness.py.

Changes from the originals (sha256 prefixes of the originals: h2h2 168c99830844c46d, h2h3 66c7542551d0d1a2):

1. h2h2.py: single-shot answers may import sys (for setrecursionlimit), as round2-regraded.jsonl did.
2. h2h3.py: TOKEN_PREFIX, so token counting also works against a llama-server evalkit runs itself
   (the original always went through the llama-swap path /upstream/<model>/).
3. h2h3.py: test files (tests_*.py / test_*.py) are removed before the import guard and the hidden tests,
   as regrade3.py did for round3-regraded.jsonl.

So new runs are graded by the same rules as the regraded November results.

The harness files set the reply budget that counts, so November results stay comparable: h2h2 `MAX_TOKENS`
(32768, or 64000 when `hard-python-regex-json-tilings` overrides it), h2h3 `SINGLE_TOKENS` 64000 for a single-shot
reply and `AGENT_REPLY` 48000 for an agent reply. Suite `max_tokens` is part of the answer key; it is not
passed into the harness. The h2h3 suites say 64000 because that is the single-shot and recall budget; agent
replies (`agent-sql-spreadsheet`) still use 48000.
