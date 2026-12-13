from solution import *  # noqa


def test_all():
    assert topo_lex(3,[])==[0,1,2]
    assert topo_lex(4,[(3,0),(1,0)])==[1,2,3,0]
    assert topo_lex(2,[(0,1),(1,0)]) is None
    assert topo_lex(5,[(4,3),(3,2),(2,1),(1,0)])==[4,3,2,1,0]
    assert topo_lex(6,[(5,2),(5,0),(4,0),(4,1),(2,3),(3,1)])==[4,5,0,2,3,1]
    assert topo_lex(1,[(0,0)]) is None
