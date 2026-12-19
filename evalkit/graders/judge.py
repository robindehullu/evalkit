"""What the judge is shown of an answer. The Claude Code judge (cc_judge) reads this."""
import json


def inputs(sample, tv, gspec) -> dict:
    """What both judges show of an answer: the task (with its system prompt), the task's reference (prose for the judge,
    when it has one), the rubric, the model's reasoning when the spec asks for it, and the answer; each already wrapped
    in its tags."""
    reference = None if tv["reference"] is None else json.loads(tv["reference"])
    ref = f"<reference_answer>\n{reference if isinstance(reference, str) else json.dumps(reference)}\n" \
          f"</reference_answer>\n" if reference is not None else ""
    reasoning = f"<model_reasoning>\n{sample['reasoning']}\n</model_reasoning>\n" \
        if gspec.get("show_reasoning") and sample["reasoning"] else ""
    task = (f"[system prompt]\n{tv['system']}\n\n" if tv["system"] else "") + tv["prompt"]
    return {"task": task, "reference": ref, "rubric": gspec.get("rubric", "(no rubric: judge correctness)"),
            "reasoning": reasoning, "answer": sample["content"] or "(empty answer)"}
