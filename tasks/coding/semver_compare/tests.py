from solution import semver_cmp


def test_major():
    got = semver_cmp("1.0.0", "2.0.0")
    assert got == -1, got


def test_prerelease_before_release():
    got = semver_cmp("1.0.0-alpha", "1.0.0")
    assert got == -1, got


def test_fewer_identifiers_first():
    got = semver_cmp("1.0.0-alpha", "1.0.0-alpha.1")
    assert got == -1, got


def test_number_before_word():
    got = semver_cmp("1.0.0-alpha.1", "1.0.0-alpha.beta")
    assert got == -1, got


def test_words_in_ascii_order():
    got = semver_cmp("1.0.0-alpha.beta", "1.0.0-beta")
    assert got == -1, got


def test_prerelease_numbers_as_numbers():
    got = semver_cmp("1.0.0-beta.2", "1.0.0-beta.11")
    assert got == -1, got


def test_rc_before_release():
    got = semver_cmp("1.0.0-rc.1", "1.0.0")
    assert got == -1, got


def test_build_metadata_is_ignored():
    got = semver_cmp("1.0.0+a", "1.0.0+b")
    assert got == 0, got


def test_minor_as_a_number():
    got = semver_cmp("1.10.0", "1.9.0")
    assert got == 1, got


def test_first_identifier_number_before_word():
    got = semver_cmp("1.0.0-1", "1.0.0-a")
    assert got == -1, got
