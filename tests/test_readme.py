"""The README's configuration table is the gateway's configuration."""

import re
from dataclasses import fields
from pathlib import Path

from gateway.config import Settings

README = (Path(__file__).resolve().parents[1] / "README.md").read_text()


def test_the_table_has_every_setting_with_its_default():
    rows = dict(re.findall(r"^\| `([A-Z_]+)` \|(?: `([^`]+)`)? \|", README, re.M))
    defaults = {item.metadata["env"]: item.default for item in fields(Settings)}
    assert rows == {name: str(value) for name, value in defaults.items()}


def test_the_listening_address_is_documented_with_its_defaults(monkeypatch):
    from gateway.__main__ import address

    monkeypatch.delenv("GATEWAY_HOST", raising=False)
    monkeypatch.delenv("GATEWAY_PORT", raising=False)
    host, port = address()
    assert f"`GATEWAY_HOST` (`{host}`" in README and f"`GATEWAY_PORT` (`{port}`)" in README
    image = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    assert "ENV GATEWAY_HOST=0.0.0.0" in image and "`0.0.0.0` in the image" in README


def test_each_badge_is_there_once():
    badges = re.findall(r"^\[!\[.*$", README, re.M)
    assert len({badge.lower() for badge in badges}) == len(badges)
