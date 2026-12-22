# Hand-over: Qwen3.8-27B on vLLM (2026-12-22)

What is needed to run `philbert440/Qwen3.8-27B-W4A16-AWQ` with `engine: vllm`: the draft config, the measurement it
waits for, the draft study, and what evalkit cannot express yet. **No vLLM server was started for this page.** Sizes
marked *estimate* come from `config.json`, the safetensors headers and vLLM 0.35.0's source; its own KV planner, run
on the CPU, gave the same numbers as the arithmetic below.

**Measured later that day:** the KV arithmetic below is exact, but the vision tower does not load beside the MTP head. The
results are in `docs/vllm.md`; the config and the study are now `configs/qwen3.8-27b-w4a16-vllm-mtp.yaml` and
`explore/qwen3.8-27b-w4a16-vllm-tune.yaml`. The rest of this page is as it was written before the measurement.

## The checkpoint

In `~/models/Qwen3.8-27B-W4A16-AWQ` (`/mnt/nvme/models`), Hugging Face revision
`7908d42a71077a5e4dc458f273682b12dfe384a0`. The three large files match the sha256 Hugging Face gives, the ten small ones
its git blob ids. The `images/` folder was not fetched.

vLLM 0.35.0 should support it (read, not run): `Qwen3_5ForConditionalGeneration` is registered, int4 weights in groups of
128 with a zero point are supported, and its MTP head (`model-mtp.safetensors`, one layer) loads as `Qwen3_5MTP`. The
model card says stock vLLM works. Its chat template writes tool calls as `<function=…><parameter=…>`, so the parser is
`qwen3_coder`, not `hermes`.

A line per large file for a hash list outside the repo (`~/servekit/models*.txt`), not written there:

```
https://huggingface.co/philbert440/Qwen3.8-27B-W4A16-AWQ/resolve/7908d42a71077a5e4dc458f273682b12dfe384a0/model.safetensors Qwen3.8-27B-W4A16-AWQ/model.safetensors 18698467264 15c5b07049149c73236254d53eca1d2f3274f9fb6803540ca47b1ce657dcf583
https://huggingface.co/philbert440/Qwen3.8-27B-W4A16-AWQ/resolve/7908d42a71077a5e4dc458f273682b12dfe384a0/model-mtp.safetensors Qwen3.8-27B-W4A16-AWQ/model-mtp.safetensors 849400424 90fa0e3eed5a647c035c6df9ecabc416c0f8d573ff84ac12485b085f00a7cdf2
https://huggingface.co/philbert440/Qwen3.8-27B-W4A16-AWQ/resolve/7908d42a71077a5e4dc458f273682b12dfe384a0/tokenizer.json Qwen3.8-27B-W4A16-AWQ/tokenizer.json 12809320 0997f410c57a1f4e53b09e4be8f4a172d90edd9564368fb0847030937229b9f3
```

evalkit does not use such a line: `configs._known_hashes` looks a file up by its bare name, and these names have a
folder. It computes the hash once instead (about 10 s here), so nothing breaks.

## Draft config: `configs/qwen3.8-27b-w4a16-vllm-mtp.yaml`

Not committed as a config, because `kv_size` is an estimate. With this text, `evalkit lint` passes and the command
line below comes out.

```yaml
description: Qwen3.8-27B W4A16 AWQ on vLLM with its own MTP head and vision
info: {model: qwen3.8-27b, quant: W4A16-AWQ, engine: vLLM, variant: "mtp draft (2 tokens), KV cache fp8, vision on GPU"}   # descriptive only, not part of the config's identity
engine: vllm
build: ~/src/vllm/.venv
model:
  file: ~/models/Qwen3.8-27B-W4A16-AWQ   # philbert440/Qwen3.8-27B-W4A16-AWQ, HF revision 7908d42a71077a5e4dc458f273682b12dfe384a0
settings:
  context: 65536
  vision: gpu
  kv: fp8
  drafter: {type: mtp, max_tokens: 2}
  kv_size: {per_token: 34816, per_request: 942538752}   # ESTIMATE: replace both by the measured numbers
args: [--reasoning-parser, qwen3, --tool-call-parser, qwen3_coder]
port: 5910
sampling: {temperature: 1.0, top_p: 0.95, top_k: 20, min_p: 0.0}
```

If the vision tower does not fit, `vision: "off"` frees about 0.86 GiB, and the vision questions become n/a.

## Estimate of the KV cache

