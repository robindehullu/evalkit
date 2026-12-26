from solution import longest_valid_parens


def test_unclosed_start():
    got = longest_valid_parens("(()")
    assert got == (1, 2), got


def test_unopened_start():
    got = longest_valid_parens(")()())")
    assert got == (1, 4), got


def test_empty():
    got = longest_valid_parens("")
    assert got == (0, 0), got


def test_the_earliest_of_equal_length():
    got = longest_valid_parens("()(()")
    assert got == (0, 2), got


def test_nested():
    got = longest_valid_parens("(()())")
    assert got == (0, 6), got


def test_none():
    got = longest_valid_parens("))((")
    assert got == (0, 0), got
