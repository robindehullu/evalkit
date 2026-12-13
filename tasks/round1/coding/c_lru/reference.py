class TTLLRU:
    def __init__(self,capacity): self.c=capacity;self.d={}
    def put(self,key,value,now,ttl):
        if key in self.d: del self.d[key]
        elif len(self.d)>=self.c:
            for k in [k for k,v in self.d.items() if now>=v[1]]: del self.d[k]
            if len(self.d)>=self.c: del self.d[next(iter(self.d))]
        self.d[key]=(value,now+ttl)
    def get(self,key,now):
        v=self.d.get(key)
        if v is None or now>=v[1]: return None
        del self.d[key];self.d[key]=v;return v[0]
