from solution import parse_duration

def test_basic():
    assert parse_duration("P3DT4H5M") == 3 * 86400 + 4 * 3600 + 5 * 60

def test_seconds_only():
    assert parse_duration("PT45S") == 45

def test_days_only():
    assert parse_duration("P1D") == 86400

def test_zero_component():
    assert parse_duration("PT1H0M30S") == 3630

def _raises(s):
    try:
        parse_duration(s)
    except ValueError:
        return True
    return False

def test_invalid():
    assert all(_raises(s) for s in ["", "P", "PT", "3D", "P1H"])
