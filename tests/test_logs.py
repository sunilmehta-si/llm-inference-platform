"""One JSON line per request, and nothing of what was said in it."""

import json
import re
from pathlib import Path

import pytest
from support import HEADERS, KEY, PAYLOAD, STREAM, backend, chat, serve

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def lines(caplog):
    caplog.set_level("INFO", logger="gateway")
    return lambda: [json.loads(r.message) for r in caplog.records if r.name == "gateway"]


def test_a_request_leaves_one_line(lines):
    with serve() as c:
        chat(c, headers={**HEADERS, "X-Request-ID": "order-7"})
        chat(c, STREAM)
    plain, stream = lines()
    assert plain == {
        "request_id": "order-7",
        "client": "default",
        "mode": "json",
        "outcome": "success",
        "seconds": plain["seconds"],
        "ttft_seconds": None,
        "prompt_tokens": 7,
        "completion_tokens": 2,
    }
    assert stream["mode"] == "stream" and 0 <= stream["ttft_seconds"] <= stream["seconds"]


def test_a_request_that_was_not_admitted_leaves_none_as_the_documents_say(lines):
    with serve(requests_per_minute=1) as c:
        codes = [chat(c, headers=h).status_code for h in ({}, HEADERS, HEADERS)]
    assert codes == [401, 200, 429] and len(lines()) == 1
    for name in ("README.md", "docs/architecture.md"):
        text = " ".join((ROOT / name).read_text().split())
        assert "one JSON line per admitted request" in text, name


def test_no_prompt_answer_key_or_user_is_logged(caplog):
    caplog.set_level("DEBUG")
    words = {"role": "user", "content": "secret plans"}
    with serve() as c:
        for body in (PAYLOAD, STREAM):
            chat(c, {**body, "messages": [words], "user": "customer-42"})
            chat(c, {**body, "messages": [words], "n": 9}, HEADERS)
    for text in ("secret plans", "Hello", KEY, "customer-42"):
        assert text not in caplog.text


@pytest.mark.parametrize("given", ["order-7", None, "", "a b", "x" * 65, "a\tb"])
def test_a_request_id_goes_through_the_whole_path(given, lines):
    seen = []

    def spy(request):
        seen.append(request.headers["x-request-id"])
        return backend(request)

    with serve(spy) as c:
        response = chat(c, headers={**HEADERS, **({"X-Request-ID": given} if given else {})})
        name = response.headers["x-request-id"]
        assert (name == given) if given == "order-7" else re.fullmatch("[0-9a-f]{32}", name)
        assert seen == [name] and lines()[0]["request_id"] == name


def test_refusals_have_an_id_too():
    with serve() as c:
        big = c.post("/v1/chat/completions", content=b"x" * 65537)
        for response in (chat(c, headers={}), c.get("/nothing"), big):
            assert response.status_code >= 400 and response.headers["x-request-id"]
