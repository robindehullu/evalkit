from solution import *  # noqa


def test_all():
    assert parse_csv_line("a,b,c")==["a","b","c"]
    assert parse_csv_line("a,,c")==["a","","c"]
    assert parse_csv_line('""')==[""]
    assert parse_csv_line('"a,b",c')==["a,b","c"]
    assert parse_csv_line('"he said ""hi""",x')==['he said "hi"',"x"]
    assert parse_csv_line("")==[""]
    assert parse_csv_line(",")==["",""]
    assert parse_csv_line(" a , b ")==[" a "," b "]
