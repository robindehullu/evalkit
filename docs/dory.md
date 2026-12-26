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