The model has 16 layers that attend and 48 with a state of fixed size. vLLM puts both in blocks of one size, B bytes,
and raises the tokens per block until an attention block is as large as a state: 832 tokens, or 1,600 to 1,664 with fp8.
Each request also holds 3 groups × (3 + drafted tokens) state blocks, and vLLM keeps one block for itself.

- `per_token` = B / tokens per block
- `per_request` = (state blocks + 2) × B - 128 × `per_token`. The 2 cover the block vLLM keeps and rounding the context
  up to a whole block, of which the adapter's formula counts 64 tokens each.

*Estimates*, for one request. "Needed" is what vLLM itself asks for at 65,536 tokens; the adapter gives a little more.

| `kv` | Drafted tokens | Tokens per block | B | `per_token` | `per_request` | Needed at 65,536 |
|---|---|---|---|---|---|---|
| fp8 | none | 1,600 | 52,428,800 | 32,768 | 572,522,496 | 2.49 GiB |
| fp8 | 1 | 1,600 | 55,705,600 | 34,816 | 775,421,952 | 2.80 GiB |
| fp8 | **2** | 1,600 | 55,705,600 | **34,816** | **942,538,752** | **2.96 GiB** |
| fp8 | 3 | 1,600 | 55,705,600 | 34,816 | 1,109,655,552 | 3.11 GiB |
| fp8 | 4 | 1,664 | 57,933,824 | 34,816 | 1,328,021,504 | 3.35 GiB |
| BF16 | none | 832 | 54,525,952 | 65,536 | 591,396,864 | 4.52 GiB |
| BF16 | 1 | 832 | 57,933,824 | 69,632 | 802,160,640 | 4.96 GiB |
| BF16 | 2 | 832 | 57,933,824 | 69,632 | 975,962,112 | 5.13 GiB |
| BF16 | 3 | 832 | 57,933,824 | 69,632 | 1,149,763,584 | 5.29 GiB |
| BF16 | 4 | 832 | 57,933,824 | 69,632 | 1,323,565,056 | 5.45 GiB |

**Should 65,536 tokens fit?** The weights take 16.56 GiB (text), 0.79 (MTP head) and 0.86 (vision). The yardstick is
Prelude at 32,768 tokens in BF16: 21.55 GiB of weights and cache, and no room for more when scoring (`docs/vllm.md`).

| Setup at 65,536 | Weights and cache (*estimate*) | Expected |
|---|---|---|
| fp8, 2 drafted tokens, no vision | 20.3 GiB | fits |
| fp8, 2 drafted tokens, vision | 21.2 GiB | probably fits, tight |
| BF16, no drafter, no vision | 21.1 GiB | narrowly |
| BF16, 2 drafted tokens, no vision | 22.5 GiB | does not fit; at most about 49,900 tokens |

One risk while loading: the MTP head brings its own embeddings and output layer, which vLLM drops only after loading.
That needs about 22.1 GiB for a moment, before the cache exists.

## Measuring `kv_size`

Needs the GPU: check `evalkit queue list` and `nvidia-smi` and ask first. About 5 minutes.

1. Start the server twice, with `C=64000` and then `C=32000` (both whole numbers of 1,600-token blocks). The size is 70
   blocks by the estimate. Stop it with Ctrl-C in between.

   ```bash
   C=64000; HF_HUB_OFFLINE=1 VLLM_NO_USAGE_STATS=1 VLLM_DO_NOT_TRACK=1 CUDA_HOME=/usr/local/cuda ~/src/vllm/.venv/bin/vllm serve ~/models/Qwen3.8-27B-W4A16-AWQ --served-model-name evalkit --max-model-len $C --max-num-seqs 1 --kv-cache-memory-bytes 3899392000 --generation-config vllm --enable-auto-tool-choice --enable-per-request-metrics --enable-prompt-tokens-details --enable-scale-out --kv-cache-dtype fp8 --spec-method mtp --spec-tokens 2 --per-request-spec-decode-metrics summary --reasoning-parser qwen3 --tool-call-parser qwen3_coder --host 127.0.0.1 --port 5910 2>&1 | tee /tmp/vllm-kv-$C.log
   ```

2. Read these lines:

   ```bash
   grep -E "attention block size|Padding mamba|padding layers|Model loading took|GPU KV cache size" /tmp/vllm-kv-*.log
   ```

3. Compare with the prediction. If all of it matches, the table above is right, also for the other rows.

   | C | Block size | Blocks a request takes | `GPU KV cache size` | `Maximum concurrency` |
   |---|---|---|---|---|
   | 64,000 | 1,600 | 55 | about 81,454 tokens | 1.27x |
   | 32,000 | 1,600 | 35 | 64,000 tokens | 2.00x |

