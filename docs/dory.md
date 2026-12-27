# Dory 2.0 on its own builds

Dory 2.0 (a looped model: its middle 24 layers run 1 to 4 times per token) is not in upstream llama.cpp or vLLM yet.
Each engine has a separate build that only the `dory-2.0-4b-*` configs point at. Both forks are the ones NVIDIA's model
card names.

| Engine | Build | Source | Upstream |
|---|---|---|---|
| llama.cpp | `~/src/llama-dory` | github.com/shan18/llama.cpp at `c7a2009584dce855eb7dece379010e89f1ceb521` | ggml-org/llama.cpp#32766 |
| vLLM | `~/src/vllm-dory/.venv` | github.com/fladhak/vllm at `ff70447f1857821d232112f52091037130156fb5` | vllm-project/vllm#69214 |

## Install

```sh
git clone --branch nemotron-academia https://github.com/shan18/llama.cpp.git ~/src/llama-dory
git -C ~/src/llama-dory checkout --detach c7a2009584dce855eb7dece379010e89f1ceb521
cmake -S ~/src/llama-dory -B ~/src/llama-dory/build -DCMAKE_BUILD_TYPE=Release -DGGML_CUDA=ON -DGGML_CUDA_GRAPHS=ON \
  -DGGML_NATIVE=ON -DCUDAToolkit_ROOT=/usr/local/cuda -DCMAKE_CUDA_COMPILER=/usr/local/cuda/bin/nvcc \
  -DLLAMA_OPENSSL=ON -DLLAMA_BUILD_UI=OFF -DLLAMA_BUILD_TESTS=OFF
cmake --build ~/src/llama-dory/build --target llama-server llama-fit-params --parallel
```

```sh
uv venv --python 3.12 ~/src/vllm-dory/.venv
VLLM_USE_PRECOMPILED=1 VLLM_PRECOMPILED_WHEEL_COMMIT=0b5a44fe08c86883a71223ec2920865ca5c1a227 \
  uv pip install --python ~/src/vllm-dory/.venv/bin/python \
  "vllm @ git+https://github.com/fladhak/vllm.git@ff70447f1857821d232112f52091037130156fb5"
uv pip freeze --python ~/src/vllm-dory/.venv/bin/python > ~/src/vllm-dory/requirements.lock
```

## Loops

llama.cpp fixes the count when the server starts (`--override-kv dory2.num_loops=int:N`); vLLM takes a default in
`--hf-overrides` and also a count per request. Each count is its own config.

## Back to upstream

When both pull requests are in a release, point the configs' `build:` at the usual llama.cpp and vLLM builds and delete
the two folders. A new build keeps the config version and its answers, unless the upstream support needs other
arguments.

## Smoke test of the llama.cpp build

On an RTX 3090 at 110,592 context, outside evalkit's runner (nothing stored), on three math tasks:

| Loops | GPU memory in use | Generation speed | Right answers |
|---|---|---|---|
| 1 | 10.7 GB | 82 tok/s | 2 of 3 |
| 2 | 12.0 GB | 58 tok/s | 3 of 3 |
| 4 | 14.7 GB | 37 tok/s | 3 of 3 |

The memory includes about 0.45 GB held by the desktop. All layers run on the GPU. Tool calls and switching thinking off
work. Some of these replies held stray `</think>` tags and a repeated answer line. That was evalkit's answer grammar, not the
fork: it did not let a reply end after `</think>ANSWER: 20` (`evalkit/structured.py`, "Thinking"). With the grammar corrected,
the coin-flip question at 2 loops gave no tags on 4 seeds, against 4 to 6 on each before.

## First start of the vLLM build

`kv_size: {per_token: 36864, per_request: 61341696}` at 2 loops, in BF16, with blocks of 128 tokens. Measured on 2026-12-27
at contexts of 32,768 and 65,536 as docs/vllm.md says, then checked at 110,592: 4,140,564,480 bytes give 1.00x.

- `per_token` is 4,096 bytes for each time a layer with full attention runs: 3 such layers outside the loop and 3 inside it.
  So other loop counts need another value; calculated, not measured, 24,576 at 1 loop and 61,440 at 4.
- `per_request` is 13 blocks of 128 tokens at this `per_token`. If the number of blocks stays the same, that is 102,236,160 at
  4 loops, the value in `dory-2.0-4b-loops4-bf16-vllm-nothink`. Not measured.
- The card held 12.3 GB at 110,592. The first start took 129 s, later ones 55 s.
- A prompt of 107,630 tokens was answered in 31.5 s, and a code word at its start was repeated correctly. The one short
  sum asked, 17×23+5, was right with thinking on, and the reasoning came in its own field.
- Thinking is set per request (`request_extra`): `chat_template_kwargs: {enable_thinking: false}` turns it off, and
  `thinking_token_budget: 512` makes vLLM write `</think>` after 512 tokens; it needs `--reasoning-parser`. Read in the source,
  not tried.
- Not tried on vLLM: tool calls.
