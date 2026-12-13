from solution import *  # noqa


def test_all():
    assert wrap("a b c",3)==["a b","c"]
    assert wrap("hello world",5)==["hello","world"]
    assert wrap("abcdefgh",3)==["abc","def","gh"]
    assert wrap("hi abcdefg x",3)==["hi","abc","def","g x"]
    assert wrap(" ",4)==[]
    assert wrap("a  b",10)==["a b"]
