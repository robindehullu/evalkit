from solution import eval_expr


def test_precedence():
    got = eval_expr("1+2*3")
    assert got == 7, got


def test_parentheses():
    got = eval_expr("(1+2)*3")
    assert got == 9, got


def test_unary_minus_first():
    got = eval_expr("-3+5")
    assert got == 2, got


def test_unary_minus_after_an_operator():
    got = eval_expr("2*-3")
    assert got == -6, got


def test_division():
    got = eval_expr("7/2")
    assert got == 3, got


def test_division_truncates_toward_zero():
    got = eval_expr("-7/2")
    assert got == -3, got


def test_spaces():
    got = eval_expr(" 10 - ( 2 + 3 ) * 2 ")
    assert got == 0, got


def test_two_unary_minuses():
    got = eval_expr("--4")
    assert got == 4, got


def test_nested_parentheses():
    got = eval_expr("2*(3+(4-1))/-2")
    assert got == -6, got
