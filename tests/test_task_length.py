"""evalkit/task_length.py: which tasks are short, medium and long, the same whatever is compared."""
from evalkit import task_length


def task(category="math", **seconds):
    return {"category": category, "duration": seconds}


def config(variant, status="active", vision=1, thinking=1, effort=""):
    """effort: of one made for a further effort, whose name ends in it, except "off" (configs.display_name)"""
    return {"base_variant": variant, "variant": variant + effort, "status": status, "vision": vision, "thinking": thinking}


def test_three_equal_groups_by_duration():
    tasks = [task(a=s) for s in (30, 1, 90, 2, 60, 3)]
    assert task_length.split(tasks, ["a"]) == ["medium", "short", "long", "short", "long", "medium"]


def test_a_slow_config_does_not_decide_the_order():
    # b and c agree; a is 1000 times slower and has the opposite order
    tasks = [task(a=3000, b=1, c=1), task(a=2000, b=2, c=2), task(a=1000, b=3, c=3)]
    assert task_length.split(tasks, ["a", "b", "c"]) == ["short", "medium", "long"]


def test_a_config_that_does_not_decide_changes_nothing():
    tasks = [task(a=1, extra=99), task(a=2, extra=50), task(a=3, extra=1)]
    assert task_length.split(tasks, ["a"]) == ["short", "medium", "long"]


def test_a_task_without_a_duration_is_in_no_group():
    tasks = [task(a=1), task(a=None), task(), task(a=2), task(a=3)]
    assert task_length.split(tasks, ["a"]) == ["short", None, None, "medium", "long"]
    assert task_length.split([task(), task(a=None)], ["a"]) == [None, None]
    assert task_length.split([], ["a"]) == []


def test_only_configs_in_use_decide():
    assert task_length.deciding({"a": config("A"), "b": config("B", "preferred"), "old": config("C", "archived"),
                                 "try": config("D", "test")}) == ["a", "b"]


def test_a_variant_decides_once_and_not_by_an_extra_effort():
    one = {"m": config("M")}
    more = {**one, "m-low": config("M", effort=" · low"), "m-off": config("M", thinking=0)}
    assert task_length.deciding(one) == task_length.deciding(more) == ["m"]
    # also when the file itself does not think and the extra effort does
    assert task_length.deciding({"q": config("Q", thinking=0), "q-high": config("Q", effort=" · high")}) == ["q"]
    # the setup that is preferred, when several of a variant are in use; without images it is a variant of its own
    assert task_length.deciding({"a": config("M"), "b": config("M", "preferred"), "c": config("M", vision=0)}) == ["b", "c"]


def test_what_a_group_holds():
    tasks = [task("agent", a=10, b=30), task("coding", a=40, b=20), task("agent", a=50, b=70)]
    assert task_length.describe(tasks, ["a", "b"]) == {
        "n": 3, "from": 20, "to": 60, "categories": {"agent": 2, "coding": 1}}
    assert task_length.describe([], ["a"]) == {"n": 0, "from": None, "to": None, "categories": {}}
