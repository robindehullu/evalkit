"""The hidden tests: CASES holds (name, code), and PRE runs before the code of each."""

PRE = "from decimal import Decimal as D\nfrom pricing import line_total, tax\nfrom stock import Stock, OutOfStock\nfrom orders import place_order, fulfil, cancel\n"
CASES = [
 ("discount before rounding", 'assert line_total(D("0.99"), 1, 50) == D("0.50")'),
 ("result is cents", 'assert line_total(D("3.33"), 3, 10) == D("8.99")\nassert line_total(D("3.33"), 3, 10).as_tuple().exponent == -2'),
 ("tax half up", 'assert tax(D("10.05"), 10) == D("1.01")\nassert tax(D("0.05"), 10) == D("0.01")'),
 ("order totals", 's=Stock({"a":5,"b":5});o=place_order(s,[("a",D("0.99"),1,50),("b",D("10.00"),2,0)],10)\nassert o.subtotal==D("20.50");assert o.tax==D("2.05");assert o.total==D("22.55")'),
 ("rollback on failure", 's=Stock({"a":5,"b":1})\ntry:\n    place_order(s,[("a",D("1"),2,0),("b",D("1"),2,0)],0)\n    raise AssertionError("should raise")\nexcept OutOfStock: pass\nassert s.available("a")==5;assert s.available("b")==1'),
 ("rollback with several lines", 's=Stock({"a":5,"b":5,"c":0})\ntry:\n    place_order(s,[("a",D("1"),1,0),("b",D("1"),1,0),("c",D("1"),1,0)],0)\nexcept OutOfStock: pass\nassert s.available("a")==5;assert s.available("b")==5'),
 ("commit clears reservation", 's=Stock({"a":5});o=place_order(s,[("a",D("1"),2,0)],0);fulfil(s,o)\nassert s.levels["a"]==3;assert s.available("a")==3'),
 ("no drift after many orders", 's=Stock({"a":10})\nfor _ in range(5):\n    fulfil(s,place_order(s,[("a",D("1"),2,0)],0))\nassert s.available("a")==0'),
 ("cancel returns stock", 's=Stock({"a":5});o=place_order(s,[("a",D("1"),2,0)],0);cancel(s,o)\nassert s.available("a")==5;assert s.levels["a"]==5'),
 ("cannot oversell after commit", 's=Stock({"a":2});fulfil(s,place_order(s,[("a",D("1"),2,0)],0))\ntry:\n    s.reserve("a",1)\n    raise AssertionError("should raise")\nexcept OutOfStock: pass'),
]
