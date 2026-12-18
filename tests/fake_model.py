"""A made-up language model for the fake engines that score a text (fake_server.py, fake_strata_engine.py,
fake_flash_run.py): the same tokenizer and the same next-token log-probabilities in each, so their scores agree."""
import math

VOCAB = 50


def tokenize(text: str) -> list[int]:
    return [ord(c) % VOCAB for c in text]


def logsoftmax(context: list[int]) -> list[float]:
    """The log-probabilities of the token after `context`: peaked at a token the last few decide."""
    peak = (sum(context[-3:]) * 7 + len(context)) % VOCAB
    logits = [-math.sqrt((v - peak) % VOCAB) for v in range(VOCAB)]
    m = max(logits)
    lse = m + math.log(sum(math.exp(x - m) for x in logits))
    return [x - lse for x in logits]


def ranked(lps: list[float]) -> list[int]:
    """Token ids, most likely first (ties by id)."""
    return sorted(range(len(lps)), key=lambda v: (-lps[v], v))
