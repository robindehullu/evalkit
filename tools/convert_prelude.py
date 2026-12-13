#!/usr/bin/env python3
"""Convert OpenEuroLLM Prelude (Qwen3 arch + 256k Metaspace/byte-fallback tokenizer) to GGUF.

llama.cpp registers Qwen3ForCausalLM with a GPT-2 style BPE vocab, which fails on Prelude's SentencePiece-style
tokenizer.json. This wrapper makes Qwen3 use the converter's own LlamaHf (SentencePiece from tokenizer.json) path,
with no space prefix and Metaspace prepend scheme "never", matching tokenizer.json. Usage: same args as
convert_hf_to_gguf.py, run with the ~/bench/flung venv.
"""
import sys
from pathlib import Path

LLAMA = Path.home() / "src/llama-serve"
sys.path[:0] = [str(LLAMA), str(LLAMA / "gguf-py")]

import conversion.qwen as qwen  # noqa: E402
import transformers  # noqa: E402

# tokenizer_config.json was written by transformers 5 ("backend": "tokenizers"); transformers 4.57 maps
# tokenizer_class LlamaTokenizer to the slow SentencePiece class, which needs a tokenizer.model Prelude lacks.
# Build the fast tokenizer straight from tokenizer.json with the same special tokens.
_orig = transformers.AutoTokenizer.from_pretrained


def _fast(path, *a, **kw):
    p = Path(path)
    if (p / "tokenizer.json").is_file() and (p / "config.json").is_file() and \
            '"qwen3"' in (p / "config.json").read_text():
        import json
        tc = json.loads((p / "tokenizer_config.json").read_text())
        specials = [t for t in tc.get("extra_special_tokens", []) if isinstance(t, str)]
        return transformers.PreTrainedTokenizerFast(
            tokenizer_file=str(p / "tokenizer.json"), bos_token=tc.get("bos_token"), eos_token=tc.get("eos_token"),
            unk_token=tc.get("unk_token"), pad_token=tc.get("pad_token"), additional_special_tokens=specials)
    return _orig(path, *a, **kw)


transformers.AutoTokenizer.from_pretrained = _fast


def set_vocab(self):
    """SentencePiece-style vocab from tokenizer.json. Prelude's tokenizer is BPE (byte fallback, Metaspace) and
    llama.cpp's SPM tokenizer merges by score, so scores must follow the BPE merge order. Vocab ids follow it
    (checked: 0 inversions over 261k merges), so normal tokens get score -(rank by id); bytes 0; control -1000.
    Added tokens that are not special (<think>, <tool_call>, ...) become USER_DEFINED, so they stay one token."""
    import json

    import gguf
    vocab = gguf.LlamaHfVocab(self.dir_model)
    tj = json.loads((self.dir_model / "tokenizer.json").read_text())
    nonspecial = {a["id"] for a in tj["added_tokens"] if not a["special"]}
    tokens, scores, types, rank = [], [], [], 0
    for i, (text, _score, tt) in enumerate(vocab.all_tokens()):
        if i in nonspecial:
            tt, sc = gguf.TokenType.USER_DEFINED, -1000.0
        elif tt == gguf.TokenType.NORMAL:
            sc, rank = -float(rank), rank + 1
        elif tt == gguf.TokenType.BYTE:
            sc = 0.0
        else:
            sc = -1000.0
        tokens.append(text)
        scores.append(sc)
        types.append(tt)
    assert len(tokens) == vocab.vocab_size
    w = self.gguf_writer
    w.add_tokenizer_model("llama")
    w.add_tokenizer_pre("default")
    w.add_token_list(tokens)
    w.add_token_scores(scores)
    w.add_token_types(types)
    w.add_add_space_prefix(False)
    gguf.SpecialVocab(self.dir_model, n_vocab=len(tokens)).add_to_gguf(w)   # also sets prepend_scheme "never"


qwen.Qwen3Model.set_vocab = set_vocab

import convert_hf_to_gguf  # noqa: E402

convert_hf_to_gguf.main()
