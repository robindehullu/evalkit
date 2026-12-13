from solution import *  # noqa


def test_all():
    assert eval_expr("1+2*3")==7
    assert eval_expr("(1+2)*3")==9
    assert eval_expr("-3+5")==2
    assert eval_expr("2*-3")==-6
    assert eval_expr("7/2")==3
    assert eval_expr("-7/2")==-3
    assert eval_expr(" 10 - ( 2 + 3 ) * 2 ")==0
    assert eval_expr("--4")==4
    assert eval_expr("2*(3+(4-1))/-2")==-6
