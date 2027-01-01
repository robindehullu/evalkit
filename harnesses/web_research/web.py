"""The saved web: the pages of one or more sites, a search engine over them and a reader. Nothing here opens a
connection, so every model finds the same pages, today and in a year.

A site is a folder sites/<name>/ with site.yaml (title, url, date: the day the pages are from, license, about) and
pages.jsonl (one page per line: url, title, text; text is markdown, links included)."""
import json
import re
import sqlite3
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

import yaml

RESULTS = 8          # per page of search results
PART = 8000          # characters of a page the reader gives at once
TITLE_WEIGHT = 4.0   # a word in the title counts as much as this many in the text


def address(url: str) -> str:
    """A URL as the pages are looked up by: no scheme, www., query, fragment or slash at the end."""
    at = urlsplit(url.strip() if "//" in url else "//" + url.strip())
    return (at.netloc.lower().removeprefix("www.") + unquote(at.path).replace(" ", "_")).rstrip("/")


class Web:
    def __init__(self, folders: tuple[Path, ...]):
        self.sites = [yaml.safe_load((f / "site.yaml").read_text()) for f in folders]
        self.pages = {}
        for f in folders:
            for line in (f / "pages.jsonl").read_text().splitlines():
                page = json.loads(line)
                self.pages[address(page["url"])] = page
        self.index = sqlite3.connect(":memory:")
        self.index.execute("CREATE VIRTUAL TABLE page USING fts5(title, text, url UNINDEXED, tokenize='porter unicode61"
                           " remove_diacritics 2')")
        self.index.executemany("INSERT INTO page VALUES (?,?,?)", [
            (p["title"], re.sub(r"\]\([^)]*\)", "]", p["text"]), p["url"]) for _, p in sorted(self.pages.items())])

    def search(self, query: str, page: int = 1) -> tuple[list[tuple[str, str, str]], int]:
        """([(title, url, snippet)] of one page of results, how many pages were found). Pages with more of the words,
        and with the rarer ones, come first."""
        words = list(dict.fromkeys(re.findall(r"\w+", query.lower())))
        if not words:
            return [], 0
        match = " OR ".join(f'"{w}"' for w in words)
        (n,) = self.index.execute("SELECT COUNT(*) FROM page WHERE page MATCH ?", (match,)).fetchone()
        rows = self.index.execute(
            "SELECT title, url, snippet(page, 1, '', '', ' ... ', 30) FROM page WHERE page MATCH ?"
            f" ORDER BY bm25(page, {TITLE_WEIGHT}, 1.0), url LIMIT ? OFFSET ?", (match, RESULTS, (page - 1) * RESULTS))
        return [(title, url, " ".join(text.split())) for title, url, text in rows], n

    def page(self, url: str) -> dict | None:
        """The page at a URL; one without a host is looked for on every site."""
        try:
            tried = [address(urljoin(base, url)) for base in ("", *(s["url"] for s in self.sites))]
        except ValueError:   # no URL at all
            return None
        return next((self.pages[a] for a in tried if a in self.pages), None)


@lru_cache(maxsize=4)
def load(folders: tuple[Path, ...]) -> Web:
    return Web(folders)
