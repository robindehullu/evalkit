from collections import OrderedDict
class _Sentinel: pass
_M = _Sentinel()
class BaseCache:
    def __init__(self, capacity):
        if capacity <= 0: raise ValueError("capacity must be positive")
        self.capacity = capacity; self.hits = 0; self.misses = 0; self.evictions = 0
    def stats(self):
        return {"hits": self.hits, "misses": self.misses, "evictions": self.evictions, "size": len(self)}
class LRUCache(BaseCache):
    def __init__(self, capacity):
        super().__init__(capacity); self.data = OrderedDict()
    def get(self, key, default=None):
        if key in self.data:
            self.data.move_to_end(key); self.hits += 1; return self.data[key]
        self.misses += 1; return default
    def put(self, key, value):
        if key in self.data: self.data.move_to_end(key)
        elif len(self.data) >= self.capacity:
            self.data.popitem(last=False); self.evictions += 1
        self.data[key] = value
    def __len__(self): return len(self.data)
class LFUCache(BaseCache):
    def __init__(self, capacity):
        super().__init__(capacity); self.data = OrderedDict(); self.f = {}
    def get(self, key, default=None):
        if key in self.data:
            self.f[key] += 1; self.data.move_to_end(key); self.hits += 1; return self.data[key]
        self.misses += 1; return default
    def put(self, key, value):
        if key in self.data:
            self.f[key] += 1; self.data.move_to_end(key)
        else:
            if len(self.data) >= self.capacity:
                k = min(self.data, key=lambda x: self.f[x])
                del self.data[k]; del self.f[k]; self.evictions += 1
            self.f[key] = 1
        self.data[key] = value
    def __len__(self): return len(self.data)
class TTLCache(LRUCache):
    def __init__(self, capacity, ttl, clock):
        super().__init__(capacity); self.ttl = ttl; self.clock = clock
    def _purge(self):
        now = self.clock()
        for k in [k for k, (v, e) in self.data.items() if now >= e]: del self.data[k]
    def get(self, key, default=None):
        self._purge()
        r = super().get(key, _M)
        return default if r is _M else r[0]
    def put(self, key, value):
        self._purge(); super().put(key, (value, self.clock() + self.ttl))
    def __len__(self):
        self._purge(); return len(self.data)
def memoize(cache):
    def deco(fn):
        def w(*a, **k):
            key = (a, tuple(sorted(k.items())))
            r = cache.get(key, _M)
            if r is _M:
                r = fn(*a, **k); cache.put(key, r)
            return r
        w.__name__ = fn.__name__; w.cache = cache
        return w
    return deco
