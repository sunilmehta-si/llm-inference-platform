"""Settings refuse what would fail later, and say which variable is wrong."""

import re
from dataclasses import fields
from pathlib import Path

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
        ("BACKEND_URL", "http://engine:80010"),
        ("BACKEND_URL", "http://engine:http"),
        ("BACKEND_URL", "http://engine:0"),
        ("BACKEND_URL", "http://[::1"),
        ("BACKEND_URL", "http://engine:8001\r"),
        ("BACKEND_URL", "http://engine:8001\n"),
        ("BACKEND_URL", " http://engine:8001"),
        ("BACKEND_URL", "http://eng\tine:8001"),
        ("BACKEND_URL", "http://the engine:8001"),
        ("BACKEND_URL", "http://10.0.0.300:8001"),
        ("BACKEND_URL", "http://\u2603.example:8001"),
        ("BACKEND_URL", "http://engine:8001?"),
        ("BACKEND_URL", "http://engine:8001/#"),
        ("MODEL_ID", " "),
        ("MODEL_ID", "test-model "),
        ("MODEL_ID", "test-model\r"),
        ("BACKEND_API_KEY", "key\n"),
        ("GATEWAY_API_KEY", KEY + "\n"),
        ("GATEWAY_API_KEY", " " + KEY),
        ("GATEWAY_API_KEY", KEY + "\u00e9"),
        ("BACKEND_API_KEY", "k\u00e9y"),
    ],
)
def test_a_bad_value_names_its_variable(monkeypatch, name, value):
    with pytest.raises(ValueError, match=name):
        from_env(monkeypatch, **{name: value})


def test_a_backend_url_with_a_password_and_no_user_has_credentials_too(monkeypatch):
    # python -m gateway check prints BACKEND_URL as it is, so a password in it must not get that far
    for url in ("http://user:secret@engine:8001", "http://:secret@engine:8001", "http://@engine"):
        with pytest.raises(ValueError, match="BACKEND_URL .* without credentials") as caught:
            from_env(monkeypatch, BACKEND_URL=url)
        assert "secret" not in str(caught.value)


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


def test_only_a_limit_that_can_be_off_may_be_zero(monkeypatch):
    assert from_env(monkeypatch, MAX_INFLIGHT_PER_KEY="0").max_inflight_per_key == 0
    with pytest.raises(ValueError, match="MAX_INFLIGHT_PER_KEY"):
        from_env(monkeypatch, MAX_INFLIGHT_PER_KEY="-1")


def test_the_example_file_sets_only_variables_the_gateway_reads():
    read = {item.metadata["env"] for item in fields(Settings)}
    lines = (Path(__file__).resolve().parents[1] / ".env.example").read_text().splitlines()
    names = {line.lstrip("# ").split("=")[0] for line in lines if re.match(r"(# )?[A-Z_]+=", line)}
    assert names and names <= read, names - read


def test_the_wait_for_a_slot_must_leave_time_to_answer(monkeypatch):
    with pytest.raises(ValueError, match="QUEUE_TIMEOUT_SECONDS"):
        from_env(monkeypatch, MAX_QUEUED="4", QUEUE_TIMEOUT_SECONDS="120")
    with pytest.raises(ValueError, match="QUEUE_TIMEOUT_SECONDS"):
        from_env(monkeypatch, MAX_QUEUED="4", REQUEST_TIMEOUT_SECONDS="3")
    fits = from_env(monkeypatch, QUEUE_TIMEOUT_SECONDS="119", REQUEST_TIMEOUT_SECONDS="120")
    assert fits.max_queued == 4
    # without a line nobody waits, so the wait may be any length
    monkeypatch.delenv("MAX_QUEUED")
    assert from_env(monkeypatch, REQUEST_TIMEOUT_SECONDS="3").queue_timeout == 119
