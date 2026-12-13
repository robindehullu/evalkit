from solution import *  # noqa


def test_all():
    assert semver_cmp("1.0.0","2.0.0")==-1
    assert semver_cmp("1.0.0-alpha","1.0.0")==-1
    assert semver_cmp("1.0.0-alpha","1.0.0-alpha.1")==-1
    assert semver_cmp("1.0.0-alpha.1","1.0.0-alpha.beta")==-1
    assert semver_cmp("1.0.0-alpha.beta","1.0.0-beta")==-1
    assert semver_cmp("1.0.0-beta.2","1.0.0-beta.11")==-1
    assert semver_cmp("1.0.0-rc.1","1.0.0")==-1
    assert semver_cmp("1.0.0+a","1.0.0+b")==0
    assert semver_cmp("1.10.0","1.9.0")==1
    assert semver_cmp("1.0.0-1","1.0.0-a")==-1
