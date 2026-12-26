from solution import wrap


def test_fills_lines():
    got = wrap("a b c", 3)
    assert got == ["a b", "c"], got


def test_words_of_exactly_the_width():
    got = wrap("hello world", 5)
    assert got == ["hello", "world"], got


def test_cuts_a_long_word():
    got = wrap("abcdefgh", 3)
    assert got == ["abc", "def", "gh"], got


def test_goes_on_after_a_cut_word():
    got = wrap("hi abcdefg x", 3)
    assert got == ["hi", "abc", "def", "g x"], got


def test_only_spaces():
    got = wrap(" ", 4)
    assert got == [], got


def test_several_spaces():
    got = wrap("a  b", 10)
    assert got == ["a b"], got
