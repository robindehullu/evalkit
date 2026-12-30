"""The arithmetic of a parallel test's level on hand-made timings (parallel.level_numbers), and reading a stream."""
import json

import pytest

from evalkit import parallel, runner, stream


def req(start, end, tokens=10, first=None, error=None, **k):
    """A request from start to end, its first token at `first` (default: as it starts)."""
    return {"started_at": start, "duration_s": end - start, "ttft_s": None if error else (start if first is None else first) - start,
            "gen_tokens": None if error else tokens, "error_kind": error, "prompt_tokens": 50, "cached_tokens": 0,
            "vram_peak_mib": None, "gpu_power_avg_w": None, **k}


def test_busy_is_the_time_every_client_has_a_request_in_flight():
    spans = [(0, 4), (1, 3), (3, 6), (5, 8)]
    assert parallel.busy_times(spans, 2) == [(1, 3), (3, 4), (5, 6)]
    assert parallel.busy_times(spans, 1) == [(0, 1), (4, 5), (6, 8)]
    assert parallel.busy_times(spans, 3) == [] and parallel.busy_times([], 1) == []


def test_the_total_counts_only_the_busy_time_and_the_part_of_a_reply_inside_it():
    # client 1: 0-10; client 2: 0-5, then nothing. Busy 0-5, in which client 1 wrote half its tokens
    x = parallel.level_numbers([req(0, 10, 100), req(0, 5, 40)], 2)
    assert x["busy_s"] == 5 and x["total_tps"] == (50 + 40) / 5


def test_tokens_are_written_from_the_first_one_on_not_while_the_prompt_is_read():
    # client 1 reads its prompt for 5 s and writes in the 5 s after; busy is 0-6, so one fifth of its reply is inside
    x = parallel.level_numbers([req(0, 10, 100, first=5), req(0, 6, 60)], 2)
    assert x["total_tps"] == pytest.approx((20 + 60) / 6)


def test_the_gap_between_two_requests_of_a_client_is_not_busy_time():
    x = parallel.level_numbers([req(0, 2, 20), req(3, 5, 20)], 1)
    assert x["busy_s"] == 4 and x["total_tps"] == 10


def test_a_reply_that_came_all_at_once_counts_when_it_came():
    x = parallel.level_numbers([req(0, 4, 8, first=4), req(0, 9, 8, first=9)], 2)
    assert x["total_tps"] == 8 / 4 and x["request_tps"] is None


def test_the_speed_per_request_leaves_out_the_replies_that_end_with_fewer_clients():
    # the last reply speeds up once it is alone: 21 tokens in 2 s, against 11 in 2 s for the others
    x = parallel.level_numbers([req(0, 2, 11), req(0, 2, 11), req(2, 4, 11), req(2, 5, 31)], 2)
    assert x["request_tps"] == 5.0
    assert x["ok"] == 4 and x["ttft_p50_s"] == 0


def test_the_95th_percentile_needs_enough_replies_and_is_then_not_the_slowest():
    waits = lambda n: [req(10 * i, 10 * i + 9, first=10 * i + i / 10) for i in range(n)]
    assert parallel.level_numbers(waits(parallel.P95_MIN - 1), 1)["ttft_p95_s"] is None
    x = parallel.level_numbers(waits(20), 1)
    assert x["ttft_p95_s"] == pytest.approx(1.8) and x["ttft_p50_s"] == pytest.approx(0.95)   # the slowest took 1.9
    assert all(parallel.requests_for(n) > parallel.P95_MIN for n in (1, 2, 4, 8, 32))
    assert parallel.requests_for(32) == 32 * parallel.ROUNDS


def test_a_failed_request_is_in_flight_until_it_fails_and_adds_no_tokens():
    x = parallel.level_numbers([req(0, 4, 40), req(0, 2, error="timeout"), req(2, 4, 20)], 2)
    assert (x["requests"], x["ok"], x["failed"]) == (3, 2, {"timeout": 1})
    assert x["busy_s"] == 4 and x["total_tps"] == 60 / 4


def test_a_level_where_everything_failed_has_no_speeds():
    x = parallel.level_numbers([req(0, 1, error="server_down"), req(0, 1, error="server_down")], 2)
    assert x["ok"] == 0 and x["failed"] == {"server_down": 2}
    assert all(x[k] is None for k in ("total_tps", "request_tps", "ttft_p50_s", "ttft_p95_s", "gen_tokens"))


def test_vram_is_the_highest_and_power_the_average_by_length():
    x = parallel.level_numbers([req(0, 1, vram_peak_mib=100, gpu_power_avg_w=100.0),
                                req(1, 4, vram_peak_mib=300, gpu_power_avg_w=300.0), req(4, 5)], 1)
    assert x["vram_peak_mib"] == 300 and x["gpu_power_avg_w"] == 250


# ---------- the stream ----------

def lines(*events):
    return [b"data: " + (e if isinstance(e, bytes) else json.dumps(e).encode()) + b"\n" for e in events]


def delta(**d):
    return {"choices": [{"index": 0, "delta": d, "finish_reason": None}]}


USAGE = {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 7}}


def read(*events, deadline=1000):
    ticks = iter(range(10_000))
    return parallel.read_stream("http://x/v1", lines(*events), lambda: next(ticks), deadline)


@pytest.mark.parametrize("key", stream.TEXT_KEYS)
def test_the_first_token_is_the_first_chunk_with_text_reasoning_included(key):
    # clock() is read once per line until the text is found: 0 and 1 for the chunks without text, 2 and 3 for the text
    got = read(delta(role="assistant", content=""), delta(content=None), delta(**{key: "Hi"}), delta(content="!"),
               USAGE, b"[DONE]")
    assert got == {"first": 3, "usage": USAGE["usage"]}


def test_a_keep_alive_comment_is_no_chunk():
    got = parallel.read_stream("http://x", [b": keep-alive\n", b"\n", *lines(delta(content="a"), USAGE, b"[DONE]")],
                               lambda: 1, 10)
    assert got["first"] == 1


@pytest.mark.parametrize("events, kind", [
    ((delta(content="a"), b"[DONE]"), runner.RequestRefused),                                     # no usage
    ((delta(content="a"), USAGE), runner.ServerUnavailable),                                      # cut off
    ((b"{oops",), runner.RequestRefused),
    ((delta(content="a"), {"error": {"type": "server_error", "code": 500, "message": "m"}}), runner.ServerError),
    (({"error": {"type": "invalid_request_error", "code": 400, "message": "m"}},), runner.RequestRefused),
    (({"error": "it broke"},), runner.ServerUnavailable),
])
def test_a_stream_that_goes_wrong_is_the_error_it_is(events, kind):
    with pytest.raises(kind) as e:
        read(*events)
    assert type(e.value) is kind


def test_a_reply_that_never_ends_times_out():
    with pytest.raises(runner.AnswerTimeout):
        read(*[delta(content="a")] * 50, deadline=20)
