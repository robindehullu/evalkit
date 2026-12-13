def eval_expr(s):
    s=s.replace(" ","");i=[0]
    def peek(): return s[i[0]] if i[0]<len(s) else ""
    def expr():
        v=term()
        while peek() in("+","-") and peek():
            o=peek();i[0]+=1;r=term();v=v+r if o=="+" else v-r
        return v
    def term():
        v=un()
        while peek() in("*","/") and peek():
            o=peek();i[0]+=1;r=un()
            if o=="*": v*=r
            else:
                q=abs(v)//abs(r);v=q if (v<0)==(r<0) else -q
        return v
    def un():
        if peek()=="-": i[0]+=1;return -un()
        if peek()=="(":
            i[0]+=1;v=expr();i[0]+=1;return v
        j=i[0]
        while peek().isdigit() and peek(): i[0]+=1
        return int(s[j:i[0]])
    return expr()
