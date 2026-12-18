"""The quality check on a fixed text: every setup reads the same tokens, and at each position gives the probability of
the text's real next token. The score of a position is -log p, capped at CLAMP: lower is better. The model writes
nothing, so answers cannot drift apart, and a difference has a direction (worse or better), which a KL divergence
has not. The absolute value means little (most of it is the text): only differences on the same tokens count.

This module owns
  - the text: explore/text/<version>/, whose text.yaml names its segments and their scored positions (`load`); its
    hash covers every file it names, so a changed text is a new version;
  - its token ids, made with the model's own tokenizer through the engine's adapter (`token_ids`); two scores
    compare only on identical ids, so scores never compare different tokenizers (model families);
  - which positions an engine scores: its adapter's `score_positions` picks the text's `few` or `many`;
  - the stored form of a score, `Score.extra()`: explore_measure.extra of a `score` probe row;
  - the comparison of two scores (`compare`): the difference per position, its 95% margin, the positions both
    have, changed predictions where the reference was sure, and the KL. What the numbers mean for a study (the same,
    holds, differs) is explore's to judge.

How an engine scores is its adapter's (Engine.scores, Engine.logprobs): llama.cpp on the study's running server,
Strata and QEngine in a program of their own, started through runner.gpu_process (recorded in table model_server
like a server, stopped on the way out). Scoring takes no GPU lease: its caller holds it.
"""
import functools
import hashlib
import json
import math
import statistics
from dataclasses import dataclass
from pathlib import Path

import yaml

from . import configs, engines, paths, runner
from .engines import ScoreError

VERSION = "v1"   # the text scores are made on today
CLAMP = 10.0     # -log p counts at most this much on every engine: one absurd position moves the mean a bounded amount
BLOCK = 20       # positions per block: neighbours are not independent, so the margin comes from block means
Z95 = 1.96
SURE = 0.5       # the reference is sure of a position when its two most likely tokens are this far apart (log p)
TOP = 10         # most likely tokens kept per position, for the KL and the changed predictions
DECIMALS = 4     # log p is stored rounded to this


class NotComparable(ValueError):
    """Two scores of different texts or different token ids (another tokenizer), or with no position in common."""


# ---------- the text ----------

@dataclass(frozen=True)
class Segment:
    name: str
    text: str
    first: int   # the context length of the first scored position: its real next token is ids[first]
    few: int     # positions scored by an engine that pays one request per position
    many: int    # positions scored by the others; the few are the start of the many


@dataclass(frozen=True)
class Text:
    version: str
    hash: str
    segments: tuple[Segment, ...]


def load(version: str = VERSION, root: Path | None = None) -> Text:
    """A version of the text (explore/text/<version>/), with the hash of its layout and of every file it names."""
    d = Path(root or paths.root()) / "explore" / "text" / version
    layout = (d / "text.yaml").read_bytes()
    h = hashlib.sha256(layout)
    segments = []
    for s in yaml.safe_load(layout)["segments"]:
        raw = (d / s["file"]).read_bytes()
        h.update(f"\0{s['file']}\0{len(raw)}\0".encode() + raw)
        segments.append(Segment(s["name"], raw.decode("utf-8"), int(s["first"]), int(s["few"]), int(s["many"])))
    names = [s.name for s in segments]
    if len(set(names)) != len(names) or any(not (1 <= s.first and 0 < s.few <= s.many) for s in segments):
        raise ValueError(f"{d / 'text.yaml'}: segment names must differ, and 1 <= first, 0 < few <= many")
    return Text(version, h.hexdigest(), tuple(segments))


def token_ids(cfg: dict, text: Text, base: str | None = None) -> list[list[int]]:
    """Each segment's token ids, made with the model's own tokenizer (the config's engine; base: its running server,
    for an engine that tokenizes there), cut to what its `many` positions read."""
    cfg = configs.expand(cfg)
    out = []
    for s, ids in zip(text.segments, engines.of(cfg).tokenize(cfg, [s.text for s in text.segments], base=base)):
        if len(ids) <= s.first:
            raise ScoreError(f"the tokenizer makes {len(ids)} tokens of segment {s.name}: none left to score after"
                             f" {s.first}")
        out.append(list(ids[: s.first + s.many]))
    return out


