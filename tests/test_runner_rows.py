"""How one model reply becomes an answer row: `split_think` (reasoning moved out of the content) and `harness_row`
(an agent task's record becomes the columns of an answer, and a lost server becomes an error, not a score)."""
import json
import os
import subprocess
import sys

import pytest

from evalkit import runner


# ---------- split_think ----------

def test_a_think_block_in_the_content_moves_to_the_reasoning():
    assert runner.split_think("<think>step one, step two</think>\nThe answer is 7.", None) == (
        "The answer is 7.", "step one, step two")


def test_a_reasoning_the_server_already_split_is_left_alone():
    assert runner.split_think("<think>x</think> kept as written", "server reasoning") == (
        "<think>x</think> kept as written", "server reasoning")


def test_content_without_a_think_block_is_unchanged():
    assert runner.split_think("just an answer", None) == ("just an answer", None)
    assert runner.split_think("just an answer", "") == ("just an answer", "")


def test_the_answer_is_what_follows_the_last_think_block():
    content = "<think>first</think> not yet <think>second</think> final"
    answer, reasoning = runner.split_think(content, None)
    assert answer == "final"
    assert "second" in reasoning and "first" in reasoning


def test_a_reply_that_only_closes_the_think_block_still_splits():
    # templates that open the block in the prompt send only the closing tag
    assert runner.split_think("reasoning here</think>answer", None) == ("answer", "reasoning here")


def test_a_reply_that_ends_in_the_think_block_has_an_empty_answer():
    assert runner.split_think("<think>ran out of tokens</think>", None) == ("", "ran out of tokens")


def test_no_content_stays_no_content():
    assert runner.split_think(None, None) == (None, None)
    assert runner.split_think("", "why") == ("", "why")


# ---------- harness_row: columns ----------

def record(**kw):
    return {"stop": "end_turn", "results": {"t1": True}, "tokens": 200, "gen_s": 4.0, "prompt_tokens": 1000,
            "prompt_s": 2.0, "content": "final message", **kw}


def test_a_finished_record_is_an_ok_answer():
    row = runner.harness_row(record())
    assert (row["status"], row["error_kind"], row["content"]) == ("ok", None, "final message")
    assert (row["gen_tokens"], row["prompt_tokens"], row["finish_reason"]) == (200, 1000, "end_turn")


def test_speeds_come_from_tokens_and_seconds():
    row = runner.harness_row(record())
    assert (row["gen_tps"], row["prompt_tps"]) == (50.0, 500.0)


def test_speeds_are_empty_without_seconds():
    row = runner.harness_row(record(gen_s=0, prompt_s=None))
    assert (row["gen_tps"], row["prompt_tps"]) == (None, None)


def test_speeds_are_rounded_to_one_decimal():
    assert runner.harness_row(record(tokens=100, gen_s=3.0))["gen_tps"] == 33.3


def test_without_content_the_answer_is_the_files_the_agent_left():
    rec = record(content=None, files={"b.py": "B", "a.py": "A"})
    assert runner.harness_row(rec)["content"] == "### a.py\nA\n\n### b.py\nB"


def test_an_empty_stop_reason_is_no_finish_reason():
    assert runner.harness_row(record(stop=""))["finish_reason"] is None


def test_the_record_is_kept_in_extra_without_its_content():
    extra = json.loads(runner.harness_row(record())["extra"])["harness_record"]
    assert "content" not in extra
    assert extra["results"] == {"t1": True} and extra["tokens"] == 200


# ---------- harness_row: a lost server is an error ----------

@pytest.mark.parametrize("stop", ["error: <urlopen error [Errno 111] Connection refused>",
                                  "error: Remote end closed connection without response",
                                  "http 500: server fell over", "http 503: busy"])
def test_a_lost_server_is_an_error_whatever_the_results_say(stop):
    row = runner.harness_row(record(stop=stop))
    assert row["status"] == "error" and row["error_detail"] == stop and row["error_kind"] in ("server_down", "harness")


def test_an_http_4xx_before_the_model_worked_is_an_error():
    for rec in (record(stop="http 400: bad request", results={}, tokens=0),
                record(stop="http 400: bad request", tokens=0),
                record(stop="http 400: bad request", results={})):
        assert runner.harness_row(rec)["status"] == "error"


def test_an_http_4xx_after_the_model_worked_is_the_models_own_end():
    row = runner.harness_row(record(stop="http 400: context full"))
    assert (row["status"], row["error_kind"], row["error_detail"], row["finish_reason"]) == (
        "ok", None, None, "http 400: context full")


def test_the_sampler_counts_every_process_of_the_server_session():
    engine_code = "import os, time; os.setpgid(0, 0); x = bytearray(80 << 20); print(os.getpid(), flush=True); time.sleep(30)"
    server = subprocess.Popen(
        [sys.executable, "-c",
         f"import subprocess, sys; subprocess.run([sys.executable, '-c', {engine_code!r}])"],
        start_new_session=True, stdout=subprocess.PIPE, text=True)
    try:
        engine = int(server.stdout.readline())
        s = runner.Sampler(server.pid, every=0.05)
        s.start()
        s.stop()
        parent = 0
        for line in open(f"/proc/{server.pid}/status"):
            if line.startswith("VmRSS"):
                parent = int(line.split()[1]) // 1024
        assert s.rss is not None and s.rss >= parent + 80
        assert engine
    finally:
        os.killpg(server.pid, 9)
        server.wait()
