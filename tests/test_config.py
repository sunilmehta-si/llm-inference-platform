"""Settings refuse what would fail later, and say which variable is wrong."""

import pytest
from support import KEY, settings

from gateway.config import Settings


def from_env(monkeypatch, **env):
    monkeypatch.setenv("GATEWAY_API_KEY", KEY)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return Settings.from_env()


@pytest.mark.parametrize(
    "name, value",
    [
        ("MAX_INFLIGHT", "four"),
        ("MAX_INFLIGHT", "2.5"),
        ("MAX_INFLIGHT", "0"),
        ("REQUESTS_PER_MINUTE", "-1"),
        ("REQUEST_TIMEOUT_SECONDS", "nan"),
        ("REQUEST_TIMEOUT_SECONDS", "inf"),
        ("MAX_OUTPUT_TOKENS", ""),
        ("BACKEND_URL", "engine:8001"),
        ("MODEL_ID", " "),
    ],
)
def test_a_bad_value_names_its_variable(monkeypatch, name, value):
    with pytest.raises(ValueError, match=name):
        from_env(monkeypatch, **{name: value})


def test_every_variable_reaches_its_setting(monkeypatch):
    got = from_env(
        monkeypatch,
        BACKEND_URL="http://engine:8001/",
        MODEL_ID="m",
        MAX_INFLIGHT="2",
        REQUESTS_PER_MINUTE="3",
        REQUEST_TIMEOUT_SECONDS="4.5",
        MAX_BODY_BYTES="5",
        MAX_OUTPUT_TOKENS="6",
    )
    assert got == settings(
        backend_url="http://engine:8001",
        model="m",
        max_inflight=2,
        requests_per_minute=3,
        request_timeout=4.5,
        max_body_bytes=5,
        max_output_tokens=6,
    )