4. If it does not match: one request takes R(C) = 3,899,392,000 × C / N bytes, with N the tokens in the log. Then
   `per_token` = (R(64000) - R(32000)) / 32000, and `per_request` = R(64000) - 64000 × `per_token` + 2 × B - 128 ×
   `per_token`, with B = `per_token` × the block size in the log. The log rounds, so expect an error of about 1%.
5. Put the numbers in the config and start it at 65,536 with the size the adapter then gives (3,226,468,352 for the
   estimate). `Maximum concurrency` must be at least 1.00x.
6. Send a prompt that fills the context, then score 2,048 positions after 16,385 tokens (`docs/vllm.md`, "Scoring a
   text"), with `nvidia-smi --query-gpu=memory.used --format=csv -l 1` running. If either runs out of memory, turn vision
   off first, then lower the context in steps of 1,600.

## Draft study: `explore/qwen3.8-27b-w4a16-vllm-tune.yaml`

It needs the config above. With both files in a copy of the repo, `evalkit lint` passes. Each level of
`drafter_length` carries its own `kv_size`, because the bytes are true for one drafter only.

```yaml
description: "Qwen3.8-27B W4A16 on vLLM: how many tokens to draft, and how to read the prompt"
groups:
  vllm: {base: qwen3.8-27b-w4a16-vllm-mtp}
consider: [drafter_length, drafter_sampling, prefill_chunk]
options:
  drafter_length:        # every kv_size below is an ESTIMATE: replace it by the measured numbers
    levels:
      none: {settings: {drafter: null, kv_size: {per_token: 32768, per_request: 572522496}}}
      d1: {settings: {drafter: {max_tokens: 1}, kv_size: {per_token: 34816, per_request: 775421952}}}
      d3: {settings: {drafter: {max_tokens: 3}, kv_size: {per_token: 34816, per_request: 1109655552}}}
      d4: {settings: {drafter: {max_tokens: 4}, kv_size: {per_token: 34816, per_request: 1328021504}}}
```

`kv` is not in it: BF16 with the drafter should not fit at 65,536, so fp8 is part of the base.

## What evalkit cannot express, and what differs

Found while writing this; nothing under `evalkit/` was changed.

- **`kv_size` is one value.** A level that changes `kv` or `drafter` must repeat it, and a combination of two such options
  takes the last level's value, which is wrong for both. Nothing refuses a level that forgets it, and `consider: all` is
  unsafe on such a config. Missing: `kv_size` per `kv` and drafter, or the arithmetic for this architecture in
  `vllm.kv_cost`.
- **The adapter's block of 64 tokens is wrong for this model** (832 to 1,664). The `per_request` above makes up for it.
  The measuring text in `docs/vllm.md` leaves it out too.
- **The agent harnesses do not know a config's context.** `h2h3.py` plans for 65,536 tokens and shortens an agent's
  history only near that; `h2h2.py` never does. On a smaller context the server refuses the request (HTTP 400), evalkit
  takes that as the model's own end, and the files are graded as they are.
- `evalkit/structured.py` still says in its docstring that only `llama-server` and `external` enforce a grammar. vLLM
  does too, and the code asks the adapter.
- vLLM applies the temperature before top-p, top-k and min-p, llama.cpp after them. The Prelude configs have the same
  numbers on both engines, but the sampling is not exactly the same.
- Left out of `explore/options/vllm.yaml` on purpose: `--use-replayssm` (this model supports it only without a drafter,
  and no condition can say that) and `--performance-mode interactivity` (almost no effect with one request).

## Which suites Prelude can take on vLLM

At 28,672 tokens, by evalkit's own rule (`config_task_na`, in a temporary database):

- **n/a:** `contract-recall-2000-clauses` (a prompt of 45,084 tokens) and `short-images` (no vision; also n/a on Q8_0).
- **All others are asked**, with less room than the Q8_0 configs have at 65,536. `contract-recall-1000-clauses` has a
  prompt of about 24,400 tokens, which leaves about 4,300 for the reply. Reply budgets of 32,768 and 64,000 end at the
  context instead, and the agent suites end early as described above.
- **How often it matters:** in the short suites, prompt and reply of the stored Q8_0 answers were over 28,672 tokens
  in 14 of 60 with thinking and 2 of 60 without. Every one of those had already run into Q8_0's own limit, so these
  suites should compare well. The agent suites do not compare: the smaller context changes how the task ends. To compare
  the engines there, run Q8_0 at the same context.
