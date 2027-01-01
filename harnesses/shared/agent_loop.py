"""The loop of every harness with tools: ask, run the tools the model calls, and ask again, until it calls finish, stops
by itself or reaches a limit."""
import json
import urllib.error

from . import counts

SAFETY = 768         # tokens kept free below the context (the tool schemas are counted separately)
TOOL_TOKENS = 1200   # rough size of the tool schemas, which the token count does not include
MIN_ROOM = 16000     # shorten the history when less than this is left for a reply
LAST_ROOM = 4000     # and end the task when shortening it left less than this
# What an agent with a shortened history is told, at the end of the system prompt
COMPACT_NOTE = ("Your context window is limited: older tool output may be removed from the conversation during long"
                " sessions, so ")
FINISH = "finish"    # the tool that ends the task


def tool(name: str, description: str, required=(), **properties) -> dict:
    """A tool definition; properties: {argument: its type, or its JSON schema}."""
    props = {k: {"type": v} if isinstance(v, str) else v for k, v in properties.items()}
    parameters = {"type": "object", "properties": props, **({"required": list(required)} if required else {})}
    return {"type": "function", "function": {"name": name, "description": description, "parameters": parameters}}


def compact(messages: list, keep=6) -> int:
    """Remove the long parts of all but the newest messages; returns how many."""
    n = 0
    for m in messages[2:-keep]:
        if m["role"] == "tool" and len(m["content"]) > 200:
            m["content"] = "[older tool output removed to save context]"
            n += 1
        elif m["role"] == "assistant":
            for c in m.get("tool_calls") or []:
                text = c["function"].get("arguments") or ""
                if len(text) > 400:
                    args = _arguments(text)
                    if args is not None and "content" in args:
                        args["content"] = "[file content removed to save context]"
                        c["function"]["arguments"] = json.dumps(args)
                        n += 1
            if len(m.get("content") or "") > 2000:
                m["content"] = m["content"][:1000] + " [...]"
                n += 1
    return n


def _arguments(text) -> dict | None:
    """A tool call's arguments; None when they are not a JSON object."""
    try:
        args = json.loads(text or "{}")
    except ValueError:
        return None
    return args if isinstance(args, dict) else None


def start() -> dict:
    return {**counts.start(), "turns": 0, "tool_errors": 0, "compactions": 0, "max_reply": 0}


def run(chat, messages: list, tools: list, call, settings: dict, st: dict) -> dict | None:
    """Work on `messages` until the task ends; st["stop"] says how. call(name, args) runs a tool and returns its text.
    Returns the arguments of the model's finish call, None when it made none. settings: max_turns, max_tokens (generated,
    over all replies), compact (shorten the history when the context fills up), reply_tokens (a cap; null: the context)."""
    cap = settings["reply_tokens"] or chat.context
    while True:
        if st["turns"] >= settings["max_turns"]:
            st["stop"] = "turn limit"
            return None
        if st["tokens"] >= settings["max_tokens"]:
            st["stop"] = "token limit"
            return None
        if chat.expired():
            st["stop"] = "time limit"
            return None
        room = cap
        if settings["compact"]:
            left = chat.context - chat.count_tokens(messages) - TOOL_TOKENS - SAFETY
            if left < MIN_ROOM:
                st["compactions"] += 1
                compact(messages)
                left = chat.context - chat.count_tokens(messages) - TOOL_TOKENS - SAFETY
                if left < LAST_ROOM:
                    st["stop"] = "context full"
                    return None
            room = min(cap, left, settings["max_tokens"] - st["tokens"])
        st["max_reply"] = max(st["max_reply"], room)
        try:
            reply = chat.ask(messages, room, seed_step=st["turns"], tools=tools)
        except urllib.error.HTTPError as e:
            st["stop"] = f"http {e.code}: {e.read()[:200].decode('utf8', 'replace')}"
            return None
        except Exception as e:   # the work so far is still graded; the runner learns what failed from chat.failure
            st["stop"] = f"error: {e}"
            return None
        counts.add(st, reply)
        st["turns"] += 1
        choice = reply["choices"][0]
        message = choice["message"]
        calls = message.get("tool_calls") or []
        if choice.get("finish_reason") == "length":
            st["stop"] = "reply hit token limit"
            return None
        if not calls:
            st["stop"] = "stopped without finish"
            return None
        messages.append({"role": "assistant", "content": message.get("content") or "", "tool_calls": calls})
        finished = None
        for c in calls:
            args = _arguments(c["function"].get("arguments"))
            if args is None:
                st["tool_errors"] += 1
                said = "error: arguments were not valid JSON"
            elif c["function"]["name"] == FINISH:
                finished, said = args, "ok"
            else:
                said = call(c["function"]["name"], args)
            messages.append({"role": "tool", "tool_call_id": c.get("id", ""), "content": said})
        if finished is not None:
            st["stop"] = "finish"
            return finished
