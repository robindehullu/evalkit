from solution import min_window


def test_three_characters():
    got = min_window("ADOBECODEBANC", "ABC")
    assert got == "BANC", got


def test_too_few_of_a_character():
    got = min_window("a", "aa")
    assert got == "", got


def test_the_whole_string():
    got = min_window("aa", "aa")
    assert got == "aa", got


def test_the_earliest_of_equal_length():
    got = min_window("abcabc", "cb")
    assert got == "bc", got


def test_empty_t():
    got = min_window("xyz", "")
    assert got == "", got


def test_counts_repeats():
    got = min_window("aXbXa", "aa")
    assert got == "aXbXa", got
