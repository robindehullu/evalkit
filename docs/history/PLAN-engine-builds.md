# Plan: one pinned llama.cpp, and builds that do not re-version every config

Written 2026-12-18. Status: **Part B implemented** (branch `claude/accepted-builds`, 2026-12-18), in a smaller form than first
proposed; section 4 says what was built and why it differs. Part A's build is done. Part C waits for a go-ahead.

## 1. Why

Two things came up while contributing results to VRAM Ladder:

1. The serving build (`~/src/llama-serve`, tag b13171, 2026-12-10) is not a fork. It is mainline llama.cpp with no
   local patches, so "upgrade to current" is a rebuild of a newer tag, not a merge.
2. Today **any** new llama.cpp commit makes a new version of **every** llama-server config, so every answer of every
   config is out of date and the queue runs it all again. A rebuild for an unrelated fix (a Vulkan or Metal change, a
   new model arch we do not run) costs the same as a change to the CUDA kernels we do use.

Goal: moving to a newer build costs reruns only when it plausibly changes what a config answers or how fast it
answers, and we have evidence of that, not on every commit.

## 2. What is true today

Read from the code and the machine on 2026-12-18. Nothing here was run against a new build.

- **The serving build.** `configs/*.yaml` set `build: ~/src/llama-serve/build/bin/llama-server`.
  `~/src/llama-serve` is a git worktree of `ggml-org/llama.cpp`, detached at `b13171` (commit `88405c1af`), clean.
  `~/bin/build-llama-server.sh` builds only the `llama-server` target (CUDA, Release).
- **The frozen checkout.** `~/src/llama.cpp` is on master at `63b4b303b` (2026-10-26) with CUDA, CPU and Vulkan
  builds from October. The build script's comment says they stay frozen for benchmark comparability. No config uses
  them. Its `llama-bench` cannot load Qwen4 (`unknown pre-tokenizer type: 'qwen4'`).
- **No `llama-bench` in the serving build.** evalkit never calls `llama-bench`; it measures speed through the server.
- **How a build becomes identity.** `engines/llama_server.py:build()` returns the last two lines of
  `llama-server --version` plus `commit` and `dirty` from git (`git_state`). `configs.resolve` puts that under
  `build` in the spec and `db.config_hash` hashes the whole spec except `launch`. Same name, different commit gives a
  different hash, so a new config version. Nothing in the hash says which changes matter.
- **What a new version costs.** Earlier answers of an older config version count as out of date and run again
  (DESIGN.md, "Task versions" and "What counts, and why").
- **Not part of identity today** (so already lenient): the CUDA driver and toolkit (`environment`), the port, the
  host, file paths, the llama-swap version (`engines/external.py` has no `build`).
- **Upstream now.** Latest tag I saw is `b13465` (commit `630552ef9` +7). That is 301 commits after b13171.
  Every flag the configs use still exists in `common/arg.cpp` at master; `--moe-cache-mib` and `--load-mode` each
  gained a second mention, and `--moe-cache-fit` is new.
- **Existing evidence tool.** `evalkit/explore.py` already measures next-token distributions at 256 positions
  (`distributions`, `kl_compare`, `PROBE`: `kl_max` 0.003; rounding noise is about 1e-4). `kl_*` probe settings are
  there to decide whether a setup changes the model's output. This plan reuses it.

## 3. Part A: `llama-bench` for VRAM Ladder (small, no re-versioning)

Build the `llama-bench` target in the **serving** checkout, at the same commit evalkit already runs.

- Extend `~/bin/build-llama-server.sh` to build `llama-server llama-bench` (one `--target` list, same flags).
- Confirm `git -C ~/src/llama-serve status` stays clean afterwards (a dirty tree marks the build `dirty` and would
  make a new version of every config). `build/` must be ignored by git; check before building.
- Run the Ladder uploads with `--llama-bench ~/src/llama-serve/build/bin/llama-bench`. Pending upload:
  Qwen4-35B-A3B UD-Q4_K_XL. Let llama.cpp place the layers, as the configs do with `-ngl auto`: llama-bench at
  b13171 has `--fit-target <MiB>` (and `--fit-ctx`), which runs the same fit. Do not hand-pick `--ncmoe`: the
  configs never use it, and the measured spill is small (~3.9 GiB of experts at 108k context with the MTP drafter,
  explore/LEARNINGS.md), less still at llama-bench's short context. `--ncmoe 20` would put far more experts on the
  CPU and understate the speed. Pass `-lzm off` so the n-gram table sits in RAM as in the config. Check the
  placement in the dry run, and give a fixed `-ncmoe` only if VRAM Ladder requires one, read from what the fit chose.
  IQ4_XS needs no offload at all (every expert fits in VRAM).
- Rebuilding changes `llama-server`'s file if any library is relinked, so build while the queue is on hold, and run
  `evalkit sync` afterwards to see that no config got a new version. If one did, stop and find out why.

This part does not depend on the rest.

## 4. Part B: another build that counts as the same setup (implemented)

