# A model on Strata

Strata (github.com/Niko1221/Strata) keeps a MoE model's experts in RAM with a cache of them in VRAM. evalkit runs it
from a source checkout at a release tag, `~/src/Strata` (tested with v0.2.34), never through Strata's own setup or updater.
The engine's geometry is fixed when it is built, so there is one build per model shape, and a config's `build:` names
that engine program. Its keys are in `evalkit/engines/strata.py`; the configs `qwen4-35b-a3b-iq4xs-strata` and
`qwen3.8-flash-next-gsq-rco-q2-strata` are examples.

A GGUF is not a file Strata starts from: its own tools make a pack from it once, on the CPU and the disk (Qwen4
about 30 s, a 20 GB trunk and a 0.8 GB pack). evalkit builds no packs: the step is Strata's and changes with its
versions. As it was run for the example configs, from the checkout, with `P=.venv/bin/python` and `M=~/models/strata`:

```sh
# the engines, one per model shape
cmake -S engine -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DSTRATA_ENABLE_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=86
cmake --build build --target strata                       # Flash-Next
cmake -S engine -B build-q4lite -G Ninja -DCMAKE_BUILD_TYPE=Release -DSTRATA_ENABLE_CUDA=ON -DSTRATA_NATIVE_EXPERTS=ON \
      -DSTRATA_BUILD_TESTS=OFF -DSTRATA_GEOMETRY=q4_lite -DCMAKE_CUDA_ARCHITECTURES=86
cmake --build build-q4lite --target strata                # Qwen4
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -r terminal/requirements.txt
# Qwen4 UD-IQ4_XS (the same two steps for UD-Q4_K_XL)
$P terminal/tools/qwen4_split_gguf.py --gguf ~/models/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf --out $M/qwen4-35b-a3b-ud-iq4xs/trunk40.gguf
$P terminal/tools/iq_pack.py --gguf $M/qwen4-35b-a3b-ud-iq4xs/trunk40.gguf --out $M/qwen4-35b-a3b-ud-iq4xs/pack --compat-bf16
# the Qwen4 MTP drafter (shared by every Qwen4 quant)
$P terminal/tools/mtp_fetch.py fetch --family qwen4-35b-a3b --out $M/mtp-bf16-qwen4      # then: verify
$P terminal/tools/mtp_pack.py --src $M/mtp-bf16-qwen4 --experts q8_0 --out $M/mtp-bf16-qwen4/mtp-q8_0.gguf
$P terminal/tools/mtp_rt.py --gguf $M/mtp-bf16-qwen4/mtp-q8_0.gguf --out $M/qwen4-35b-a3b-mtp-rt
cp terminal/data/draft_vocab.bin $M/qwen4-35b-a3b-mtp-rt/       # setup's default subset (cjk)
# Flash-Next GSQ-RCO Q2_0
$P terminal/tools/iq_pack.py --gguf ~/models/Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf --out $M/qwen3.8-flash-next-gsq-rco-q2/pack
# the Flash-Next MTP drafter (its experts packed q2_0, Strata setup's choice for this model)
STRATA_MTP_MAX_MIN=0 $P terminal/tools/mtp_fetch.py fetch --family qwen3.8-flash-next --out $M/mtp-bf16-flash-next   # 5.21 GB
$P terminal/tools/mtp_pack.py --src $M/mtp-bf16-flash-next --experts q2_0 --out $M/mtp-bf16-flash-next/mtp-q2_0.gguf
$P terminal/tools/mtp_rt.py --gguf $M/mtp-bf16-flash-next/mtp-q2_0.gguf --out $M/qwen3.8-flash-next-mtp-rt
cp terminal/data/draft_vocab.bin $M/qwen3.8-flash-next-mtp-rt/
```

Then the config names each file the engine reads (`model.file` the pack, `native`, `dense`, `ple`, `profile`, and
`drafter` the `mtp_rt.py` folder), and evalkit hashes each one, every file of a folder. The draft vocabulary is a file
in the drafter folder, so choosing another one (`en` saves about 110 MiB of VRAM) is another config version.
`settings.drafter` is always stated: `mtp` with the drafter folder, or `lookup` without one, because a Qwen4 pack
drafts from the text it has seen even without a drafter.

evalkit writes Strata's run config (JSON) itself, beside the server's log in `data/logs/server-<config>-<time>/`, with
the engine's own log (`engine.log`). Read `engine.log` when a start fails: the server's log only
says that the engine ended. A run config of your own is never read.
