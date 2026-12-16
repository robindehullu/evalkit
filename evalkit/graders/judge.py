"""LLM judge (Claude) through the API: grader judge_api. For answers that can't be checked deterministically.

Task grader spec:
  - type: judge
    rubric: |                       # what a good answer must do; the pass bar
      1. ...
    reference: true                 # include the task's golden answer as the reference (default true if golden set)
    show_reasoning: false           # also show the model's reasoning text to the judge (default false)

Judge options (CLI / env): model (default claude-opus-5-5), effort (default high), concurrency, batch.
The judge is blind: it sees the task, the reference, the rubric and the answer, never the model or config name.
Credentials: ANTHROPIC_API_KEY, or ~/.config/evalkit/env with a line ANTHROPIC_API_KEY=..., or `ant auth login`.
"""
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .. import db
from .version import code

NAME = "judge_api"   # the grader name its grades are stored under (graders.GRADES_AS)

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_EFFORT = "high"
# $ per million tokens (input, output); batch = half price. Update when prices change.
PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50),
          "claude-fable-5-2": (8.0, 40.0)}

SYSTEM = (
    "You grade answers that AI models produced for a benchmark. You grade one answer at a time against the task, "
    "the reference answer (when given) and the rubric. You do not know which model wrote the answer; do not guess. "
    "Judge substance: correctness, completeness and following the task's instructions. Ignore length and style unless "
    "the rubric asks for them. Where the reference and the answer differ, decide whether the answer is still correct "
    "rather than requiring the same wording. Be strict about factual and logical errors.")

TEMPLATE = """<task>
{task}
</task>
{reference}<rubric>
{rubric}
</rubric>
{reasoning}<answer>
{answer}
</answer>

Grade the answer. For each rubric item give whether it is met and a one-line note. Then give an overall score from
0.0 (worthless) to 1.0 (fully correct and complete), and passed = true only if the answer meets the rubric's pass bar
(if the rubric names none: no substantive errors and the core question answered)."""

SCHEMA = {
    "type": "object",
    "properties": {
        "criteria": {"type": "array", "items": {
            "type": "object",
            "properties": {"criterion": {"type": "string"}, "met": {"type": "boolean"}, "note": {"type": "string"}},
            "required": ["criterion", "met", "note"], "additionalProperties": False}},
        "score": {"type": "number"},
        "passed": {"type": "boolean"},
        "summary": {"type": "string"},
    },
    "required": ["criteria", "score", "passed", "summary"],
    "additionalProperties": False,
}


def opts(o: dict) -> dict:
    return {"model": o.get("model") or os.environ.get("EVALKIT_JUDGE_MODEL") or DEFAULT_MODEL,
            "effort": o.get("effort") or os.environ.get("EVALKIT_JUDGE_EFFORT") or DEFAULT_EFFORT,
            "concurrency": int(o.get("concurrency") or 4)}


def version(gspec: dict, o: dict) -> str:
    """judge_api@<hash8>: the prompt it sends (build, with SYSTEM and TEMPLATE), the request (_params, with the output
    SCHEMA), how it reads the reply (verdict), the task's judge spec, the judge model and effort. The Claude Code
    judge (cc_judge) shares only `inputs`."""
    o = opts(o)
    return f"{NAME}@{db.sha([code(build, _params, verdict), gspec, o['model'], o['effort']])[:8]}"


def inputs(sample, tv, gspec) -> dict:
    """What both judges show of an answer: the task (with its system prompt), the reference, the rubric, the model's
    reasoning when the spec asks for it, and the answer; each already wrapped in its tags."""
    golden = json.loads(tv["golden"]) if tv["golden"] else None
    use_ref = gspec.get("reference", golden is not None)
    ref = f"<reference_answer>\n{golden if isinstance(golden, str) else json.dumps(golden)}\n</reference_answer>\n" \
        if use_ref and golden is not None else ""
    reasoning = f"<model_reasoning>\n{sample['reasoning']}\n</model_reasoning>\n" \
        if gspec.get("show_reasoning") and sample["reasoning"] else ""
    task = (f"[system prompt]\n{tv['system']}\n\n" if tv["system"] else "") + tv["prompt"]
    return {"task": task, "reference": ref, "rubric": gspec.get("rubric", "(no rubric: judge correctness)"),
            "reasoning": reasoning, "answer": sample["content"] or "(empty answer)"}


