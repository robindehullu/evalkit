"""Save Wikipedia articles as a site of harnesses/web_research: each article's text with its tables, infobox and links, and the
revision it is from. Text of Wikipedia may be shared under CC BY-SA 4.0 with the source named: site.yaml and the end of
every page do that. Run by build.py; it asks one page at a time and waits between them."""
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

API = "https://en.wikipedia.org/w/api.php"
AGENT = "evalkit-snapshot/1.0 (saves a few pages for an offline benchmark)"
WAIT_S = 5.0        # between two pages
BUSY_WAIT_S = 60.0  # when Wikipedia says "too many requests" without saying for how long
TRIES = 4
VOID = {"br", "img", "hr", "input", "link", "meta", "wbr", "source", "col"}
SKIP_TAGS = {"style", "script", "sup", "figure", "audio", "video", "math"}
SKIP_CLASS = re.compile(r"\b(navbox|reflist|references|mw-editsection|hatnote|metadata|ambox|toc|noprint|sistersitebox|reference|"
                        r"navbar|mw-empty-elt|authority-control|portal-bar|mw-references-wrap|refbegin)\b")
END_AT = {"References", "External links", "Notes", "Further reading", "Bibliography", "Citations", "Sources", "Footnotes"}


class Text(HTMLParser):
    """An article's HTML as markdown text: headings, paragraphs, lists, tables and links to other articles."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip, self.stack, self.rows, self.links = [], 0, [], [], []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in VOID:
            if tag == "br" and not self.skip:
                self._add(" " if self.rows else "\n")
            return
        skipped = tag in SKIP_TAGS or bool(SKIP_CLASS.search(a.get("class") or "")) or "display:none" in (a.get("style") or "").replace(" ", "")
        self.stack.append((tag, skipped))
        self.skip += skipped
        if self.skip:
            return
        if tag in ("h2", "h3", "h4"):
            self._add("\n\n" + "#" * int(tag[1]) + " ")
        elif tag == "p" and not self.rows:
            self._add("\n\n")
        elif tag == "li":
            self._add(" ; " if self.rows else "\n- ")
        elif tag == "table":
            self.rows.append([])
        elif tag == "tr" and self.rows:
            self.rows[-1].append([])
        elif tag in ("td", "th") and self.rows and self.rows[-1]:
            self.rows[-1][-1].append("")
        elif tag == "a":
            href = a.get("href") or ""
            ok = href.startswith("/wiki/") and ":" not in href
            self.links.append("https://en.wikipedia.org" + href.split("#")[0] if ok and not self.rows else None)
            if self.links[-1]:
                self._add("[")

    def handle_endtag(self, tag):
        if tag in VOID or not self.stack:
            return
        while self.stack:
            open_tag, skipped = self.stack.pop()
            quiet = self.skip
            self.skip -= skipped
            if not quiet:
                self._close(open_tag)
            if open_tag == tag:
                return

    def _close(self, tag):
        if tag == "a" and self.links:
            url = self.links.pop()
            if url:
                self._add(f"]({url})")
        elif tag == "table" and self.rows:
            rows = [[" ".join(c.split()) for c in row] for row in self.rows.pop()]
            self._add("\n\n" + "\n".join("| " + " | ".join(r) + " |" for r in rows if any(r)) + "\n\n" if not self.rows
                      else " ; ".join(" ".join(r) for r in rows))
        elif tag in ("h2", "h3", "h4"):
            self._add("\n")

    def handle_data(self, data):
        if not self.skip:
            self._add(data)

    def _add(self, text):
        if self.rows:
            if self.rows[-1] and self.rows[-1][-1]:
                self.rows[-1][-1][-1] += text
        else:
            self.out.append(text)


def markdown(html: str) -> str:
    t = Text()
    t.feed(html)
    text = "".join(t.out).replace("\u200b", "").replace("\ufeff", "")
    parts = re.split(r"(?m)^(?=## )", text)
    parts = [p for p in parts if not (p.startswith("## ") and p[3:].split("\n", 1)[0].strip() in END_AT)]
    text = re.sub(r"[ \t\u00a0]+", " ", "".join(parts))
    return re.sub(r"\n{3,}", "\n\n", re.sub(r" *\n *", "\n", text)).strip()


def _get(url: str) -> dict:
    """The JSON at a URL. When the server asks for fewer requests, wait as long as it says."""
    for n in range(TRIES):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": AGENT}), timeout=60) as f:
                return json.load(f)
        except urllib.error.HTTPError as e:
            if e.code != 429 or n == TRIES - 1:
                raise
            after = e.headers.get("Retry-After") or ""
            time.sleep(max(WAIT_S, float(after)) if after.isdigit() else BUSY_WAIT_S)


def article(title: str) -> dict:
    """{url, title, text, revision} of an article, as it is now."""
    query = urllib.parse.urlencode({"action": "parse", "page": title, "prop": "text|revid", "redirects": 1, "format": "json",
                                    "formatversion": 2, "disableeditsection": 1})
    got = _get(f"{API}?{query}")
    if "error" in got:
        raise LookupError(f"{title}: {got['error'].get('info')}")
    page = got["parse"]
    url = "https://en.wikipedia.org/wiki/" + page["title"].replace(" ", "_")
    text = markdown(page["text"]) + (f"\n\nFrom the Wikipedia article \"{page['title']}\", revision {page['revid']}, by its authors"
                                     f" ({url}?action=history), CC BY-SA 4.0.")
    return {"url": url, "title": f"{page['title']} - Wikipedia", "text": text, "revision": page["revid"]}


def articles(titles: list[str], log=print) -> list[dict]:
    out = []
    for n, title in enumerate(titles):
        if n:
            time.sleep(WAIT_S)
        out.append(article(title))
        log(f"{n + 1}/{len(titles)} {out[-1]['title']}: {len(out[-1]['text'])} characters", flush=True)
    return list({p["url"]: p for p in out}.values())
