"""Failures of the backend and of the request: the status, the body, and what is counted."""

import json

import httpx
import pytest
from support import HEADERS, PAYLOAD, chat, metric, serve


@pytest.mark.parametrize("body", ["[]", "3", '"text"', "null", '{"choices": 1}', '{"choices": {}}'])
def test_json_that_is_not_a_completion_is_a_502(body):
    with serve(lambda r: httpx.Response(200, text=body)) as c:
        assert chat(c).status_code == 502
        assert metric(c, 'llm_requests_total{outcome="error"}') == 1


def test_json_nested_too_deep_to_read_is_a_502_and_not_ready():
    # A RecursionError, which is no ValueError: both were a plain-text 500 of the web server.
    with serve(lambda r: httpx.Response(200, text='{"data": ' + "[" * 200_000)) as c:
        response = chat(c)
        assert (response.status_code, response.json()["error"]["code"]) == (
            502,
            "model_server_error",
        )
        assert metric(c, 'llm_backend_errors_total{reason="bad_response"}') == 1
        ready = c.get("/readyz")
        assert (ready.status_code, ready.json()) == (503, {"status": "backend_unavailable"})


@pytest.mark.parametrize(
    "usage",
    ["null", "[]", '{"completion_tokens": "9"}', "4", '{"completion_tokens": 1' + "0" * 400 + "}"],
)
def test_odd_usage_does_not_lose_the_answer(usage):
    body = '{"choices": [{"message": {"content": "hi"}}], "usage": ' + usage + "}"
    with serve(lambda r: httpx.Response(200, text=body)) as c:
        assert chat(c).json()["choices"][0]["message"]["content"] == "hi"
        assert metric(c, "llm_completion_tokens_total") == 0


@pytest.mark.parametrize("status", [400, 413, 422])
def test_a_request_the_backend_refuses_is_the_clients_error(status):
    with serve(lambda r: httpx.Response(status, text="private: maximum context is 4096")) as c:
        response = chat(c)
        assert response.status_code == 400
        assert "context" in response.text and "private" not in response.text
        assert metric(c, 'llm_requests_total{outcome="refused"}') == 1
        assert metric(c, 'llm_requests_total{outcome="error"}') == 0
        assert metric(c, "llm_inflight") == 0


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize("header, expected", [(None, "1"), ("7", "7"), ("soon", "1"), ("-3", "1")])
def test_a_busy_backend_is_a_503_to_retry(status, header, expected):
    headers = {"retry-after": header} if header else {}
    with serve(lambda r: httpx.Response(status, headers=headers)) as c:
        response = chat(c)
        assert (response.status_code, response.headers["retry-after"]) == (503, expected)
        assert metric(c, 'llm_requests_total{outcome="error"}') == 1


@pytest.mark.parametrize("status", [401, 403, 404, 500, 502])
def test_a_broken_backend_is_a_502(status):
    with serve(lambda r: httpx.Response(status, text="private backend information")) as c:
        response = chat(c)
        assert response.status_code == 502 and "private" not in response.text
        assert metric(c, f'llm_backend_errors_total{{reason="status_{status}"}}') == 1


def test_a_model_the_engine_does_not_serve_is_the_gateways_fault_not_the_clients():
    # vLLM's answer when MODEL_ID is not the name it serves the model under
    missing = {"error": {"message": "The model `test-model` does not exist.", "code": 404}}
    with serve(lambda r: httpx.Response(404, json=missing)) as c:
        response = chat(c)
        assert response.status_code == 502 and "context" not in response.text
        assert metric(c, 'llm_requests_total{outcome="error"}') == 1


@pytest.mark.parametrize(
    "status, code, send",
    [
        (401, "invalid_api_key", lambda c: chat(c, headers={})),
        (404, "model_not_found", lambda c: chat(c, {**PAYLOAD, "model": "other"})),
        (400, "max_tokens_too_high", lambda c: chat(c, {**PAYLOAD, "max_tokens": 513})),
        (422, "invalid_request", lambda c: chat(c, {**PAYLOAD, "messages": []})),
        (413, "body_size", lambda c: c.post("/v1/chat/completions", content=b"x" * 65537)),
        (404, "not_found", lambda c: c.get("/v1/nothing")),
        (405, "method_not_allowed", lambda c: c.get("/v1/chat/completions")),
    ],
)
def test_every_error_has_the_openai_shape(status, code, send):
    with serve() as c:
        response = send(c)
        error = response.json()["error"]
        assert (response.status_code, error["code"]) == (status, code)
        assert error["type"] == "invalid_request_error"
        assert isinstance(error["message"], str) and "param" in error


