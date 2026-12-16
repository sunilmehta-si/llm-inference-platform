"""What a client sees of a stream, and what the metrics say, when the backend misbehaves."""

import pytest
from support import DONE, HELLO, ROLE, STREAM, chat, metric, serve, sse


@pytest.mark.parametrize("data", [b"data: not json\n\n", b"data: [1]\n\n", b"data: 3\n\n"])
def test_a_malformed_event_is_a_backend_error_not_a_client_cancel(data):
    with serve(lambda r: sse(ROLE, HELLO, data, DONE)) as c:
        text = chat(c, STREAM).text
        assert "Backend stream failed" in text
        assert metric(c, 'llm_requests_total{outcome="error"}') == 1
        assert metric(c, 'llm_requests_total{outcome="cancelled"}') is None
        assert metric(c, "llm_inflight") == 0


@pytest.mark.parametrize(
    "message",
    [b'{"choices":null}', b'{"choices":[null]}', b'{"choices":3}', b'{"usage":[]}', b'{"usage":7}'],
)
def test_an_odd_but_harmless_event_does_not_break_the_stream(message):
    with serve(lambda r: sse(HELLO, b"data: " + message + b"\n\n", DONE)) as c:
        assert "Backend stream failed" not in chat(c, STREAM).text
        assert metric(c, 'llm_requests_total{outcome="success"}') == 1
