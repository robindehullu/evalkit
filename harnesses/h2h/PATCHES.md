# harnesses/h2h

Copies of the November head-to-head harnesses from ~/bench/llm-eval (2026-12-13): h2h2.py ran round 2
(now suites hard-coding-32k and hard-coding-oneshot-64k), h2h3.py ran round 3 (now hard-coding-64k); the
tasks3_*.py files are round 3 task definitions. evalkit runs them through evalkit/harness.py.

Changes from the originals (sha256 prefixes of the originals: h2h2 168c99830844c46d, h2h3 66c7542551d0d1a2):

1. h2h2.py: single-shot answers may import sys (for setrecursionlimit), as round2-regraded.jsonl did.
2. h2h3.py: TOKEN_PREFIX, so token counting also works against a llama-server evalkit runs itself
   (the original always went through the llama-swap path /upstream/<model>/).
3. h2h3.py: test files (tests_*.py / test_*.py) are removed before the import guard and the hidden tests,
   as regrade3.py did for round3-regraded.jsonl.

So new runs are graded by the same rules as the regraded November results.
