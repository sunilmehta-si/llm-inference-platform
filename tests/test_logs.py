"""One JSON line per request, and nothing of what was said in it."""

import json

import pytest
from support import HEADERS, KEY, PAYLOAD, STREAM, chat, serve


@pytest.fixture
def lines(caplog):
    caplog.set_level("INFO", logger="gateway")
    return lambda: [json.loads(r.message) for r in caplog.records if r.name == "gateway"]


def test_a_request_leaves_one_line(lines):
    with serve() as c:
        chat(c)
        chat(c, STREAM)
    plain, stream = lines()
    assert plain == {
        "client": "default",
        "mode": "json",
        "outcome": "success",
        "seconds": plain["seconds"],
        "ttft_seconds": None,
        "prompt_tokens": 7,
        "completion_tokens": 2,
    }
    assert stream["mode"] == "stream" and 0 <= stream["ttft_seconds"] <= stream["seconds"]


def test_no_prompt_answer_key_or_user_is_logged(caplog):
    caplog.set_level("DEBUG")
    words = {"role": "user", "content": "secret plans"}
    with serve() as c:
        for body in (PAYLOAD, STREAM):
            chat(c, {**body, "messages": [words], "user": "customer-42"})
            chat(c, {**body, "messages": [words], "n": 9}, HEADERS)
    for text in ("secret plans", "Hello", KEY, "customer-42"):
        assert text not in caplog.text