def ids_hash(ids: list[list[int]]) -> str:
    return hashlib.sha256(json.dumps(ids, separators=(",", ":")).encode()).hexdigest()


def scored(segment: Segment, ids: list[int], which: str) -> int:
    """How many positions of a segment are scored: its `few` or `many`, fewer when its tokens end first."""
    return min({"few": segment.few, "many": segment.many}[which], len(ids) - segment.first)


# ---------- a score ----------

@dataclass(frozen=True)
class Scores:
    """One segment's scores: at context lengths first, first + 1, ..., log p of the real next token, and the most
    likely tokens ((id, log p), most likely first)."""
    name: str
    first: int
    lp: tuple[float, ...]
    top: tuple[tuple[tuple[int, float], ...], ...]


@dataclass(frozen=True)
class Score:
    text: str        # the version
    text_hash: str
    ids_hash: str    # of every segment's token ids: equal only with the same tokenizer
    segments: tuple[Scores, ...]

    @property
    def positions(self) -> int:
        return sum(len(s.lp) for s in self.segments)

    def mean(self) -> float:
        """The score: mean -log p, capped at CLAMP. Lower is better; it compares only with a score of the same ids."""
        return statistics.fmean(min(-lp, CLAMP) for s in self.segments for lp in s.lp)

    def extra(self) -> dict:
        """The stored form (explore_measure.extra of a `score` probe): per segment its first context length, the
        log p of each position, and each position's most likely tokens as one flat list [id, log p, id, log p, ...]."""
        return {"text": self.text, "text_hash": self.text_hash, "ids_hash": self.ids_hash,
                "segments": [{"name": s.name, "first": s.first, "lp": list(s.lp),
                              "top": [[x for pair in t for x in pair] for t in s.top]} for s in self.segments]}

    @classmethod
    def from_extra(cls, d: dict) -> "Score":
        return cls(d["text"], d["text_hash"], d["ids_hash"], tuple(
            Scores(s["name"], s["first"], tuple(s["lp"]),
                   tuple(tuple(zip(t[0::2], t[1::2])) for t in s["top"])) for s in d["segments"]))


def _top(listed, top: int) -> tuple[tuple[int, float], ...]:
    """The `top` most likely of an engine's listed tokens, most likely first (ties by id), log p rounded."""
    best = sorted(((int(i), float(lp)) for i, lp in listed), key=lambda x: (-x[1], x[0]))[:top]
    return tuple((i, round(lp, DECIMALS)) for i, lp in best)


def score(cfg: dict, logdir: Path, base: str | None = None, text: Text | None = None, positions: str | None = None,
          top: int = TOP) -> Score:
    """Score a config (its yaml, as configs.load_all gives it) on the text (default: today's version). base: the URL of
    its running server, for an engine that scores there (llama.cpp); the others start a program of their own, with
    its log in logdir. positions: the text's `few` or `many` (default: what the engine's adapter says). A failure, a
    position left out included, raises ScoreError."""
    cfg = configs.expand(cfg)
    eng = engines.of(cfg)
    if not eng.scores:
        raise ValueError(f"engine {eng.name} cannot score a text")
    text = text or load()
    ids = token_ids(cfg, text, base)
    which = positions or eng.score_positions
    seqs = [(i, s.first, scored(s, i, which)) for s, i in zip(text.segments, ids)]
    launch = functools.partial(runner.gpu_process, eng, f"score-{cfg.get('name') or eng.name}", logdir=Path(logdir))
    got = eng.logprobs(cfg, seqs, top, base=base, launch=launch)
    out = []
    for s, (_, first, n), rows in zip(text.segments, seqs, got):
        if len(rows) != n:
            raise ScoreError(f"segment {s.name}: {len(rows)} of {n} positions scored")
        out.append(Scores(s.name, first, tuple(round(r.lp, DECIMALS) for r in rows),
                          tuple(_top(r.top, top) for r in rows)))
    return Score(text.version, text.hash, ids_hash(ids), tuple(out))


