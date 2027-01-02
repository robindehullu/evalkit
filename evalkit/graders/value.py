"""value grader: one short fact the model was asked to find, compared by what it says and not by how it is written.

  grader: {type: value, kind: number}            expected: 1299 (or a list of accepted values)
  grader: {type: value, kind: date}              expected: 2026-11-04
  grader: {type: value, kind: text, not: [Aldra 2]}   expected: [Aldra 3]

number: units, currencies, thousands separators and a sentence around it do not matter; two different numbers are no answer.
date: in numbers (2026-11-04, 04/11/2026) or with the month in words, English or Dutch.
text: an accepted value must stand in the answer as whole words, in an answer of at most MAX_WORDS words more. Capitals,
accents and punctuation do not matter. `not` lists the wrong values an answer may not name beside it.

A model that writes its answer in a message, and not in the harness's finish, explains it there too. When such a message is
not right as a whole, its closing line is the answer, if the model ended the message itself."""
import json
import re
import unicodedata

NUMBER = re.compile(r"(?<![\w.,])[-−]?\d+(?:[.,'’\u00a0\u202f ]\d{3})*(?:[.,]\d+)?(?![\w]*\d)")
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
MONTHS_AS = {"maa": "mar", "mrt": "mar", "mei": "may", "okt": "oct"}   # Dutch
MAX_WORDS = 12


def plain(text) -> str:
    """Lowercase words with one space between them: no accents, punctuation or markdown."""
    s = unicodedata.normalize("NFKD", str(text).replace("ß", "ss").replace("ø", "o").replace("Ø", "O"))
    s = "".join(c for c in s if not unicodedata.combining(c)).casefold()
    return " ".join(re.findall(r"[a-z0-9]+(?:\.\d+)*", s))   # 5.8.7 is one word


def readings(number: str) -> set[float]:
    """What a written number can mean: 1.299 is 1299 or 1.299."""
    s = re.sub(r"[\s'’\u00a0\u202f]", "", number).replace("−", "-")
    out = set()
    for thousands, point in ((",", "."), (".", ",")):
        whole, _, rest = s.partition(point)
        if re.fullmatch(rf"-?\d{{1,3}}(?:{re.escape(thousands)}\d{{3}})+|-?\d+", whole) and re.fullmatch(r"\d*", rest):
            out.add(float(whole.replace(thousands, "") + "." + (rest or "0")))
    return out


def numbers(text: str) -> list[set[float]]:
    return [r for r in map(readings, NUMBER.findall(re.sub(r"[*`_$€£]|\b(?:EUR|USD|GBP)\b", " ", text))) if r]


def dates(text: str) -> set[tuple[int, int, int]]:
    """Every date in a text, as (year, month, day)."""
    out = {(int(y), int(m), int(d)) for y, m, d in re.findall(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", text)}
    out |= {(int(y), int(m), int(d)) for d, m, y in re.findall(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\b", text)}
    words = plain(text)
    found = re.findall(r"\b(\d{1,2})(?:st|nd|rd|th|e)? (?:of )?([a-z]{3,}) (\d{4})\b", words)
    found += [(d, m, y) for m, d, y in re.findall(r"\b([a-z]{3,}) (\d{1,2})(?:st|nd|rd|th)? (\d{4})\b", words)]
    for d, m, y in found:
        name = MONTHS_AS.get(m[:3], m[:3])
        if name in MONTHS:
            out.add((int(y), MONTHS.index(name) + 1, int(d)))
    return out


def _number(text, accepted, wrong):
    found = numbers(text)
    return bool(found) and any(all(float(a) in r for r in found) for a in accepted)


def _date(text, accepted, wrong):
    found = dates(text)
    return len(found) == 1 and found <= set().union(*(dates(str(a)) for a in accepted))


def _text(text, accepted, wrong):
    said = f" {plain(text)} "
    for a in map(plain, accepted):
        if f" {a} " in said and len(said.split()) <= len(a.split()) + MAX_WORDS:
            rest = said.replace(f" {a} ", "  ")
            return not any(f" {plain(w)} " in rest for w in wrong)
    return False


def closing_line(text: str) -> str:
    """The last line that says something, without tags: of a tool call written as text, its answer."""
    lines = [re.sub(r"<[^>]*>", " ", line).strip() for line in text.splitlines()]
    return next((line for line in reversed(lines) if plain(line)), "")


def value(sample, tv, gspec, expected):
    """expected: the accepted value, or a list of them."""
    text = (sample["content"] or "").strip()
    accepted = expected if isinstance(expected, list) else [expected]
    right = {"number": _number, "date": _date, "text": _text}[gspec["kind"]]
    wrong = gspec.get("not", [])
    ok = right(text, accepted, wrong)
    stop = (json.loads(sample["extra"] or "{}").get("harness_record") or {}).get("stop")
    if not ok and sample["ended_by"] == "model" and stop not in (None, "finish"):
        text = closing_line(text)
        ok = right(text, accepted, wrong)
    return float(ok), ok, {"answer": text[:300], "expected": expected}
