"""What a client sees of a stream, and what the metrics say, when the backend misbehaves."""

import asyncio
import json

import httpx
import pytest
from support import (
    DONE,
    HEADERS,
    HELLO,
    ROLE,
    STREAM,
    USAGE,
    backend,
    chat,
    event,
    metric,
    serve,
    settings,
    sse,
)

from gateway.app import create_app

DEEP = b"[" * 200_000 + b"]" * 200_000  # json.loads gives up on it with a RecursionError


@pytest.mark.parametrize(
    "data",
    [
        b"data: not json\n\n",
        b"data: [1]\n\n",
        b"data: 3\n\n",
        pytest.param(b"data: " + DEEP + b"\n\n", id="deep"),
    ],
)
def test_a_malformed_event_is_a_backend_error_not_a_client_cancel(data):
    with serve(lambda r: sse(ROLE, HELLO, data, DONE)) as c:
        text = chat(c, STREAM).text
        assert "Backend stream failed" in text
        assert metric(c, 'llm_requests_total{outcome="error"}') == 1
        assert metric(c, 'llm_requests_total{outcome="cancelled"}') == 0
        assert metric(c, "llm_inflight") == 0


@pytest.mark.parametrize(
    "message",
    [b'{"choices":null}', b'{"choices":[null]}', b'{"choices":3}', b'{"usage":[]}', b'{"usage":7}'],
)
def test_an_odd_but_harmless_event_does_not_break_the_stream(message):
    with serve(lambda r: sse(HELLO, b"data: " + message + b"\n\n", DONE)) as c:
        assert "Backend stream failed" not in chat(c, STREAM).text
        assert metric(c, 'llm_requests_total{outcome="success"}') == 1


def events(text):
    """The payload of every complete event a client would parse."""
    return [block[5:].strip() for block in text.split("\n\n") if block.startswith("data:")]


def test_an_error_event_is_not_glued_to_half_an_event():
    with serve(
        lambda r: sse(HELLO, b'data: {"choices":[{"del', error=httpx.ReadError("gone"))
    ) as c:
        got = events(chat(c, STREAM).text)
        assert json.loads(got[-2])["error"]["message"] == "Backend stream failed"
        assert got[-1] == "[DONE]"


def test_events_split_anywhere_reach_the_client_unchanged():
    body = ROLE + HELLO + USAGE + DONE
    asked = {**STREAM, "stream_options": {"include_usage": True}}
    with serve(lambda r: sse(*(body[i : i + 1] for i in range(len(body))))) as c:
        assert chat(c, asked).content == body
        assert metric(c, "llm_completion_tokens_total") == 2


@pytest.mark.parametrize("ending", [b"data: [DONE]", b"data: [DONE]\n", b"data: [DONE]\r\n\r\n"])
def test_a_last_event_without_its_blank_line_still_completes_the_stream(ending):
    with serve(lambda r: sse(HELLO, ending)) as c:
        assert events(chat(c, STREAM).text.replace("\r", ""))[-1] == "[DONE]"
        assert metric(c, 'llm_requests_total{outcome="success"}') == 1


def test_a_cut_off_json_tail_is_a_failed_stream():
    with serve(lambda r: sse(HELLO, b'data: {"choices":[{"del')) as c:
        assert "Backend stream failed" in chat(c, STREAM).text
        assert metric(c, 'llm_requests_total{outcome="error"}') == 1


def test_usage_is_sent_only_to_a_client_that_asked_for_it():
    for asked in (None, {"include_usage": False}, {"include_usage": True}):
        with serve() as c:
            text = chat(c, {**STREAM, "stream_options": asked}).text
            assert ('"usage"' in text) is bool(asked and asked["include_usage"])
            assert events(text)[-1] == "[DONE]"
            assert metric(c, "llm_completion_tokens_total") == 2  # counted either way


def test_an_event_with_both_text_and_usage_is_never_dropped():
    both = event({"choices": [{"delta": {"content": "x"}}], "usage": {"completion_tokens": 1}})
    with serve(lambda r: sse(both, DONE)) as c:
        assert '"content": "x"' in chat(c, STREAM).text


def test_a_stream_the_backend_ends_with_an_error_has_one_error_one_done_and_no_engine_text():
    failure = event({"error": {"message": "private: CUDA out of memory", "code": 500}})
    with serve(lambda r: sse(ROLE, HELLO, failure, HELLO, DONE)) as c:
        text = chat(c, STREAM).text
        got = events(text)
        assert "private" not in text and got.count("[DONE]") == 1 and got[-1] == "[DONE]"
        assert [json.loads(e).get("error", {}).get("message") for e in got[:-1]] == [
            None,
            None,
            "Backend stream failed",
        ]
        assert metric(c, 'llm_requests_total{outcome="error"}') == 1


@pytest.mark.parametrize("field", ["content", "reasoning", "reasoning_content"])
def test_the_first_token_may_be_one_of_reasoning(field):
    # vLLM renamed reasoning_content to reasoning; both are the model's first output.
    with serve(lambda r: sse(ROLE, event({"choices": [{"delta": {field: "Hm"}}]}), DONE)) as c:
        chat(c, STREAM)
        assert metric(c, "llm_ttft_seconds_count") == 1


def test_a_done_that_never_reached_the_client_is_still_sent():
    # [DONE] and a broken event in one chunk: the chunk fails, so none of it was passed on.
    with serve(lambda r: sse(HELLO, DONE + b"data: {broken\n\n")) as c:
        got = events(chat(c, STREAM).text)
        assert got[-1] == "[DONE]" and "Backend stream failed" in got[-2]


async def test_a_client_that_leaves_before_the_headers_are_out_gives_its_slot_back():
    # The generator that frees the slot had not begun then, and one that never begins never ends.
    app = create_app(settings(max_inflight=1), httpx.MockTransport(backend))
    begun = asyncio.Event()
    request = [{"type": "http.request", "body": json.dumps(STREAM).encode()}]

    async def receive():
        if request:
            return request.pop()
        await begun.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        begun.set()
        await asyncio.sleep(1)  # the connection's buffer is full

    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "path": "/v1/chat/completions",
        "query_string": b"",
        "headers": [
            (b"authorization", HEADERS["Authorization"].encode()),
            (b"content-type", b"application/json"),
        ],
    }
    async with app.router.lifespan_context(app):
        await app(scope, receive, send)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c:
            text = (await c.get("/metrics")).text
            assert "llm_inflight 0.0" in text
            assert 'llm_requests_total{outcome="cancelled"} 1.0' in text
            assert (await chat(c, STREAM)).status_code == 200
