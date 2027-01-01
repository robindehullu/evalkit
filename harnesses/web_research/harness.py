"""An agent looks a fact up on saved websites with a search engine and a page reader, and gives the answer.

Task folder: task.yaml and its prompt, no more. The setting `sites` says which saved websites (web.py) the model can
search. The record's `content` is the answer the model gave to finish, which a grader of evalkit compares with the
task's `expected`; a model that stops without calling finish has its last message read instead. `searches` and `opened`
say what it looked for and read: they are not graded."""
import time
from pathlib import Path

from ..shared import agent_loop
from ..shared.agent_loop import tool
from . import web

SITES = Path(__file__).parent / "sites"
SYSTEM = (
    "You answer a question by looking it up on the web. search finds pages and open_page shows one; a long page comes in"
    " parts. Today is {date}. Answer from what the pages say, not from memory: what you remember may be out of date. Some"
    " links lead to pages that are not available. When you have the answer, call finish with the answer alone, in the form"
    " the question asks for. " + agent_loop.COMPACT_NOTE + "note what you need from a page before you go on.")
TOOLS = [
    tool("search", "Search the web. Returns the title, URL and a piece of the text of the best matching pages.", ["query"],
         query="string", page={"type": "integer", "description": "Which page of results, from 1."}),
    tool("open_page", "Show the text of a web page.", ["url"],
         url="string", part={"type": "integer", "description": "Which part of a long page, from 1."}),
    tool("finish", "Give the answer and end the task.", ["answer"], answer="string"),
]


def _count(value) -> int | None:
    """A page or part number a model gave: 2, 2.0 and "2" are 2, nothing is 1, the rest None."""
    if value is None:
        return 1
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if n >= 1 else None


class Browser:
    """The tools; st counts what they did."""

    def __init__(self, found: web.Web, st: dict):
        self.web, self.st = found, st

    def call(self, name: str, args: dict) -> str:
        if name == "search":
            return self._search(args.get("query"), _count(args.get("page")))
        if name == "open_page":
            return self._open(args.get("url"), _count(args.get("part")))
        return self._error(f"unknown tool {name}")

    def _error(self, text: str) -> str:
        self.st["tool_errors"] += 1
        return f"error: {text}"

    def _search(self, query, page) -> str:
        if not isinstance(query, str) or not query.strip():
            return self._error("query is required")
        if page is None:
            return self._error("page must be a whole number from 1")
        self.st["searches"].append(query)
        rows, n = self.web.search(query, page)
        if not rows:
            return "No more results." if n else "No results."
        first = (page - 1) * web.RESULTS + 1
        listed = [f"{i}. {title}\n   {url}\n   {text}" for i, (title, url, text) in enumerate(rows, first)]
        return f"Results {first}-{first + len(rows) - 1} of {n}:\n\n" + "\n\n".join(listed)

    def _open(self, url, part) -> str:
        if not isinstance(url, str) or not url.strip():
            return self._error("url is required")
        if part is None:
            return self._error("part must be a whole number from 1")
        page = self.web.page(url)
        if page is None:
            return self._error("this page is not available")
        parts = split(page["text"])
        if part > len(parts):
            return self._error(f"this page has {len(parts)} part{'s' if len(parts) > 1 else ''}")
        self.st["opened"].append(page["url"])
        where = f"\n(part {part} of {len(parts)})" if len(parts) > 1 else ""
        return f"{page['title']}\n{page['url']}{where}\n\n{parts[part - 1]}"


def split(text: str) -> list[str]:
    """The parts of a page: up to web.PART characters each, cut at the end of a line where there is one."""
    parts = []
    while len(text) > web.PART:
        cut = text.rfind("\n", web.PART // 2, web.PART) + 1 or web.PART
        parts.append(text[:cut])
        text = text[cut:]
    return [*parts, text]


def run(chat, folder: Path, prompt: str, settings: dict) -> dict:
    found = web.load(tuple(SITES / name for name in settings["sites"]))
    st = {**agent_loop.start(), "searches": [], "opened": []}
    t0 = time.time()
    date = max(s["date"] for s in found.sites)
    messages = [{"role": "system", "content": SYSTEM.format(date=f"{date.day} {date:%B %Y}")},
                {"role": "user", "content": prompt}]
    finished = agent_loop.run(chat, messages, TOOLS, Browser(found, st).call, settings, st)
    return {"content": answer(finished, chat.last_text()), "wall": round(time.time() - t0, 1), **st}


def answer(finished: dict | None, last_text: str) -> str:
    """What the model gave to finish; else its last message, when it answered there instead."""
    given = (finished or {}).get("answer")
    return last_text if given is None else given if isinstance(given, str) else str(given)
