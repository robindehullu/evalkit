import re
TOKEN = re.compile(r"(\{\{.*?\}\}|\{%.*?%\})")

def render(tpl, ctx):
    """Render a template. Supports {{ var }}, {% if x %}...{% endif %} and {% for x in items %}...{% endfor %}."""
    parts = TOKEN.split(tpl)
    out, _ = _block(parts, 0, ctx, None)
    return "".join(out)

def _block(parts, i, ctx, stop):
    out = []
    while i < len(parts):
        p = parts[i]
        if p.startswith("{{"):
            out.append(str(ctx.get(p[2:-2].strip(), "")))
            i += 1
        elif p.startswith("{%"):
            words = p[2:-2].split()
            if words[0] == stop:
                return out, i + 1
            if words[0] == "if":
                body, i = _block(parts, i + 1, ctx, "endif")
                if ctx.get(words[1]):
                    out += body
            elif words[0] == "for":
                start = i + 1
                _, i = _block(parts, start, ctx, "endfor")
                for item in ctx.get(words[3], []):
                    ctx[words[1]] = item
                    body, _ = _block(parts, start, ctx, "endfor")
                    out += body
            else:
                raise SyntaxError(p)
        else:
            out.append(p)
            i += 1
    return out, i
