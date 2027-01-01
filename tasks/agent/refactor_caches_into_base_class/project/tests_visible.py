from cache import LRUCache, LFUCache, TTLCache, memoize
c = LRUCache(2); c.put("a", 1); c.put("b", 2); c.get("a"); c.put("c", 3)
assert c.get("b") is None and c.get("a") == 1
assert c.stats() == {"hits": 2, "misses": 1, "evictions": 1, "size": 2}
f = LFUCache(2); f.put("a", 1); f.put("b", 2); f.get("a"); f.put("c", 3)
assert f.get("b") is None and f.get("a") == 1
print("visible tests passed")
