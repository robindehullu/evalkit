# Dory 2.0: loops or written thinking? (draft; only smoke tests have run)

**Question.** On this machine, does Dory 2.0 4B do better by looping more or by writing out its thinking, what does each
cost in time, and is any setting worth using next to Qwen4-35B-A3B?

The claims come from a video transcript. They are other people's numbers, not checked at their sources.

## Claims to test

| # | Claim in the video | What we measure | The claim fails here when |
|---|---|---|---|
| 1 | 4 loops without thinking match 1 loop with thinking (74.7 and 72.6), in 86 s instead of 378 s | score and task duration, `loops4-nothink` against `loops1` | it scores clearly lower, or is not faster |
| 2 | 2 loops give most of the gain (43.3, 55.0, 58.6 at 1, 2 and 4 loops) | score at 1, 2 and 4 loops, thinking on | 4 loops gain as much over 2 as 2 gain over 1 |
| 3 | More loops mean fewer answers that never finish (8, 3 and 0 of 54) | answers that reach `max_tokens` | the count does not fall with loops |
| 4 | Cutting thinking at 512 tokens repairs runaway answers (1 of 5 to 5 of 5) | score and unfinished answers, `loops2-budget512` against `loops2` | fewer answers pass |
| 5 | 4 loops write 2.2 to 2.4 times slower than 1 | generation speed | the ratio is clearly outside that range |
| 6 | Loops add no knowledge | `short-facts`, `short-fake-premises` | hint only: 6 tasks cannot settle it |

Not tested: `last_loop` (it saves memory we do not need, and its reported loss on long documents, 5.7 points, is too small for our two recall
tasks to see), 4-bit files (another variant, later), 3 loops, and drafting with 1 loop (neither config sets it up).

## Step 1: is Dory worth a comparison?

Queue item #150 runs `short-questions` on `dory-2.0-4b-loops2-bf16-vllm`: 2 loops, thinking on, no limit on it. No other
Dory run is queued before its result is in. Compare it with the Qwen4-35B-A3B configs on the same text questions (Vision
off). If Dory scores far below them, stop here. If it is reasonably close, go on.

## Step 2: loops against thinking

All on vLLM, the faster engine in study `dory-2.0-4b-bf16-loops2-engines` (68 against 61 tokens/s). Never mix engines inside
this step. #150 is its baseline, so 2 loops does not run again.

Suite `short-questions` (36 text tasks, 2 answers each; the 4 image tasks are n/a). All BF16, `per_loop`, NVIDIA's
sampling (temperature 1.0, top_p 0.95), the same context and the suite's own limit of 32,768 tokens.

First the setups we might use:

| Config | Loops | Thinking | Why |
|---|---|---|---|
| `dory-2.0-4b-loops2-bf16-vllm` | 2 | on | the baseline, NVIDIA's recommended start (#150) |
| `dory-2.0-4b-loops4-bf16-vllm-nothink` | 4 | off (`enable_thinking: false`) | the video's pick for quick questions |
| `dory-2.0-4b-loops2-bf16-vllm-budget512` | 2 | at most 512 tokens (`thinking_token_budget: 512`) | the video's fix for runaway thinking |

They test claim 4. Only if Dory looks worth keeping, run the other four settings, which claims 1, 2, 3 and 5 need: 1 and 4 loops
with thinking on, 1 and 2 loops with it off. They have llama.cpp configs only, so they first need vLLM ones.

**Reading it.** Compare the same tasks in pairs. With 72 answers per config, treat a gap of a few points as a tie. Report score,
task duration, tokens per answer and unfinished answers together: a fast setting that fails is not a win. Look at format rules on their
own, since that skill carries NVIDIA's headline.

## Step 3: harder work, for the configs that earned it

1. `agent-small-repos` on `loops1` and `loops4`, thinking on: the video's coding tickets went from 1 of 5 to 5 of 5.
2. `full-benchmark` on the best config of step 2, plus the runner-up if they tie.
3. Compare with the Qwen4-35B-A3B configs on the leaderboard, Vision off: Dory only reads text.

**Decision.** Keep the config with the best score. On a tie, keep the one with the shortest task duration. If Qwen4-35B-A3B
scores higher and is no slower, Dory has no place on this machine, whatever its loops do.

## Before anything runs

- `kv_size` at 4 loops is calculated, not measured. Start `dory-2.0-4b-loops4-bf16-vllm-nothink` once when the GPU is free: the
  server refuses a size that is too small and logs the one it needs (docs/dory.md).
- Commit the Dory files, then `evalkit sync`: a run records only the commit.
- On the first answers, check that `enable_thinking: false` leaves no thinking, and that the budget stops it at 512 tokens and
  still gives an answer in the form asked for. Both were read in the fork's source and the chat template, not tried.
