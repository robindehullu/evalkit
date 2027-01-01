"""The tokens and times of a harness record, added up over its replies."""


def start() -> dict:
    return {"tokens": 0, "gen_s": 0.0, "prompt_tokens": 0, "prompt_s": 0.0, "stop": ""}


def add(st: dict, reply: dict):
    t = reply.get("timings") or {}
    st["tokens"] += t.get("predicted_n") or 0
    st["gen_s"] += (t.get("predicted_ms") or 0) / 1000
    st["prompt_tokens"] += t.get("prompt_n") or 0
    st["prompt_s"] += (t.get("prompt_ms") or 0) / 1000
    st["max_prompt"] = max(st.get("max_prompt", 0), (reply.get("usage") or {}).get("prompt_tokens") or 0)
