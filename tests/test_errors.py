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


@pytest.mark.parametrize("status", [400, 404, 413, 422])
def test_a_request_the_backend_refuses_is_the_clients_error(status):
    with serve(lambda r: httpx.Response(status, text="private: maximum context is 4096")) as c:
        response = chat(c)
        assert response.status_code == 400
        assert "context" in response.text and "private" not in response.text
        assert metric(c, 'llm_requests_total{outcome="refused"}') == 1
        assert metric(c, 'llm_requests_total{outcome="error"}') is None
        assert metric(c, "llm_inflight") == 0


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize("header, expected", [(None, "1"), ("7", "7"), ("soon", "1"), ("-3", "1")])
def test_a_busy_backend_is_a_503_to_retry(status, header, expected):
    headers = {"retry-after": header} if header else {}
    with serve(lambda r: httpx.Response(status, headers=headers)) as c:
        response = chat(c)
        assert (response.status_code, response.headers["retry-after"]) == (503, expected)
        assert metric(c, 'llm_requests_total{outcome="error"}') == 1


@pytest.mark.parametrize("status", [401, 403, 500, 502])
def test_a_broken_backend_is_a_502(status):
    with serve(lambda r: httpx.Response(status, text="private backend information")) as c:
        response = chat(c)
        assert response.status_code == 502 and "private" not in response.text
