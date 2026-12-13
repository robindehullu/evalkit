def wrap(text,width):
    o=[];cur=""
    for w in text.split():
        if len(w)>width:
            if cur: o.append(cur);cur=""
            while len(w)>width: o.append(w[:width]);w=w[width:]
            cur=w
        elif not cur: cur=w
        elif len(cur)+1+len(w)<=width: cur+=" "+w
        else: o.append(cur);cur=w
    if cur: o.append(cur)
    return o
