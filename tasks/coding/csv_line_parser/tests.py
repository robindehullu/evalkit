from solution import parse_csv_line


def test_plain_fields():
    got = parse_csv_line("a,b,c")
    assert got == ["a", "b", "c"], got


def test_an_empty_field():
    got = parse_csv_line("a,,c")
    assert got == ["a", "", "c"], got


def test_an_empty_quoted_field():
    got = parse_csv_line('""')
    assert got == [""], got


def test_a_comma_inside_quotes():
    got = parse_csv_line('"a,b",c')
    assert got == ["a,b", "c"], got


def test_a_doubled_quote():
    got = parse_csv_line('"he said ""hi""",x')
    assert got == ['he said "hi"', "x"], got


def test_an_empty_line():
    got = parse_csv_line("")
    assert got == [""], got


def test_only_a_comma():
    got = parse_csv_line(",")
    assert got == ["", ""], got


def test_spaces_are_kept():
    got = parse_csv_line(" a , b ")
    assert got == [" a ", " b "], got
