"""What a chat request may contain, and exactly what reaches the model server."""

import json

import pytest
from support import HEADERS, MODEL, PAYLOAD, backend, chat, serve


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


SAMPLING = {
    "top_p": 0.9,
    "stop": ["\n\n", "END"],
    "seed": 7,
    "presence_penalty": 0.5,
    "frequency_penalty": -0.5,
    "response_format": {"type": "json_object"},
}


def test_sampling_fields_reach_the_model_server_unchanged():
    status, body = sent({**PAYLOAD, **SAMPLING})
    assert status == 200
    assert {name: body[name] for name in SAMPLING} == SAMPLING
    assert sent({**PAYLOAD, "stop": "END"})[1]["stop"] == "END"
    assert not set(SAMPLING) & set(sent(PAYLOAD)[1])  # nothing invented when left out


@pytest.mark.parametrize(
    "field",
    [
        {"top_p": 0},
        {"top_p": 1.1},
        {"stop": []},
        {"stop": ["a", "b", "c", "d", "e"]},
        {"stop": ""},
        {"stop": "x" * 257},
        {"seed": 2**63},
        {"presence_penalty": 2.1},
        {"frequency_penalty": -2.1},
        {"response_format": {"type": "json_schema"}},
        {"response_format": {"type": "json_object", "extra": 1}},
        {"n": 2},
    ],
)
def test_out_of_range_values_are_refused_before_the_model_server(field):
    assert sent({**PAYLOAD, **field}) == (422, None)


def test_n_of_one_and_user_are_accepted_and_kept_here():
    status, body = sent({**PAYLOAD, "n": 1, "user": "customer-42"})
    assert status == 200
    assert "customer-42" not in json.dumps(body) and "n" not in body


def test_stream_options_without_stream_is_refused_here_with_the_reason():
    with serve() as c:
        response = chat(c, {**PAYLOAD, "stream_options": {"include_usage": True}})
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "stream_options_without_stream"
    assert sent({**PAYLOAD, "stream_options": {"include_usage": True}})[1] is None
    assert sent({**PAYLOAD, "stream": True, "stream_options": {"include_usage": False}})[0] == 200


def test_the_model_list_has_every_field_of_an_openai_model():
    with serve() as c:
        listed = c.get("/v1/models", headers=HEADERS).json()
    assert listed["object"] == "list"
    (model,) = listed["data"]
    assert set(model) == {"id", "object", "created", "owned_by"}
    assert (model["id"], model["object"]) == (MODEL, "model")
    assert isinstance(model["created"], int) and model["created"] > 1_700_000_000
    assert isinstance(model["owned_by"], str) and model["owned_by"]


def test_every_optional_field_may_be_null_as_in_openai_s_api():
    # temperature and stream alone were refused with a 422; clients send null for "not set".
    optional = {"max_tokens": 9, "temperature": 1, "stream": True, "n": 1, "user": "a", **SAMPLING}
    plain = sent(PAYLOAD)
    assert plain[0] == 200
    for name in (*optional, "max_completion_tokens", "stream_options"):
        assert sent({**PAYLOAD, name: None}) == plain, name
    for name in ("model", "messages"):
        assert sent({**PAYLOAD, name: None}) == (422, None), name
