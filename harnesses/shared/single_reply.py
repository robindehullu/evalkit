"""One request, one reply: what the harnesses without tools share."""
import time

from . import counts

SAFETY = 768   # tokens kept free below the context when the reply is fitted to it


def ask(chat, prompt: str, settings: dict) -> tuple[str, dict]:
    """(the reply's text, the record so far). settings: reply_tokens (a cap; null: the context), fit_reply (count the
    prompt and ask for what the context has left), cache_prompt."""
    st = {**counts.start(), "turns": 1, "refused": ""}
    t0 = time.time()
    messages = [{"role": "user", "content": prompt}]
    room = settings["reply_tokens"] or chat.context
    if settings["fit_reply"]:
        room = min(room, chat.context - chat.count_tokens(messages) - SAFETY)
        st["max_reply"] = room
    reply = chat.ask(messages, room, cache_prompt=settings["cache_prompt"])
    counts.add(st, reply)
    st["stop"] = reply["choices"][0].get("finish_reason")
    return reply["choices"][0]["message"].get("content") or "", {**st, "started": t0}


def record(st: dict, results: list, content: str) -> dict:
    """The harness record of a graded reply."""
    started = st.pop("started")
    return {"results": results, "content": content, "wall": round(time.time() - started, 1), **st}
