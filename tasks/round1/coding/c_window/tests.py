from solution import *  # noqa


def test_all():
    assert min_window("ADOBECODEBANC","ABC")=="BANC"
    assert min_window("a","aa")==""
    assert min_window("aa","aa")=="aa"
    assert min_window("abcabc","cb")=="bc"
    assert min_window("xyz","")==""
    assert min_window("aXbXa","aa")=="aXbXa"
