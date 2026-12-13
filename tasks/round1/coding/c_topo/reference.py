import heapq
def topo_lex(n,edges):
    g=[[] for _ in range(n)];d=[0]*n
    for u,v in edges: g[u].append(v);d[v]+=1
    h=[i for i in range(n) if d[i]==0];heapq.heapify(h);o=[]
    while h:
        u=heapq.heappop(h);o.append(u)
        for v in g[u]:
            d[v]-=1
            if d[v]==0: heapq.heappush(h,v)
    return o if len(o)==n else None
