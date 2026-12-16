"""What a chat request may contain, and exactly what reaches the model server."""

import json

from support import PAYLOAD, backend, chat, serve


def sent(body, **changes):
    """The status, and the JSON the backend received (None when nothing was sent)."""
    seen = []

    def spy(request):
        seen.append(json.loads(request.content))
        return backend(request)

    with serve(spy, **changes) as c:
        return chat(c, body).status_code, (seen or [None])[0]


def test_the_default_output_limit_never_exceeds_the_configured_one():
    assert sent(PAYLOAD, max_output_tokens=64)[1]["max_tokens"] == 64
    assert sent(PAYLOAD, max_output_tokens=4096)[1]["max_tokens"] == 128


def test_max_completion_tokens_is_the_newer_name_for_max_tokens():
    status, body = sent({**PAYLOAD, "max_completion_tokens": 50})
    assert (status, body["max_tokens"]) == (200, 50)
    assert "max_completion_tokens" not in body
    assert sent({**PAYLOAD, "max_completion_tokens": 513}) == (400, None)
    both = {**PAYLOAD, "max_tokens": 10, "max_completion_tokens": 50}
    assert sent(both) == (422, None)
    assert sent({**both, "max_tokens": 50})[0] == 200
