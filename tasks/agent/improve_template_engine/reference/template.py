import re, html
TOKEN = re.compile(r"(\{\{.*?\}\}|\{%.*?%\})")
def _look(path, ctx):
    cur = ctx
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur: cur = cur[part]
        else: return None
    return cur
def _expr(e, ctx):
    bits = re.findall(r'(?:[^|"]|"[^"]*")+', e)
    v = _look(bits[0].strip(), ctx); safe = False
    for f in bits[1:]:
        f = f.strip()
        if f == "upper": v = "" if v is None else str(v).upper()
        elif f == "lower": v = "" if v is None else str(v).lower()
        elif f == "safe": safe = True
        elif f.startswith("default:"):
            if v is None or v == "": v = f[8:].strip().strip('"')
        elif f == "length": v = 0 if v is None else len(v)
        else: raise SyntaxError("unknown filter " + f)
    v = "" if v is None else str(v)
    return v if safe else html.escape(v)
def _parse(parts, i, stops):
    nodes = []
    while i < len(parts):
        p = parts[i]
        if p.startswith("{{"): nodes.append(("v", p[2:-2].strip())); i += 1
        elif p.startswith("{%"):
            w = p[2:-2].split()
            if w[0] in stops: return nodes, i, w[0]
            if w[0] == "if":
                a, i, s = _parse(parts, i + 1, ("else", "endif")); b = []
                if s == "else": b, i, s = _parse(parts, i + 1, ("endif",))
                nodes.append(("if", w[1], a, b)); i += 1
            elif w[0] == "for":
                a, i, s = _parse(parts, i + 1, ("endfor",))
                nodes.append(("for", w[1], w[3], a)); i += 1
            else: raise SyntaxError(p)
        else: nodes.append(("t", p)); i += 1
    if stops: raise SyntaxError("unclosed block")
    return nodes, i, None
def _run(nodes, ctx, out):
    for n in nodes:
        if n[0] == "t": out.append(n[1])
        elif n[0] == "v": out.append(_expr(n[1], ctx))
        elif n[0] == "if": _run(n[2] if _look(n[1], ctx) else n[3], ctx, out)
        else:
            items = _look(n[2], ctx) or []
            for idx, item in enumerate(items):
                c = dict(ctx); c[n[1]] = item
                c["loop"] = {"index": idx, "first": idx == 0, "last": idx == len(items) - 1}
                _run(n[3], c, out)
def render(tpl, ctx):
    nodes, _, _ = _parse(TOKEN.split(tpl), 0, ())
    out = []; _run(nodes, ctx, out); return "".join(out)
