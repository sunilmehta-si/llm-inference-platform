"""What /metrics says after a request."""

import re
from pathlib import Path

import httpx
import pytest
from support import DONE, HELLO, PAYLOAD, STREAM, USAGE, backend, chat, metric, serve, sse

import gateway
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


def test_every_outcome_is_counted_from_zero():
    # Prometheus does not see a series go from absent to 1, so the first failure after a start was
    # in no rate() or increase(): the alert on three failures in ten minutes took four.
    outcomes = ("success", "error", "refused", "cancelled")
    with serve() as c:
        for outcome in outcomes:
            assert metric(c, f'llm_requests_total{{outcome="{outcome}"}}') == 0
        chat(c)
        assert metric(c, 'llm_requests_total{outcome="success"}') == 1
        assert c.get("/metrics").text.count("llm_requests_total{") == len(outcomes)


def test_every_reason_for_a_rejection_is_counted_from_zero():
    # As with the outcomes: a burst refused just after a start went from absent to sixty, which is
    # in no rate(), and InferenceCapacityRejections said nothing.
    code = "".join(p.read_text() for p in Path(gateway.__file__).parent.glob("*.py"))
    given = set(
        re.findall(r'rejected\.labels\("(\w+)"\)|Rejected\("(\w+)"|refuse\(\d+, "(\w+)"', code)
    )
    reasons = {name for names in given for name in names if name}
    assert {"auth", "body_size", "capacity", "tokens"} < reasons
    with serve() as c:
        for reason in reasons:
            assert metric(c, f'llm_rejected_total{{reason="{reason}"}}') == 0, reason
        assert c.get("/metrics").text.count("llm_rejected_total{") == len(reasons)


def tops(client, name):
    """The upper ends of a histogram's buckets, without +Inf."""
    found = re.findall(name + r'_bucket{le="([\d.]+)"', client.get("/metrics").text)
    return [float(end) for end in found]


def test_times_have_buckets_up_to_the_longest_they_can_be():
    # A quantile over the last bucket is shown as that bucket: under the default deadline of 120 s
    # a p95 to the first token of 100 s was 30 s on the dashboard.
    with serve() as c:
        chat(c)
        assert tops(c, "llm_ttft_seconds")[-3:] == [30, 60, 120]
        assert tops(c, "llm_request_duration_seconds")[-1] == 120
    with serve(request_timeout=300, max_queued=1, queue_timeout=90) as c:
        chat(c)
        assert tops(c, "llm_ttft_seconds")[-4:] == [60, 120, 240, 300]
        assert tops(c, "llm_request_duration_seconds")[-3:] == [120, 240, 300]
        assert tops(c, "llm_queue_seconds")[-2:] == [60, 90]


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


def fails(error):
    def handler(request):
        raise error

    return handler


@pytest.mark.parametrize(
    "reason, handler",
    [
        ("connect", fails(httpx.ConnectError("refused"))),
        ("connect", fails(httpx.ConnectTimeout("slow"))),
        ("timeout", fails(httpx.ReadTimeout("slow"))),
        ("disconnected", fails(httpx.ReadError("reset"))),
        ("status_500", lambda r: httpx.Response(500)),
        ("busy", lambda r: httpx.Response(503)),
        ("bad_response", lambda r: httpx.Response(200, text="<html>")),
        ("disconnected", lambda r: sse(HELLO, error=httpx.ReadError("reset"))),
        ("bad_response", lambda r: sse(HELLO)),
    ],
)
def test_an_error_says_what_was_wrong(reason, handler, caplog):
    caplog.set_level("INFO", logger="gateway")
    with serve(handler) as c:
        chat(c, STREAM)
        assert metric(c, f'llm_backend_errors_total{{reason="{reason}"}}') == 1
        assert metric(c, 'llm_requests_total{outcome="error"}') == 1
    assert f'"reason": "{reason}"' in caplog.text


def test_a_success_and_a_refusal_have_no_reason():
    for handler in (backend, lambda r: httpx.Response(400)):
        with serve(handler) as c:
            chat(c)
            assert "llm_backend_errors_total{" not in c.get("/metrics").text
