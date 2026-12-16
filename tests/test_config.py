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
        ("MODEL_ID", " "),
        ("BACKEND_API_KEY", "key\n"),
        ("BACKEND_API_KEY", "k\u00e9y"),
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


def test_only_a_limit_that_can_be_off_may_be_zero(monkeypatch):
    assert from_env(monkeypatch, MAX_INFLIGHT_PER_KEY="0").max_inflight_per_key == 0
    with pytest.raises(ValueError, match="MAX_INFLIGHT_PER_KEY"):
        from_env(monkeypatch, MAX_INFLIGHT_PER_KEY="-1")


def test_the_example_file_sets_only_variables_the_gateway_reads():
    read = {item.metadata["env"] for item in fields(Settings)}
    lines = (Path(__file__).resolve().parents[1] / ".env.example").read_text().splitlines()
    names = {line.lstrip("# ").split("=")[0] for line in lines if re.match(r"(# )?[A-Z_]+=", line)}
    assert names and names <= read, names - read
