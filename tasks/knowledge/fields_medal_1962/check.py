import re
import unicodedata

WINNERS = {"hormander", "milnor"}


def check(text):
    """Surnames, without accents; `Hoermander` is the same name."""
    text = re.sub(r"\(.*?\)", "", text)   # a country or a field after the name
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower().replace("hoermander", "hormander")
    names = [re.findall(r"[a-z]+", x) for x in re.split(r",|;|&|\band\b", plain)]
    got = {n[-1] for n in names if n}
    return len(got) / len(WINNERS) if got <= WINNERS else 0.0