def build(sample, tv, gspec) -> dict:
    return {"system": SYSTEM, "messages": [{"role": "user", "content": TEMPLATE.format(**inputs(sample, tv, gspec))}]}


def _client():
    envf = Path.home() / ".config" / "evalkit" / "env"
    if envf.exists():
        for line in envf.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    try:
        import anthropic
    except ImportError:
        raise SystemExit("judge needs the anthropic package: uv sync --extra judge")
    return anthropic, anthropic.Anthropic()


def _params(req, o):
    return {"model": o["model"], "max_tokens": 16000, "system": req["system"], "messages": req["messages"],
            "output_config": {"effort": o["effort"], "format": {"type": "json_schema", "schema": SCHEMA}}}


def _parse(msg, o, batch):
    usage = msg.usage
    pin, pout = PRICES.get(o["model"], (0, 0))
    cost = (usage.input_tokens * pin + usage.output_tokens * pout) / 1e6 * (0.5 if batch else 1)
    extra = dict(judge_model=getattr(msg, "model", o["model"]), judge_raw=msg.to_json(),
                 input_tokens=usage.input_tokens, output_tokens=usage.output_tokens, cost_usd=round(cost, 5))
    return (*verdict(msg), extra)


def verdict(msg):
    """(score, passed, details) from the judge's reply."""
    if msg.stop_reason == "refusal":
        return None, None, {"error": "judge refused", "stop_details": str(msg.stop_details)}
    text = next((b.text for b in msg.content if b.type == "text"), "")
    try:
        r = json.loads(text)
    except ValueError:
        return None, None, {"error": "judge returned invalid JSON", "stop_reason": msg.stop_reason}
    r["score"] = max(0.0, min(1.0, float(r["score"])))
    return r["score"], bool(r["passed"]), r


def run(con, todo, o, batch, record, load):
    """Judge todo [(sid, gspec, version, state)]; record(con, sid, version, score, passed, details, extra) stores each
    result (a grade, or a correction when regrading)."""
    o = opts(o)
    anthropic, client = _client()
    reqs = {}
    for sid, gspec, ver, _ in todo:
        s, tv = load(con, sid)
        reqs[sid] = (build(s, tv, gspec), ver)
    print(f"judge: {len(reqs)} samples, model {o['model']}, effort {o['effort']}, {'batch' if batch else 'live'}",
          flush=True)
    total = 0.0
    if batch:
        from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
        from anthropic.types.messages.batch_create_params import Request
        b = client.messages.batches.create(requests=[
            Request(custom_id=f"s{sid}", params=MessageCreateParamsNonStreaming(**_params(req, o)))
            for sid, (req, _) in reqs.items()])
        print(f"batch {b.id} submitted; polling every 60 s (safe to Ctrl-C and rerun `evalkit grade --judge --batch "
              f"--batch-id {b.id}` later)", flush=True)
        total = collect_batch(con, client, b.id, reqs, o, record)
    else:
        def one(sid):
            req, ver = reqs[sid]
            msg = client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default",
                                              **_params(req, o))
            return sid, ver, msg
        with ThreadPoolExecutor(o["concurrency"]) as ex:
            futs = [ex.submit(one, sid) for sid in reqs]
            for f in as_completed(futs):
                try:
                    sid, ver, msg = f.result()
                except anthropic.APIError as e:
                    print(f"judge error: {type(e).__name__}: {e}", flush=True)
                    continue
                score, passed, details, extra = _parse(msg, o, False)
                record(con, sid, ver, score, passed, details, extra)
                total += extra["cost_usd"]
                print(f"  sample {sid}: score={score} passed={passed} (${extra['cost_usd']:.4f})", flush=True)
    print(f"judge cost: ${total:.4f}")


def collect_batch(con, client, batch_id, reqs, o, record) -> float:
    while True:
        b = client.messages.batches.retrieve(batch_id)
        if b.processing_status == "ended":
            break
        print(f"  {time.strftime('%T')} batch {b.processing_status}: {b.request_counts.processing} processing", flush=True)
        time.sleep(60)
    total = 0.0
    for r in client.messages.batches.results(batch_id):
        sid = int(r.custom_id[1:])
        if sid not in reqs:
            continue
        ver = reqs[sid][1]
        if r.result.type != "succeeded":
            print(f"  sample {sid}: batch result {r.result.type}", flush=True)
            continue
        score, passed, details, extra = _parse(r.result.message, o, True)
        record(con, sid, ver, score, passed, details, extra)
        total += extra["cost_usd"]
    return total
