# A model on vLLM

vLLM (github.com/vllm-project/vllm) runs Hugging Face checkpoints (a directory of safetensors, no GGUF) wholly on the
GPU. This page says how to install it, what fits on an RTX 3090 (24 GB) and how the server behaves. Everything marked
✔ was measured on 2026-12-22 with vLLM 0.35.0 and `prelude-sft-v0.2` (Qwen3 architecture, 9B, BF16); the rest was read
in its source. The replies themselves are in `tests/vllm_replies/`, one file per request, and named here in brackets.

## Install

```sh
uv venv --python 3.12 ~/src/vllm/.venv
uv pip install --python ~/src/vllm/.venv/bin/python vllm==0.35.0      # 8.8 GB on disk
uv pip freeze --python ~/src/vllm/.venv/bin/python > ~/src/vllm/requirements.lock
```

That gives torch 2.14.0 (CUDA 13.0 build, which has the RTX 3090's `sm_86`), transformers 5.25.1, xgrammar 0.2.9,
llguidance 1.7.6 and flashinfer 0.7.6.post1. To get the same versions again, install from `requirements.lock`.

**`CUDA_HOME=/usr/local/cuda` is needed.** FlashInfer compiles its sampler with `nvcc` at the first start. It takes the
CUDA folder from where it finds `nvcc`, here the link `/usr/local/bin/nvcc`, and then misses the headers: the server
ends with `cuda_runtime.h: No such file or directory`. ✔

The command the measurements used (`HF_HUB_OFFLINE=1 VLLM_NO_USAGE_STATS=1 VLLM_DO_NOT_TRACK=1 CUDA_HOME=/usr/local/cuda`):

```sh
~/src/vllm/.venv/bin/vllm serve ~/models/prelude-sft-v0.2 --host 127.0.0.1 --port 5931 --served-model-name prelude \
  --max-num-seqs 1 --generation-config vllm --enable-per-request-metrics --enable-prompt-tokens-details \
  --reasoning-parser qwen3 --enable-auto-tool-choice --tool-call-parser hermes \
  --max-model-len 32768 --kv-cache-memory-bytes 4841275392 --enable-scale-out
```

## A config

```yaml
engine: vllm
build: ~/src/vllm/.venv               # the environment; its vLLM and torch versions are recorded
model:
  file: ~/models/prelude-sft-v0.2     # the checkpoint directory
settings:
  context: 28672                      # tokens of one request, prompt and reply
args: [--reasoning-parser, qwen3, --tool-call-parser, hermes]
```

| Key | Meaning |
|---|---|
| `model.file` | the directory. Every file in it that vLLM can read is hashed (`.safetensors .json .jinja .txt .model .bin .pt .py`), so not the README |
| `model.drafter` | the directory of a drafter's checkpoint, for the types `draft_model`, `eagle3` and `dflash` |
| `settings.context` | `--max-model-len`, needed |
| `settings.vision` | `gpu`, or `off` (the default: `--language-model-only`) |
| `settings.drafter` | `{type, max_tokens}`, both needed: `ngram`, `mtp` (the checkpoint's own head) or a type with a checkpoint. Other options of a method go in `args`, as `--speculative-config.prompt_lookup_max` |
| `settings.kv` | `--kv-cache-dtype`: `bfloat16`, `float16`, `fp8`, `fp8_e5m2`; left out, the model's own type |
| `settings.parallel` | `--max-num-seqs`, 1 by default. Every request gets the whole `context` |
| `settings.kv_size` | see below |
| `args` | must name `--reasoning-parser` and `--tool-call-parser`. Written as two entries, with dashes, in full. A `.jinja` or `.py` file named here is hashed |

evalkit sets the rest itself (`owned_args` in `evalkit/engines/vllm.py`) and `evalkit lint` refuses it in `args`.
`CUDA_HOME` comes from `site.toml`. Drafting with `mtp` and `--language-model-only` were run; the other drafters and
answering about images were read in the source only.

### The size of the KV cache

evalkit always passes `--kv-cache-memory-bytes`:

    parallel × (context in whole blocks of 64 × per_token + per_request) + 64 × per_token

The last term is the block vLLM keeps for itself. For the model types `llama`, `mistral`, `qwen2`, `qwen3` and
`qwen3_moe` with full attention in every layer, `per_token` is 2 × layers × KV heads × head size × bytes per value,
from the checkpoint's `config.json`, and `per_request` is 0. For Prelude that gives the 4,841,275,392 bytes measured
below at 32,768 tokens. ✔

For anything else the config must state it, and lint says why: hybrid layers (Qwen3.8 has 16 layers that attend and
48 with a state of fixed size), a sliding window, a drafter with layers of its own (`mtp`, `eagle3`, …),
`--hf-overrides`, a checkpoint that quantizes its KV cache.

```yaml
settings: {context: 32768, kv_size: {per_token: 147456, per_request: 0}}   # bytes, at this config's `kv`
```

To measure the two, start the model at two values of `context` with a generous size. The log then gives `attention block
size` (T tokens; 64 when it is not named) and `GPU KV cache size: N tokens`, and one request takes R = size × context / N
bytes. `per_token` is the difference between the two R divided by the difference between the contexts. `per_request` is
R - context × `per_token`, plus 2 × T × `per_token` for the block vLLM keeps and rounding up to a whole block, minus the
128 × `per_token` the formula above counts for them. Done for Qwen3.8 (below). ✔ Too small a size for one
request is refused at the start, with the size it needs in the log. Too small a size for `parallel` requests is not
refused: check that the log's `Maximum concurrency` is at least `parallel`. The size is not part of the config version,
so correcting it keeps the answers. With another `kv`, `per_token` is another number.

## What a study can change

`context`, `kv`, `drafter` and `kv_size` under `settings`, `model.drafter`, and any argument that evalkit does not
set, such as `--max-num-batched-tokens`. A candidate that changes `kv` or `drafter` on a checkpoint with a stated
`kv_size` has to change that too. The quality check runs on the study's server and scores the `many` positions. There
is no KL check against llama.cpp's `/completion` and no `llama-fit-params`, so memory facts are unknown. The
prompt cache is always on: prefill probes start with a line no prompt had.

## What fits on an RTX 3090

The weights take 17.04 GiB of the 23.58 GiB. One token of context takes 147,456 bytes in BF16 and half of that in fp8
(2 × 36 layers × 8 heads × 128 × 2 bytes), and the cache needs one block of 64 tokens more than the context.

| KV type | `--kv-cache-memory-bytes` | `--max-model-len` | Result ✔ |
|---|---|---|---|
| BF16 | not given | 18,368 | works; 18,432 is refused, with 18,368 named as the most |
| BF16 | 4,262,311,936 | 28,672 | works |
| BF16 | 4,622,104,576 | 31,232 | works |
| BF16 | 4,841,275,392 | 32,768 | works; scoring peaks at 24,037 MiB, so there is no room for more |
| fp8 | 4,262,311,936 | 57,344 | works; 23,980 MiB in use |
| fp8 | 4,841,275,392 | 65,536 | out of memory at the start: 4.51 GiB asked, 4.18 GiB free, 1.63 GiB held unused by PyTorch |

"Works" means that a prompt filling the context was answered, and (except at 18,368) that 2,048 positions after 16,385
tokens were scored. The largest context was not searched between the rows.

- **State the KV size.** Left alone, vLLM keeps its measured peak (2.03 GiB) free and a margin of 0.75 times that, and
  gives the cache 2.53 GiB. Naming the bytes switches that off. `--max-num-batched-tokens 512` gains only 512 tokens. ✔
- **fp8 KV uses another attention program** (FlashInfer, not FlashAttention) and is a little less exact here: a mean
  -log p of 2.4352 on the scored text, against 2.4212 for BF16. It compiles its kernels at its first start. ✔

### Qwen3.8-27B W4A16 with its MTP head

`philbert440/Qwen3.8-27B-W4A16-AWQ`, fp8 KV cache, 2 drafted tokens, measured on 2026-12-22. ✔

| `--max-model-len` | Vision | `--kv-cache-memory-bytes` | Result |
|---|---|---|---|
| 32,000 and 64,000 | on | 3,899,392,000 | out of memory while loading: 2.37 GiB asked, 2.34 GiB free |
| 32,000 | off | 3,899,392,000 | 64,000 tokens of cache, 2.00x |
| 64,000 | off | 3,899,392,000 | 81,454 tokens of cache, 1.27x |
| 65,536 | off | 3,226,468,352 | works, 1.02x; 22,934 MiB with the context full, 23,420 MiB after scoring |

- **`kv_size: {per_token: 34816, per_request: 942538752}`**, with blocks of 1,600 tokens. The arithmetic predicted
  exactly these logs, so its values for other drafts and for BF16 (below) are used as they are.
- **No vision beside the MTP head.** While loading, vLLM gives the head its own embeddings and output layer (2.37 GiB
  each) and shares the main model's only afterwards. A smaller context does not help: this is before the KV cache exists.
- The weights take 17.6 GiB. A prompt of 65,081 tokens was read in 65 s (about 1,000 tokens/s) and a code word at its
  start was repeated correctly. Decoding ran at 66 tokens/s there and at 71 to 83 with a short prompt (one reply each).
- Tool calls (`qwen3_coder`) and reasoning (`qwen3`) come out in their own fields.

`kv_size` for this checkpoint. Only the row for fp8 with 2 drafted tokens was measured; the others are calculated.

| `kv` | Drafted tokens | `per_token` | `per_request` | Needed at 65,536 |
|---|---|---|---|---|
| fp8 | none | 32768 | 572522496 | 2.49 GiB |
| fp8 | 1 | 34816 | 775421952 | 2.80 GiB |
| fp8 | 2 | 34816 | 942538752 | 2.96 GiB |
| fp8 | 3 | 34816 | 1109655552 | 3.11 GiB |
| fp8 | 4 | 34816 | 1328021504 | 3.35 GiB |
| BF16 | none | 65536 | 591396864 | 4.52 GiB |
| BF16 | 1 | 69632 | 802160640 | 4.96 GiB |
| BF16 | 2 | 69632 | 975962112 | 5.13 GiB |
| BF16 | 3 | 69632 | 1149763584 | 5.29 GiB |
| BF16 | 4 | 69632 | 1323565056 | 5.45 GiB |

What the log says, to read weights and KV memory from:

```
Model loading took 17.04 GiB memory and 3.897758 seconds
GPU KV cache size: 28,864 tokens, Maximum concurrency for 28,672 tokens per request: 1.01x
Available KV cache memory: 4.49 GiB        # only without --kv-cache-memory-bytes, and an estimate from before the margin
Memory after warmup: 6.08 GiB free, 0.07 GiB committed to the KV cache, 2.03 GiB kept for transient activations (…); 288 KV cache blocks (2.53 GiB) fit within the requested 23.58 GiB. …
ValueError: To serve at least one request with the model's max seq len (18432), (2.53 GiB KV cache is needed, which is larger than the available KV cache memory (2.52 GiB). Based on the available memory, the estimated maximum model length is 18368. …
```

## Starting and stopping

| From launch to ready ✔ | Seconds |
|---|---|
| warm: files in the page cache, settings used before | 45 |
| cold: model and Python files dropped from the page cache | 55 |
| warm, first start with other settings (it compiles for about 11 s) | 54-64 |
| first start with fp8 KV (compiles its attention too) | 73 |

The very first start also compiles the sampler, about 50 s more. The compiled files are in `~/.cache/vllm` and
`~/.cache/flashinfer`.

- **Nothing listens while it loads:** the connection is refused, there is no "loading" reply. Then `/health` is a 200
  with an empty body (not JSON). ✔ [`health_loading`, `health_ready`] It answers 503 when the engine has died.
- **Processes:** the server, a resource tracker and `VLLM::EngineCore`, which holds the VRAM. All three are in the
  server's session and process group. ✔
- **SIGTERM to the group** ended all of them in 0.8 s and freed the VRAM. A failed start leaves nothing behind. ✔

## How it answers

All ✔ measured, unless it says otherwise.

| What | What vLLM does |
|---|---|
| Context | `/v1/models` has `max_model_len` [`models`] |
| Reasoning | in `message.reasoning`, never `reasoning_content`; null when there is none. `content` is null when the reply was cut while thinking, and starts with blank lines after thinking [`chat_think`, `chat_think_cut`] |
| Reasoning sent back | an assistant message's `reasoning` reaches the chat template. `/tokenize` drops `reasoning_content` without a word [`tokenize_reasoning`]; a chat request renames it to `reasoning` first (read, not measured) |
| Reasoning tokens | `usage.completion_tokens_details.reasoning_tokens` |
| Timings | in `metrics`, with `--enable-per-request-metrics`, on the reply and on the last chunk of a stream. `time_to_first_token_ms` is the prompt, without the queue. `generation_time_ms` runs from the first to the last token, so decode speed is (`completion_tokens` - 1) / `generation_time_ms`. `tokens_per_second` includes the prompt: 12.4 where decoding ran at 37.7 [`context_end_max_tokens_missing`] |
| Prompt cache | `usage.prompt_tokens_details.cached_tokens`, in whole blocks of 64 tokens: 384 of 402 on a repeat, 0 for a prompt under 64 tokens [`extra_cache_prompt`, `chat_think_repeat`] |
| Tools | `tool_calls` with `arguments` as a JSON string, `finish_reason: tool_calls`; the tool result is accepted. A call the model writes as broken JSON stays in `content` with `finish_reason: stop` [`tools_*`] |
| Grammar | `structured_outputs: {"grammar": …}` takes the text of `structured.grammar()` as it is, `int` and `line`, thinking on and off. The replies end in the answer lines, and the reasoning is left free: a grammar that allows only `ZEBRA` and three digits still came after normal reasoning [`grammar_*`]. xgrammar's cost depends on how the grammar is written: rules that leave several readings open took 75 ms (Dory 2.0 4B) to 150 ms (Prelude 9B) per token of the answer, one rule per state of a line 0.004 ms, for the same replies (timed on the CPU, xgrammar 0.2.9) |
| llama.cpp's `grammar` field | ignored without a word [`grammar_llamacpp_field`] |
| Unknown fields | ignored without a word [`extra_unknown_field`] |
| `cache_prompt: false` | ignored: the cache is used. A `cache_salt` of its own does keep a request off the cache [`extra_cache_prompt`, `cache_salt`] |
| `seed`, `top_k`, `min_p` | used: the same seed repeats a reply at temperature 1.5, another seed changes it; `top_k: 1` makes the seed irrelevant; `min_p: 2` is a 400 [`extra_*`] |
| `max_tokens` above the context | a 400, even for a short prompt [`error_max_tokens_over_context`]. evalkit asks for the context instead |
| `max_tokens` that does not fit beside the prompt, or none | accepted; the reply runs to the end of the context, `finish_reason: length` [`max_tokens_*`, `context_end_*`]. evalkit records it as any reply cut by its length; that it was the context shows in the stored reply, where `usage.total_tokens` is the context |
| `/tokenize` | `{"prompt", "add_special_tokens": false}` gives `tokens`, and `<|im_start|>` is one (3). The default puts `<bos>` in front. With `messages` (and `tools`, `chat_template_kwargs`) it renders the template, tool calls and results included: 441 tokens, the count the same chat request reports [`tokenize_*`] |
| Stream | the first chunk has the role, then `delta.reasoning`, `delta.content` or `delta.tool_calls`, then a chunk without choices that has `usage` and `metrics`, then `[DONE]` [`stream`, `stream_tools`] |

Errors are `{"error": {"message", "type", "param", "code"}}`:

| Request ✔ | Status | `type` | `param` |
|---|---|---|---|
| prompt longer than the context | 400 | `BadRequestError` | `input_tokens` |
| prompt so long that vLLM does not tokenize it (over 516,096 characters at 28,672 tokens) | 400 | `BadRequestError` | `input_text` |
| `max_tokens` above the context | 400 | `BadRequestError` | `max_tokens` |
| broken grammar | 400 | `BadRequestError` | null |
| `min_p` out of range | 400 | `BadRequestError` | null |
| field missing | 400 | `Bad Request` | `body.messages` |
| unknown model | 404 | `NotFoundError` | `model` |
| `/inference/v1/generate` without `--enable-scale-out` | 403 | `PermissionDeniedError` | null |

A prompt that does not fit is known by its `param`, because its `type` is that of every bad request. An error inside the
engine is a 500 with `InternalServerError` (read, not measured).

## Scoring a text

`/inference/v1/generate` takes token ids and scores the prompt on the running server. **It is off by default**:
`--enable-scale-out` turns it on. ✔ [`score_generate`, `score_deep`]

```json
{"token_ids": [...], "sampling_params": {"max_tokens": 1, "temperature": 0, "prompt_logprobs": 10, "prompt_logprob_start": 16384}}
```

- `prompt_logprobs` (top level) has one entry per prompt token. Entry `i` is about token `i` given the tokens before it:
  `{token id: {logprob, rank, decoded_token}}`. evalkit's context length `k` is entry `k`.
- `prompt_logprob_start: s` leaves entries 0 to `s` null, so the first scored position `first` needs `s = first - 1`. It
  must be smaller than the number of tokens minus 1, or the reply is a 400.
- Each entry has the 10 most likely tokens, and the real token as an 11th when it is not among them.
- 18,433 tokens with the last 2,048 scored take 6.1 s, send 1.6 MB and add about 1 GiB of VRAM for that time.
- A repeat gives exactly the same numbers, and so does `/v1/completions` with `prompt_logprobs`. That route ignores
  `prompt_logprob_start` and lists every position [`score_completions`, `completions_start_field`]. Neither uses the
  prompt cache.

## Drafted tokens

With `--per-request-spec-decode-metrics summary` the reply's `metrics.speculative_decoding` has `num_draft_tokens` and
`num_accepted_draft_tokens` (✔ seen with `mtp`; no reply with a drafter is saved in `tests/vllm_replies/`). evalkit records
those two.

## Speed

One request at a time, Prelude in BF16 on the 3090: 47 tokens/s decoding with a short prompt and 38 near 28,000 tokens
of context; a prompt of 28,632 tokens takes 9.5 s (about 3,000 tokens/s). ✔
