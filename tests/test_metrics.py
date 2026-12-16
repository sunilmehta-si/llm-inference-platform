"""What /metrics says after a request."""

import pytest
from support import PAYLOAD, STREAM, chat, metric, serve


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
