from sheet import Sheet
s = Sheet()
s.set("A1", 2); s.set("A2", 3); s.set("B1", "=A1*A2+1")
assert s.get("B1") == 7
s.set("B2", "=SUM(A1:A2)")
assert s.get("B2") == 5
s.set("A1", 10)
assert s.get("B1") == 31
s.set("C1", "=IF(A1>5, 1, 2)")
assert s.get("C1") == 1
s.set("C2", "hello")
assert s.get("C2") == "hello" and s.get("D9") is None
print("visible tests passed")
