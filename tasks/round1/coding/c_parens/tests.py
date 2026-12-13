from solution import *  # noqa


def test_all():
    assert longest_valid_parens("(()")==(1,2)
    assert longest_valid_parens(")()())")==(1,4)
    assert longest_valid_parens("")==(0,0)
    assert longest_valid_parens("()(()")==(0,2)
    assert longest_valid_parens("(()())")==(0,6)
    assert longest_valid_parens("))((")==(0,0)
