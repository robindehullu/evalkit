"""harness.run watches the requests of an external harness for the errors runner.answer_error can classify, and
only for those: any other exception is a bug and never reaches answer_error."""
import http.client
import types
import urllib.error
from pathlib import Path

import pytest

from conftest import answer_harness
from evalkit import harness, runner

ROOT = Path(__file__).resolve().parent.parent
CLASSIFIED = [runner.ServerUnavailable("down"), runner.AnswerTimeout("slow"), TimeoutError(), ConnectionResetError(),
              http.client.RemoteDisconnected("closed"), urllib.error.URLError("refused"),
              urllib.error.HTTPError("http://x", 503, "unavailable", {}, None)]


def run_with(monkeypatch, failure):
    """harness.run on an agent task whose first request raises `failure`; (the failure harness.run reports, the
    exceptions runner.answer_error was asked about)."""
    mod = harness._module(ROOT, "h2h2")

    def post(*a, **kw):
        raise failure

    asked = []
    real = runner.answer_error
    answer_harness(monkeypatch, mod, post)
    monkeypatch.setattr(runner, "answer_error", lambda e: asked.append(e) or real(e))
    srv = types.SimpleNamespace(base="http://127.0.0.1:9",
                                url="http://127.0.0.1:9/v1/chat/completions")
    task = next(t["id"] for t in mod.all_tasks() if t.get("cat") == "agent")
    out = harness.run(ROOT, srv, {"name": "stub", "engine": "external", "url": srv.url, "served_model": "stub"}, {"harness": {"module": "h2h2", "task": task}},
                      {"seed": 1}, 1)
    return out[2], asked


@pytest.mark.parametrize("bug", [KeyError("choices"), ValueError("not json"), AttributeError("x"), TypeError("x")])
def test_a_bug_in_a_request_is_not_asked_about(monkeypatch, bug):
    failure, asked = run_with(monkeypatch, bug)
    assert failure is None
    assert asked == []


def test_an_oserror_that_is_no_network_error_is_no_answer_error(monkeypatch):
    failure, _ = run_with(monkeypatch, FileNotFoundError("tests_visible.py"))
    assert failure is None


@pytest.mark.parametrize("error", CLASSIFIED, ids=lambda e: type(e).__name__)
def test_a_request_error_is_recorded(monkeypatch, error):
    failure, asked = run_with(monkeypatch, error)
    assert isinstance(failure, runner.AnswerError)
    assert asked == [error]


@pytest.mark.parametrize("error", CLASSIFIED, ids=lambda e: type(e).__name__)
def test_everything_answer_error_classifies_is_a_request_error(error):
    assert runner.answer_error(error) is not None
    assert isinstance(error, runner.REQUEST_ERRORS)
