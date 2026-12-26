"""Five different European capitals, one per line, in alphabetical order. Countries that lie partly in Europe, or are
counted as European by the Council of Europe or the EU, count; accents and capitals do not matter."""
import unicodedata

CAPITALS = {
    "amsterdam", "andorra la vella", "ankara", "astana", "athens", "baku", "belgrade", "berlin", "bern", "berne",
    "bratislava", "brussels", "bucharest", "budapest", "chisinau", "copenhagen", "dublin", "helsinki", "kiev", "kyiv",
    "lisbon", "ljubljana", "london", "luxembourg", "luxembourg city", "madrid", "minsk", "monaco", "moscow", "nicosia",
    "nur-sultan", "oslo", "paris", "podgorica", "prague", "pristina", "prishtina", "prishtine", "reykjavik", "riga", "rome", "san marino",
    "sarajevo", "skopje", "sofia", "stockholm", "tallinn", "tbilisi", "tirana", "vaduz", "valletta", "vatican city",
    "vienna", "vilnius", "warsaw", "yerevan", "zagreb"}


def plain(x):
    return "".join(c for c in unicodedata.normalize("NFKD", x.strip().lower()) if not unicodedata.combining(c))


def check(t):
    names = [plain(x) for x in t.splitlines() if x.strip()]
    return len(names) == 5 and len(set(names)) == 5 and names == sorted(names) and set(names) <= CAPITALS