# ---------- comparing two scores ----------

@dataclass(frozen=True)
class Comparison:
    """A candidate's score against a reference's, on the positions both have."""
    difference: float   # mean (candidate - reference) of the capped -log p: positive is worse
    margin: float       # 95% half-width of the difference, from block means; inf with fewer than two blocks
    n: int              # positions both have
    reference: float    # the reference's mean capped -log p on those positions
    candidate: float    # the candidate's
    sure: int           # positions where the reference was sure (its top two at least SURE apart)
    changed: int        # of those, where the candidate's most likely token is another
    kl: float           # mean KL(reference || candidate) from the most likely tokens


def kl(p_top, q_top) -> float:
    """KL(p || q) of one position from two lists of most likely tokens ((id, log p), most likely first): over p's
    tokens plus one bucket for the rest of p's probability. A token q does not list gets q's last listed log p, an
    upper bound on its probability, so the KL is slightly understated."""
    q, floor = dict(q_top), q_top[-1][1]
    ps = [math.exp(lp) for _, lp in p_top]
    qs = [math.exp(q.get(i, floor)) for i, _ in p_top]
    pr, qr = max(1 - sum(ps), 1e-10), max(1 - sum(qs), 1e-10)
    return max(0.0, sum(a * math.log(a / max(b, 1e-12)) for a, b in zip(ps, qs)) + pr * math.log(pr / qr))


def _blocks(xs: list[float]) -> list[float]:
    """Means of len // BLOCK nearly equal consecutive blocks (at least one); the first ones take one more."""
    k = max(1, len(xs) // BLOCK)
    size, extra = divmod(len(xs), k)
    out, i = [], 0
    for b in range(k):
        j = i + size + (b < extra)
        out.append(statistics.fmean(xs[i:j]))
        i = j
    return out


def compare(reference: Score, candidate: Score) -> Comparison:
    """The candidate against the reference on the positions both have. NotComparable unless both scored the same
    text into the same token ids."""
    if reference.text_hash != candidate.text_hash:
        raise NotComparable(f"scored on different texts ({reference.text} {reference.text_hash[:12]},"
                            f" {candidate.text} {candidate.text_hash[:12]})")
    if reference.ids_hash != candidate.ids_hash:
        raise NotComparable("the text was cut into different token ids (another tokenizer)")
    cand = {s.name: s for s in candidate.segments}
    diffs, blocks, ref_nll, cand_nll, kls = [], [], [], [], []
    sure = changed = 0
    for r in reference.segments:
        c = cand.get(r.name)
        if c is None:
            continue
        n = min(len(r.lp), len(c.lp))
        d = []
        for i in range(n):
            rn, cn = min(-r.lp[i], CLAMP), min(-c.lp[i], CLAMP)
            ref_nll.append(rn)
            cand_nll.append(cn)
            d.append(cn - rn)
            kls.append(kl(r.top[i], c.top[i]))
            if len(r.top[i]) > 1 and r.top[i][0][1] - r.top[i][1][1] >= SURE:
                sure += 1
                changed += r.top[i][0][0] != c.top[i][0][0]
        if d:
            diffs += d
            blocks += _blocks(d)
    if not diffs:
        raise NotComparable("the two scores have no position in common")
    margin = Z95 * statistics.stdev(blocks) / math.sqrt(len(blocks)) if len(blocks) > 1 else math.inf
    return Comparison(difference=statistics.fmean(diffs), margin=margin, n=len(diffs),
                      reference=statistics.fmean(ref_nll), candidate=statistics.fmean(cand_nll),
                      sure=sure, changed=changed, kl=statistics.fmean(kls))
