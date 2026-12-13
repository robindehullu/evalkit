from solution import *  # noqa


def test_all():
    c=TTLLRU(2);c.put("a",1,0,10);c.put("b",2,0,10);assert c.get("a",1)==1;c.put("c",3,2,10)
    assert c.get("b",3) is None;assert c.get("a",3)==1;assert c.get("c",3)==3
    c=TTLLRU(2);c.put("a",1,0,100);c.put("b",2,0,5);assert c.get("a",1)==1;assert c.get("b",2)==2;c.put("c",3,6,10)
    assert c.get("a",7)==1;assert c.get("b",7) is None;assert c.get("c",7)==3
    c=TTLLRU(1);c.put("x",1,0,5);assert c.get("x",4)==1;assert c.get("x",5) is None
    c=TTLLRU(2);c.put("a",1,0,10);c.put("b",2,0,10);c.put("a",9,1,10);assert c.get("b",2)==2;assert c.get("a",2)==9
