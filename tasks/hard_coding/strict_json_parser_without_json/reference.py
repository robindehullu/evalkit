
_E = {'"':'"',"\\":"\\","/":"/","b":"\b","f":"\f","n":"\n","r":"\r","t":"\t"}
def loads(s):
    i = [0]
    def ws():
        while i[0] < len(s) and s[i[0]] in " \t\r\n": i[0] += 1
    def err(): raise ValueError("bad json at %d" % i[0])
    def val():
        ws()
        if i[0] >= len(s): err()
        c = s[i[0]]
        if c == "{":
            i[0] += 1; o = {}; ws()
            if i[0] < len(s) and s[i[0]] == "}": i[0] += 1; return o
            while True:
                ws()
                if i[0] >= len(s) or s[i[0]] != '"': err()
                k = st(); ws()
                if i[0] >= len(s) or s[i[0]] != ":": err()
                i[0] += 1; o[k] = val(); ws()
                if i[0] >= len(s): err()
                if s[i[0]] == ",": i[0] += 1; continue
                if s[i[0]] == "}": i[0] += 1; return o
                err()
        if c == "[":
            i[0] += 1; a = []; ws()
            if i[0] < len(s) and s[i[0]] == "]": i[0] += 1; return a
            while True:
                a.append(val()); ws()
                if i[0] >= len(s): err()
                if s[i[0]] == ",": i[0] += 1; continue
                if s[i[0]] == "]": i[0] += 1; return a
                err()
        if c == '"': return st()
        for w, v in (("true", True), ("false", False), ("null", None)):
            if s.startswith(w, i[0]): i[0] += len(w); return v
        return num()
    def st():
        i[0] += 1; o = []
        while True:
            if i[0] >= len(s): err()
            c = s[i[0]]
            if c == '"': i[0] += 1; return "".join(o)
            if ord(c) < 0x20: err()
            if c == "\\":
                i[0] += 1
                if i[0] >= len(s): err()
                e = s[i[0]]
                if e == "u":
                    h = s[i[0]+1:i[0]+5]
                    if len(h) != 4 or any(x not in "0123456789abcdefABCDEF" for x in h): err()
                    v = int(h, 16); i[0] += 5
                    if 0xD800 <= v < 0xDC00 and s[i[0]:i[0]+2] == "\\u":
                        l = int(s[i[0]+2:i[0]+6], 16)
                        if 0xDC00 <= l < 0xE000:
                            v = 0x10000 + ((v - 0xD800) << 10) + (l - 0xDC00); i[0] += 6
                    o.append(chr(v)); continue
                if e not in _E: err()
                o.append(_E[e]); i[0] += 1; continue
            o.append(c); i[0] += 1
    def num():
        m = re.compile(r"-?(?:0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?").match(s, i[0])
        if not m: err()
        i[0] = m.end(); t = m.group(0)
        return float(t) if m.group(1) or m.group(2) else int(t)
    v = val(); ws()
    if i[0] != len(s): err()
    return v
import re
