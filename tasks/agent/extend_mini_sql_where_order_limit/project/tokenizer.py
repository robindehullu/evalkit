import re
TOKEN = re.compile(r"\s*(?:(\d+)|'([^']*)'|([A-Za-z_][A-Za-z_0-9]*)|(>=|<=|!=|=|>|<|,|\(|\)|\*))")
KEYWORDS = {"SELECT","FROM","WHERE","AND","OR","ORDER","BY","ASC","DESC","LIMIT","NOT"}

def tokenize(s):
    pos, out = 0, []
    s = s.rstrip()
    while pos < len(s):
        m = TOKEN.match(s, pos)
        if not m:
            raise SyntaxError(f"bad input at {pos}")
        pos = m.end()
        num, text, word, op = m.groups()
        if num is not None: out.append(("NUM", int(num)))
        elif text is not None: out.append(("STR", text))
        elif word is not None:
            if word.upper() in KEYWORDS: out.append(("KW", word.upper()))
            else: out.append(("ID", word))
        else: out.append(("OP", op))
    return out
