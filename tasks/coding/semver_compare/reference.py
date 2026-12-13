def semver_cmp(a,b):
    def p(v):
        v=v.split("+")[0];m,_,r=v.partition("-")
        return [int(x) for x in m.split(".")],(r.split(".") if r else None)
    (ma,ra),(mb,rb)=p(a),p(b)
    if ma!=mb: return -1 if ma<mb else 1
    if ra is None and rb is None: return 0
    if ra is None: return 1
    if rb is None: return -1
    for x,y in zip(ra,rb):
        if x==y: continue
        dx,dy=x.isdigit(),y.isdigit()
        if dx and dy:
            if int(x)==int(y): continue
            return -1 if int(x)<int(y) else 1
        if dx: return -1
        if dy: return 1
        return -1 if x<y else 1
    return (len(ra)>len(rb))-(len(ra)<len(rb))
