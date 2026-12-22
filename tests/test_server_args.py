"""Changing a config's llama-server arguments (explore studies): flags without a value and short/long spellings."""
from evalkit import explore, server_args


def test_setting_a_flag_that_has_no_value_keeps_the_next_flag():
    args = ["--no-mmap", "-c", "32768"]
    assert explore.change_args(args, {"set": {"--no-mmap": "1"}}) == ["--no-mmap", "1", "-c", "32768"]


def test_set_replaces_the_value_given_with_the_other_spelling():
    args = ["--ctx-size", "32768", "-ngl", "99"]
    assert explore.change_args(args, {"set": {"-c": "65536"}}) == ["--ctx-size", "65536", "-ngl", "99"]


def test_set_never_leaves_a_flag_twice():
    args = ["-ctk", "f16", "--cache-type-k", "f16"]
    assert explore.change_args(args, {"set": {"--cache-type-k": "q8_0"}}) == ["-ctk", "q8_0"]


def test_remove_drops_every_spelling_with_its_value():
    args = ["-c", "8192", "--ctx-size", "4096", "--jinja"]
    assert explore.change_args(args, {"remove": ["--ctx-size"]}) == ["--jinja"]


def test_set_to_null_removes_a_flag_without_value():
    assert explore.change_args(["--no-mmap", "-c", "8192"], {"set": {"--no-mmap": None}}) == ["-c", "8192"]


def test_negative_numbers_are_values():
    assert explore.change_args(["-n", "-1", "-c", "8192"], {"remove": ["-n"]}) == ["-c", "8192"]


def test_a_change_the_base_already_has_changes_nothing():
    # the planner skips a level the base already uses: it must see -ctk q8_0 as --cache-type-k q8_0
    base = ["-c", "65536", "--cache-type-k", "q8_0", "--cache-type-v", "q8_0"]
    assert explore.change_args(base, {"set": {"-ctk": "q8_0", "-ctv": "q8_0"}}) == base


def test_get_reads_any_spelling():
    assert server_args.get(["--ctx-size", "65536"], "-c") == "65536"
    assert server_args.get(["-ngl", "99"], "--n-gpu-layers") == "99"
    assert server_args.get(["--jinja"], "-c") is None
    assert server_args.has(["-mm", "x.gguf"], "--mmproj")


def test_listed_turns_the_stored_pairs_back_into_arguments():
    args = ["--a-flag", "--b", "1", "--b", "2"]
    assert server_args.listed(server_args.normal(args)) == args
