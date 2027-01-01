
def match(p, s):
    i = [0]
    n = [[]]
    eps = [[]]
    def new():
        n.append([]); eps.append([]); return len(n) - 1
    def peek(): return p[i[0]] if i[0] < len(p) else None
    def alt():
        a, b = seq()
        while peek() == "|":
            i[0] += 1
            c, d = seq(); x = new(); y = new()
            eps[x] += [a, c]; eps[b].append(y); eps[d].append(y); a, b = x, y
        return a, b
    def seq():
        a = b = new()
        while peek() not in (None, "|", ")"):
            c, d = rep(); eps[b].append(c); b = d
        return a, b
    def rep():
        a, b = atom()
        while peek() in ("*", "+", "?"):
            o = peek(); i[0] += 1; x = new(); y = new()
            eps[x].append(a); eps[b].append(y)
            if o in "*?": eps[x].append(y)
            if o in "*+": eps[b].append(a)
            a, b = x, y
        return a, b
    def atom():
        c = peek(); i[0] += 1
        if c == "(":
            r = alt(); i[0] += 1; return r
        if c == "[":
            neg = peek() == "^"
            if neg: i[0] += 1
            items = []
            while peek() != "]":
                x = peek(); i[0] += 1
                if x == "\\": x = peek(); i[0] += 1
                if peek() == "-" and i[0] + 1 < len(p) and p[i[0] + 1] != "]":
                    y = p[i[0] + 1]; i[0] += 2; items.append((x, y))
                else: items.append((x, x))
            i[0] += 1
            f = (lambda ch, it=items, ng=neg: any(a <= ch <= b for a, b in it) != ng)
        elif c == ".": f = lambda ch: ch != "\n"
        elif c == "\\":
            e = peek(); i[0] += 1; f = (lambda ch, e=e: ch == e)
        else: f = (lambda ch, c=c: ch == c)
        x = new(); y = new(); n[x].append((f, y)); return x, y
    start, end = alt()
    def close(st):
        st = set(st); w = list(st)
        while w:
            for t in eps[w.pop()]:
                if t not in st: st.add(t); w.append(t)
        return st
    cur = close([start])
    for ch in s:
        cur = close([t for q in cur for f, t in n[q] if f(ch)])
    return end in cur