What was built is in `evalkit/builds.py` (owner), DESIGN.md "Configs" (why) and README.md "A new build of the
engine" (how). In short: a study compares the old and the new build (`build` in a change), `evalkit builds accept
<study>` checks the evidence per group and stores, in table `accepted_build`, the hash each covered config version's
setup has on the new build; `db.version_for` then gives the old version for it, so its answers stay current. Every
run records the build it used (`run.engine_build`), and a leaderboard row whose answers come from two builds is
tagged.

How it differs from the first proposal, and why (measured read-only on 2026-12-18):

- **No epochs, and `build()` stays exact.** Returning the reference's values for a member build would have made the
  two builds look identical to the very study that compares them. Only the version lookup knows about acceptances.
- **A study is the comparison.** It already had interleaved rounds, KL, speed, hold and resume; it only lacked
  `build` in a change. No new command that starts servers, no queue item kind, no comparison table.
- **Not by build path, and per setup.** Paths are no part of identity, and moving the checkout would have broken a
  path-based membership. An acceptance covers the config versions whose server setup a group measured, so a failing
  setup does not hold back the others.
- **A table, not `builds.yaml`.** The evidence is database rows; an acceptance is a recorded correction made by an
  evalkit command (like `grade_override`). (Decided by the user, 2026-12-18.)
- **Limits.** KL at most 0.003 (the studies' `kl_max`) and the same top token at 99% of the positions, for builds
  only (`explore.BUILD_TOP1`). Studies keep KL alone: with the 99% rule, 4 of the 5 stored study picks would flip,
  every expert-cache setting among them (96.9-98.4% same top token). The same build against itself measured KL 0 and
  100% in all 6 stored cases. (Decided by the user, 2026-12-18.)
- **Speed is recorded, not judged.** Round-to-round noise is 0.3% median, 1.4% at most, but a faster build still
  gives the same answers; forcing reruns for it would defeat the purpose. (Decided by the user, 2026-12-18.)
- **The reference is the version's own build,** never one accepted for it, so differences cannot add up.

## 5. Part C: moving to a newer llama.cpp (the first use)

1. **Pick the target.** A release tag, not "master": the latest `bNNNNN` at the time (b13465 or newer). Pin it in
   the worktree name and in the build log, like `~/llm/build-b13171.log`.
2. **A second worktree, not an in-place move.** `git -C ~/src/llama.cpp worktree add ~/src/llama-serve-next <tag>`,
   built with the same script, parameterised by source and build dir. `~/src/llama-serve` and the configs stay on
   b13171 until the comparison passes. The queue can keep running.
3. **Read what changed for us** before building: the changes that touch code we run. From the log between the two
   tags, these need a careful look (they are why this is not a blind bump):
   - `4e3b93a46` CUDA: fix one-column MUL_MAT_ID mat-vec store past the expert rows, and `4530d1c83` keep
     MUL_MAT_ID tiles contiguous per expert: expert kernels, may change results.
   - Several `moe-cache` commits (`f8b2ea0be`, `d8f2a2a26`, `c4b6890f8`, `864f14b86`, `0c93da0d7`): our Qwen4 and
     Flash Next configs use `--moe-cache-mib`; behaviour and speed may move.
   - `6d44fea7e` Qwen4 DFlash fix, `e24105dc9` DFlash vocabulary export, `3ea58b123` built-in MTP for another model.
   - `bc90d5510` `llama serve` uses service mode: probably irrelevant to `llama-server`, **not verified**.
4. **Compare in a study** (README.md, "A new build of the engine"): groups Prelude, Qwen4 IQ4_XS and Qwen4 Q4_K_XL,
   `race: false`, queued. A flag that is accepted but changed meaning is the case the probe exists for.
5. **`evalkit builds accept <study>`** (`--dry-run` first), then repoint the configs' `build:` and `evalkit sync`.
   Setups that fail get new versions and rerun; the others keep their answers. Give the configs without answers the
   new build before their first run.
6. **Clean up later.** Keep the old build while any config (archived ones too) names it, or answers depend on it as
   the reference: a build that no longer resolves makes those answers out of date. Do not rebuild a checkout with
   full git history: its version line says `build 1` because it is shallow, and another number is another hash.
   Update `patches/README.md` and the build script's comment when the frozen October checkout goes.

## 6. Cost, as measured

Current answers at stake: about 6.5 GPU hours in 4 configs (2 Prelude, 2 Qwen4); the four newer llama-server configs
have no answers yet. The comparison: 3 distinct server setups (the two Prelude configs share one) x 2 builds x 2
rounds = 12 server starts of 2-5 minutes, about 40 minutes.

## 7. What was not verified

- That b13465 loads each of our models, or that any config runs on it. Nothing was built.
- Whether the CUDA and MoE-cache commits in 5.3 change outputs or speed. That is exactly what `compare` decides.
- Whether llama-swap's binary (`~/llm/config.yaml`) is the serving build. Not read.
- The `llama serve` service-mode commit's effect on `llama-server`.
- That `~/src/llama-serve/build/` is ignored by git. Part A must check it before building.
- How llama-bench's `--fit-target` places Qwen4-35B-A3B Q4_K_XL on the 24 GiB RTX 3090, how many expert layers end
  up on the CPU, and whether it handles the n-gram table (second file) like the server. Not run; the layer count
  was not read either (the GGUF reader needs numpy, which no Python here has).
