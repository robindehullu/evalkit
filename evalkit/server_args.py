"""llama-server arguments: which spellings name the same flag, and reading or changing one flag in an argv list.

Every place that reads or changes a config's server arguments goes through here, so `-c 65536` and
`--ctx-size 65536` are the same setting everywhere.
"""
import re

# Spellings of one flag, from `llama-server --help` of the build the configs use. Negations (--no-x) are flags of
# their own.
SPELLINGS = [
    ("-t", "--threads"), ("-tb", "--threads-batch"), ("-c", "--ctx-size"), ("-n", "--predict", "--n-predict"),
    ("-b", "--batch-size"), ("-ub", "--ubatch-size"), ("-fa", "--flash-attn"),
    ("-kvo", "--kv-offload"), ("-nkvo", "--no-kv-offload"), ("-ctk", "--cache-type-k"), ("-ctv", "--cache-type-v"),
    ("-lm", "--load-mode"), ("-lzm", "--lazy-mode"), ("--ple", "--shard"), ("-dev", "--device"),
    ("-ot", "--override-tensor"), ("-cmoe", "--cpu-moe"), ("-ncmoe", "--n-cpu-moe"), ("-ncffn", "--n-cpu-ffn"),
    ("-ngl", "--gpu-layers", "--n-gpu-layers"), ("-sm", "--split-mode"), ("-ts", "--tensor-split"),
    ("-mg", "--main-gpu"), ("-fit", "--fit"), ("-fitt", "--fit-target"), ("-fitc", "--fit-ctx"), ("-m", "--model"),
    ("-s", "--seed"), ("-nr", "--no-repack"), ("--temp", "--temperature"),
    ("-ctxcp", "--ctx-checkpoints", "--swa-checkpoints"), ("-cms", "--checkpoint-min-step"),
    ("-cram", "--cache-ram"), ("-kvu", "--kv-unified"), ("-no-kvu", "--no-kv-unified"), ("-np", "--parallel"),
    ("-cb", "--cont-batching"), ("-nocb", "--no-cont-batching"), ("-mm", "--mmproj"),
    ("-mmdev", "--mmproj-device"), ("-a", "--alias"), ("-to", "--timeout"), ("-rea", "--reasoning"),
    ("-sps", "--slot-prompt-similarity"),
    ("--spec-draft-model", "-md", "--model-draft"),
    ("--spec-draft-ngl", "-ngld", "--gpu-layers-draft", "--n-gpu-layers-draft"),
    ("--spec-draft-device", "-devd", "--device-draft"),
    ("--spec-draft-type-k", "-ctkd", "--cache-type-k-draft"), ("--spec-draft-type-v", "-ctvd", "--cache-type-v-draft"),
    ("--spec-draft-override-tensor", "-otd", "--override-tensor-draft"),
    ("--spec-draft-cpu-moe", "-cmoed", "--cpu-moe-draft"),
    ("--spec-draft-n-cpu-moe", "--spec-draft-ncmoe", "-ncmoed", "--n-cpu-moe-draft"),
    ("--spec-draft-threads", "-td", "--threads-draft"), ("--spec-draft-threads-batch", "-tbd", "--threads-batch-draft"),
    ("--draft", "--draft-n", "--draft-max"), ("--draft-min", "--draft-n-min"),
    ("--spec-draft-p-min", "--draft-p-min"), ("--spec-draft-p-split", "--draft-p-split"),
]
_SAME = {s: g[0] for g in SPELLINGS for s in g}


def same(flag: str) -> str:
    """One name for every spelling of a flag."""
    return _SAME.get(flag, flag)


def is_flag(token: str) -> bool:
    """`--x` or `-x`; `-1` and other negative numbers are values."""
    return token.startswith("--") or bool(re.fullmatch(r"-[a-zA-Z][a-zA-Z-]*", token))


def _positions(args: list, flag: str) -> list[int]:
    """Where the flag stands (any spelling), skipping values."""
    out, key, i = [], same(flag), 0
    while i < len(args):
        if is_flag(args[i]) and same(args[i]) == key:
            out.append(i)
        i += 1 + _has_value(args, i)
    return out


def _has_value(args: list, i: int) -> bool:
    return is_flag(args[i]) and i + 1 < len(args) and not is_flag(args[i + 1])


def has(args: list, flag: str) -> bool:
    return bool(_positions([str(a) for a in args], flag))


def get(args: list, flag: str) -> str | None:
    """The flag's value (the last one given, as llama-server reads it), or None when the flag is absent or bare."""
    args = [str(a) for a in args]
    pos = [i for i in _positions(args, flag) if _has_value(args, i)]
    return args[pos[-1] + 1] if pos else None


def drop(args: list, flag: str) -> list:
    """The arguments without the flag (every spelling) and its value."""
    args = [str(a) for a in args]
    for i in reversed(_positions(args, flag)):
        del args[i:i + 1 + _has_value(args, i)]
    return args


def put(args: list, flag: str, value) -> list:
    """The flag set to `value`, once: in place of its first occurrence (keeping that spelling), else at the end."""
    args = [str(a) for a in args]
    pos = _positions(args, flag)
    if not pos:
        return args + [flag, str(value)]
    first = pos[0]
    for i in reversed(pos[1:]):
        del args[i:i + 1 + _has_value(args, i)]
    if _has_value(args, first):
        args[first + 1] = str(value)
    else:
        args.insert(first + 1, str(value))
    return args
