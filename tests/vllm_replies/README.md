# Replies of a real vLLM 0.35.0

Each file is one request to a real server and what came back: `request`, `status`, the headers that matter and the
`body` as sent. Made on 2026-12-22 with `prelude-sft-v0.2` (BF16). What they show is in `docs/vllm.md`.

Not raw, because the bodies are large: `prompt_logprobs` in `score_*.json` keeps a few positions by index (`shown`) and
the real `length`; prompts of thousands of words are described in `<…>`; `stream*.json` keep the first, two middle and the last events.
`health_loading.json` has no status, because nothing listens yet. `tokenize_reasoning.json` holds three requests by name.
