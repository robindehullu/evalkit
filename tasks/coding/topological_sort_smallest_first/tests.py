from solution import topo_lex


def test_no_edges():
    got = topo_lex(3, [])
    assert got == [0, 1, 2], got


def test_smallest_first():
    got = topo_lex(4, [(3, 0), (1, 0)])
    assert got == [1, 2, 3, 0], got


def test_a_cycle():
    got = topo_lex(2, [(0, 1), (1, 0)])
    assert got is None, got


def test_a_reversed_chain():
    got = topo_lex(5, [(4, 3), (3, 2), (2, 1), (1, 0)])
    assert got == [4, 3, 2, 1, 0], got


def test_several_branches():
    got = topo_lex(6, [(5, 2), (5, 0), (4, 0), (4, 1), (2, 3), (3, 1)])
    assert got == [4, 5, 0, 2, 3, 1], got


def test_an_edge_to_itself():
    got = topo_lex(1, [(0, 0)])
    assert got is None, got
