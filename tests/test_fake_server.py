"""The stub server answers by task id, so rewording a task does not change what it replies."""
import json
import threading
import urllib.request
from pathlib import Path

import pytest
import yaml

import fake_server
from evalkit import tasks

REPO = Path(__file__).resolve().parent.parent


def ask(server, prompt):
    body = {"messages": [{"role": "user", "content": prompt}]}
    req = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                                 data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as f:
        return json.loads(f.read())["choices"][0]["message"]["content"]


@pytest.fixture
def serve():
    started = []

    def start(root):
        srv = fake_server.make_server(0, root, delay=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        started.append(srv)
        return srv
    yield start
    for s in started:
        s.shutdown()
        s.server_close()


def task_root(tmp_path, tasks_by_id):
    for tid, prompt in tasks_by_id.items():
        folder = tmp_path / "tasks" / tid.replace(".", "_")
        folder.mkdir(parents=True)
        (folder / "task.yaml").write_text(yaml.safe_dump({"id": tid, "prompt": prompt, "grader": {"type": "exact"},
                                                     "expected": 1}))
    return tmp_path


def test_every_reply_belongs_to_a_task_that_exists():
    ids = {t["task_id"] for t in tasks.discover(REPO)}
    assert set(fake_server.REPLIES) <= ids


def test_a_task_gets_its_reply_whatever_its_prompt_says(tmp_path, serve):
    root = task_root(tmp_path, {"coding.iso8601_duration_parser": "Completely different wording of that question.",
                                "math.divisible_3_or_5_not_7": "Another question altogether."})
    srv = serve(root)
    assert ask(srv, "Completely different wording of that question.") == fake_server.CODE
    assert ask(srv, "Another question altogether.").endswith("ANSWER: 4096")


def test_a_task_without_a_reply_and_an_unknown_prompt_get_the_default(tmp_path, serve):
    root = task_root(tmp_path, {"writing.something_else": "Say anything."})
    srv = serve(root)
    assert ask(srv, "Say anything.") == fake_server.DEFAULT_REPLY
    assert ask(srv, "A question no task asks.") == fake_server.DEFAULT_REPLY


def test_the_prompt_is_found_through_an_image_message(tmp_path, serve):
    root = task_root(tmp_path, {"coding.iso8601_duration_parser": "Describe this."})
    srv = serve(root)
    body = {"messages": [{"role": "user", "content": [
        {"type": "text", "text": "Describe this."}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,"}}]}]}
    req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as f:
        assert json.loads(f.read())["choices"][0]["message"]["content"] == fake_server.CODE


def test_health_says_ok(tmp_path, serve):
    srv = serve(task_root(tmp_path, {"writing.x": "q"}))
    with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_port}/health", timeout=10) as f:
        assert json.loads(f.read()) == {"status": "ok"}
