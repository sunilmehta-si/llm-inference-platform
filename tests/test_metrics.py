"""What /metrics says after a request."""

import pytest
from support import DONE, HELLO, PAYLOAD, STREAM, USAGE, chat, metric, serve

from gateway.protocol import StreamMonitor
from gateway.telemetry import Call, Telemetry


@pytest.mark.parametrize(
    "reason, send",
    [
        ("auth", lambda c: chat(c, headers={})),
        ("body_size", lambda c: c.post("/v1/chat/completions", content=b"x" * 65537)),
        ("invalid", lambda c: chat(c, {**PAYLOAD, "messages": []})),
        ("invalid", lambda c: chat(c, {**STREAM, "stream_options": {"other": True}})),
        ("model", lambda c: chat(c, {**PAYLOAD, "model": "other"})),
        ("output_limit", lambda c: chat(c, {**PAYLOAD, "max_tokens": 513})),
    ],
)
def test_every_rejection_is_counted_with_its_reason(reason, send):
    with serve() as c:
        assert send(c).status_code >= 400
        assert metric(c, f'llm_rejected_total{{reason="{reason}"}}') == 1


def test_the_pace_of_a_stream_leaves_out_the_wait_for_its_first_token():
    now = [0.0]
    telemetry = Telemetry()
    call, monitor = Call(telemetry, "id", "shop", "stream", clock=lambda: now[0]), StreamMonitor()
    for at, data in ((2.0, HELLO), (2.5, HELLO), (3.0, HELLO), (3.0, USAGE), (3.0, DONE)):
        now[0] = at
        monitor.feed(data)
        call.saw(monitor)
    now[0] = 9.0  # a slow end of the connection is not decoding time either
    call.completion_tokens, call.outcome = 11, "success"
    call.end()
    assert (call.ttft, call.per_token) == (2.0, 0.1)
    value = telemetry.registry.get_sample_value
    assert value("llm_time_per_output_token_seconds_sum") == 0.1


def test_one_token_or_unknown_usage_has_no_pace():
    for reported in (0, 1):
        call, monitor = Call(Telemetry(), "id", "shop", "stream"), StreamMonitor()
        monitor.feed(HELLO + DONE)
        call.saw(monitor)
        call.completion_tokens = reported
        assert call.per_token is None