def test_a_validation_error_names_the_field_and_never_repeats_the_prompt():
    with serve() as c:
        body = {**PAYLOAD, "messages": [{"role": "robot", "content": "secret plans"}]}
        response = chat(c, body)
        assert response.json()["error"]["param"] == "messages.0.role"
        assert "secret plans" not in response.text and "robot" not in response.text


@pytest.mark.parametrize(
    "stop, where, problem",
    [
        (["a", "b", "c", "d", "e"], "stop", "at most 4 items"),
        ([], "stop", "at least 1 item"),
        (["END", ""], "stop.1", "at least 1 character"),
        (["x" * 257], "stop.0", "at most 256 characters"),
        (["END", 5], "stop.1", "valid string"),
        ("x" * 257, "stop", "at most 256 characters"),
        (5, "stop", "valid string"),
        ({"words": "END"}, "stop", "valid string"),
    ],
)
def test_a_bad_stop_is_told_what_is_wrong_with_it_in_either_form(stop, where, problem):
    # A list was told "stop.constrained-str: Input should be a valid string", whatever was wrong.
    with serve() as c:
        error = chat(c, {**PAYLOAD, "stop": stop}).json()["error"]
        assert error["param"] == where and error["message"].startswith(f"{where}: ")
        assert problem in error["message"]


# The last three are what json.loads gives up on in its own way: text that is not UTF-8 (here
# Latin-1), brackets nested deeper than Python follows them, and a number of more than 4,300 digits.
@pytest.mark.parametrize(
    "raw",
    [
        b"{bad",
        b'{"model": "x",}',
        b'{"model": "caf\xe9"}',
        pytest.param(b"[" * 60000, id="deep"),
        pytest.param(b'{"seed": ' + b"9" * 5000 + b"}", id="long number"),
    ],
)
def test_a_body_that_is_not_json_is_named_as_such(raw):
    with serve() as c:
        headers = {**HEADERS, "content-type": "application/json"}
        response = c.post("/v1/chat/completions", content=raw, headers=headers)
        error = response.json()["error"]
        assert (response.status_code, error["code"], error["param"]) == (
            422,
            "invalid_json",
            "body",
        )
        assert metric(c, 'llm_rejected_total{reason="invalid"}') == 1


def test_a_caller_without_the_key_is_refused_before_its_json_is_judged():
    # FastAPI reads the body as JSON before it asks for the key: a caller with no key, or a wrong
    # one, got the 422 of a known client and was counted as invalid, not as auth.
    with serve() as c:
        for headers in ({}, {"authorization": "Bearer wrong"}):
            headers = {**headers, "content-type": "application/json"}
            response = c.post("/v1/chat/completions", content=b"{bad", headers=headers)
            assert (response.status_code, response.json()["error"]["code"]) == (
                401,
                "invalid_api_key",
            )
            assert response.headers["www-authenticate"] == "Bearer"
        assert metric(c, 'llm_rejected_total{reason="auth"}') == 2
        assert metric(c, 'llm_rejected_total{reason="invalid"}') in (None, 0)


@pytest.mark.parametrize("kind", ["application/x-www-form-urlencoded", "text/plain"])
def test_json_sent_as_another_type_is_told_which_header_is_missing(kind):
    # curl -d without -H 'Content-Type: application/json' says it is sending a form. The answer was
    # "body: Input should be a valid dictionary or object", about a body that is one.
    with serve() as c:
        headers = {**HEADERS, "content-type": kind}
        response = c.post("/v1/chat/completions", content=json.dumps(PAYLOAD), headers=headers)
        error = response.json()["error"]
        assert (response.status_code, error["code"], error["param"]) == (
            422,
            "invalid_request",
            "body",
        )
        assert "Content-Type: application/json" in error["message"]
        assert "dictionary" not in error["message"]
        assert metric(c, 'llm_rejected_total{reason="invalid"}') == 1
