"""The hidden tests: CASES holds (name, code), and PRE runs before the code of each."""

PRE = "from cache import LRUCache, LFUCache, TTLCache, memoize\nclass Clk:\n    t=0\n    def __call__(self): return self.t\n"
CASES = [
 ("LRU behaviour kept", 'c=LRUCache(2);c.put("a",1);c.put("b",2);c.get("a");c.put("c",3)\nassert c.get("b") is None;assert c.get("a")==1;assert len(c)==2'),
 ("LRU stats", 'c=LRUCache(1);c.put("a",1);c.put("b",2);c.get("b");c.get("a")\nassert c.stats()=={"hits":1,"misses":1,"evictions":1,"size":1}'),
 ("update is not an eviction", 'c=LRUCache(1);c.put("a",1);c.put("a",2)\nassert c.get("a")==2;assert c.stats()["evictions"]==0'),
 ("zero capacity rejected", 'for K in (LRUCache,LFUCache):\n    try:\n        K(0)\n        raise AssertionError("should raise")\n    except ValueError: pass'),
 ("LFU evicts least frequent", 'f=LFUCache(2);f.put("a",1);f.put("b",2);f.get("a");f.get("a");f.get("b");f.put("c",3)\nassert f.get("b") is None;assert f.get("a")==1;assert f.get("c")==3'),
 ("LFU tie evicts least recent", 'f=LFUCache(2);f.put("a",1);f.put("b",2);f.get("a");f.get("b");f.put("c",3)\nassert f.get("a") is None;assert f.get("b")==2'),
 ("LFU put counts as use", 'f=LFUCache(2);f.put("a",1);f.put("a",2);f.put("b",3);f.put("c",4)\nassert f.get("a")==2;assert f.get("b") is None'),
 ("LFU new key can be evicted next", 'f=LFUCache(2);f.put("a",1);f.get("a");f.put("b",2);f.put("c",3);f.put("d",4)\nassert f.get("a")==1;assert f.get("c") is None;assert f.get("d")==4'),
 ("LFU stats", 'f=LFUCache(1);f.put("a",1);f.put("b",2);f.get("a");f.get("b")\nassert f.stats()=={"hits":1,"misses":1,"evictions":1,"size":1}'),
 ("TTL expires at the boundary", 'k=Clk();c=TTLCache(2,10,k);c.put("a",1);k.t=9\nassert c.get("a")==1;k.t=10\nassert c.get("a") is None'),
 ("TTL get does not extend", 'k=Clk();c=TTLCache(2,10,k);c.put("a",1);k.t=9;c.get("a");k.t=11\nassert c.get("a") is None'),
 ("TTL expired not counted in size", 'k=Clk();c=TTLCache(2,5,k);c.put("a",1);k.t=3;c.put("b",2);k.t=6\nassert len(c)==1'),
 ("TTL expired miss is counted", 'k=Clk();c=TTLCache(2,5,k);c.put("a",1);k.t=6;c.get("a")\nassert c.stats()["misses"]==1;assert c.stats()["hits"]==0'),
 ("memoize caches", 'n=[]\n@memoize(LRUCache(4))\ndef f(x):\n    n.append(x);return x*2\nassert f(2)==4;assert f(2)==4;assert len(n)==1'),
 ("memoize kwargs and order", 'n=[]\n@memoize(LRUCache(4))\ndef f(a,b=0):\n    n.append(1);return a+b\nassert f(1,b=2)==3;assert f(1,b=2)==3;assert len(n)==1'),
 ("memoize caches None", 'n=[]\n@memoize(LRUCache(4))\ndef f():\n    n.append(1);return None\nf();f()\nassert len(n)==1'),
 ("memoize keeps name", '@memoize(LRUCache(1))\ndef hello(): return 1\nassert hello.__name__=="hello"'),
]
