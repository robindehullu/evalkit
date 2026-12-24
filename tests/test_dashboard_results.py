"""The Results tab's API: what evalkit/results.py gives, with HTTP status codes for what it does not know."""
import sqlite3

import pytest

from evalkit import results
from test_dashboard_http import client, dash  # noqa: F401  (fixtures)


def test_the_routes_serve_what_results_gives(client, dash):
    with dash.reading() as c:
        want = results.tree(c, dash.ROOT, "alpha"), results.task(c, dash.ROOT, "core", "math.add", "alpha")
    assert client.get("/api/results?config=alpha") == (200, want[0])
    assert client.get("/api/results/task?suite=core&task=math.add&config=alpha") == (200, want[1])
    status, a = client.get("/api/results/answer?id=14")
    assert status == 200 and a["sample_id"] == 14 and a["question"]["version"] == 1


def test_a_config_is_optional(client):
    assert client.get("/api/results")[1]["config"] is None
    assert client.get("/api/results/task?suite=core&task=math.add")[1]["reps"] == []


@pytest.mark.parametrize("path, status", [
    ("/api/results?config=nope", 404), ("/api/results/task?suite=nope&task=math.add", 404),
    ("/api/results/task?suite=core&task=nope", 404), ("/api/results/task?suite=core&task=math.add&config=nope", 404),
    ("/api/results/task?suite=core", 400), ("/api/results/task?task=math.add", 400),
    ("/api/results/answer?id=999", 404), ("/api/results/answer?id=x", 400), ("/api/results/answer", 400)])
def test_what_it_does_not_know(client, path, status):
    got, body = client.get(path)
    assert got == status and body["error"]


def test_an_answer_with_html_is_plain_data(client, dash):
    html = "<script>alert(1)</script>"
    with sqlite3.connect(dash.DB) as c:
        c.execute("UPDATE sample SET content = ? WHERE id = 5", (html,))
    status, body, ctype = client.call("GET", "/api/results/answer?id=5")
    assert status == 200 and ctype.startswith("application/json") and body["content"] == html


def test_the_page_has_the_tab(client):
    assert 'data-k="results"' in client.get("/")[1]
    assert client.call("GET", "/static/results.js")[2].startswith("text/javascript")
