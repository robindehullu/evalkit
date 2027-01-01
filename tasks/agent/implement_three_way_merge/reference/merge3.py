import difflib
def _map(base, other):
    return [m for m in difflib.SequenceMatcher(None, base, other, autojunk=False).get_matching_blocks() if m.size]
def merge3(base, ours, theirs):
    def match(o):
        r = {}
        for m in _map(base, o):
            for k in range(m.size): r[m.a + k] = m.b + k
        return r
    ma, mb = match(ours), match(theirs)
    stable = [i for i in range(len(base)) if i in ma and i in mb]
    out = []; conflict = False; pa = pb = pi = 0
    for i in stable + [None]:
        ea = ma[i] if i is not None else len(ours)
        eb = mb[i] if i is not None else len(theirs)
        ei = i if i is not None else len(base)
        a, b, c = ours[pa:ea], theirs[pb:eb], base[pi:ei]
        if a == b: out += a
        elif a == c: out += b
        elif b == c: out += a
        else:
            conflict = True
            out += ["<<<<<<< ours"] + a + ["======="] + b + [">>>>>>> theirs"]
        if i is not None:
            out.append(base[i]); pa, pb, pi = ea + 1, eb + 1, ei + 1
    return out, conflict
