"""Failures of the backend and of the request: the status, the body, and what is counted."""

import httpx
import pytest
from support import chat, metric, serve


@pytest.mark.parametrize("body", ["[]", "3", '"text"', "null", '{"choices": 1}', '{"choices": {}}'])
def test_json_that_is_not_a_completion_is_a_502(body):
    with serve(lambda r: httpx.Response(200, text=body)) as c:
        assert chat(c).status_code == 502
        assert metric(c, 'llm_requests_total{outcome="error"}') == 1


@pytest.mark.parametrize("usage", ["null", "[]", '{"completion_tokens": "9"}', "4"])
def test_odd_usage_does_not_lose_the_answer(usage):
    body = '{"choices": [{"message": {"content": "hi"}}], "usage": ' + usage + "}"
    with serve(lambda r: httpx.Response(200, text=body)) as c:
        assert chat(c).json()["choices"][0]["message"]["content"] == "hi"
        assert metric(c, "llm_completion_tokens_total") == 0
