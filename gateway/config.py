import math
import os
from dataclasses import dataclass, field, fields
from urllib.parse import urlparse

import httpx


def sendable(key: str) -> bool:
    """A key a client can put in an Authorization header as it is: one with a space around it, or
    outside printable ASCII, never matches what arrives."""
    return key.isascii() and key.isprintable() and key == key.strip()


def env(name: str, default=None, secret=False):
    """A setting read from the environment variable `name`; its type comes from the annotation.

    A number must be positive, unless its default is 0, which then means no such limit.
    """
    return field(default=default, metadata={"env": name, "secret": secret}, repr=not secret)


@dataclass(frozen=True)
class Settings:
    api_key: str = env("GATEWAY_API_KEY", "", secret=True)
    api_keys_file: str = env("API_KEYS_FILE", "")
    backend_url: str = env("BACKEND_URL", "http://127.0.0.1:8001")
    backend_api_key: str = env("BACKEND_API_KEY", "", secret=True)
    model: str = env("MODEL_ID", "mlx-community/Qwen2.5-7B-Instruct-4bit")
    max_inflight: int = env("MAX_INFLIGHT", 4)
    max_inflight_per_key: int = env("MAX_INFLIGHT_PER_KEY", 0)
    max_queued: int = env("MAX_QUEUED", 0)
    queue_timeout: float = env("QUEUE_TIMEOUT_SECONDS", 5)
    requests_per_minute: int = env("REQUESTS_PER_MINUTE", 60)
    tokens_per_minute: int = env("TOKENS_PER_MINUTE", 0)
    request_timeout: float = env("REQUEST_TIMEOUT_SECONDS", 120)
    max_body_bytes: int = env("MAX_BODY_BYTES", 65536)
    body_timeout: float = env("BODY_TIMEOUT_SECONDS", 10)
    max_output_tokens: int = env("MAX_OUTPUT_TOKENS", 512)

    def __post_init__(self):
        if not self.api_key and not self.api_keys_file:
            raise ValueError("Set GATEWAY_API_KEY or API_KEYS_FILE")
        if self.api_key and (len(self.api_key) < 24 or self.api_key.startswith("replace-with-")):
            raise ValueError("GATEWAY_API_KEY must contain at least 24 characters")
        if self.api_key and not sendable(self.api_key):
            # A Secret made from a file often ends in a newline; clients send the key without it.
            raise ValueError("GATEWAY_API_KEY must be printable ASCII with no space around it")
        if any(letter.isspace() or not letter.isprintable() for letter in self.backend_url):
            # urlparse drops a tab or a line ending and a space in front; the HTTP client does not,
            # and failed with a traceback at the start, or at every request.
            raise ValueError("BACKEND_URL must have no space, tab or line ending in it")
        try:
            url = urlparse(self.backend_url)
            port = url.port  # read only when asked for: a bad port fails here, not at a request
            httpx.URL(self.backend_url)  # the client's own reading, stricter on the host
        except (ValueError, httpx.InvalidURL) as error:
            raise ValueError(f"BACKEND_URL is not a URL: {error}") from None
        # The "@" and not url.username, which is empty for http://:password@host.
        if url.scheme not in {"http", "https"} or not url.hostname or "@" in url.netloc:
            raise ValueError("BACKEND_URL must be an HTTP(S) URL without credentials")
        if port == 0:
            raise ValueError("BACKEND_URL must name a port from 1 to 65535, or none")
        # Not url.query and url.fragment, which are empty for a ? or # with nothing after it; the
        # client keeps it, and asked for /?/v1/models.
        if url.path not in {"", "/"} or "?" in self.backend_url or "#" in self.backend_url:
            raise ValueError("BACKEND_URL must be an origin without a path, query, or fragment")
        if not sendable(self.backend_api_key):
            raise ValueError("BACKEND_API_KEY must be printable ASCII with no space around it")
        if not self.model.strip():
            raise ValueError("MODEL_ID must name the model the backend serves")
        if self.model != self.model.strip():
            # Compared as it is with the engine's model list and with every request's model.
            raise ValueError("MODEL_ID must have no space around it")
        for item in fields(self):
            value = getattr(self, item.name)
            if item.type not in (int, float) or (value == 0 and item.default == 0):
                continue
            if not (math.isfinite(value) and value > 0):
                raise ValueError(f"{item.metadata['env']} must be a positive number, got {value}")
        if self.max_queued and self.queue_timeout >= self.request_timeout:
            # The wait counts towards the deadline: a request that waited it out had no time left.
            raise ValueError(
                "QUEUE_TIMEOUT_SECONDS must be shorter than REQUEST_TIMEOUT_SECONDS, "
                "which counts the wait for a slot"
            )

    @classmethod
    def from_env(cls):
        values = {}
        for item in fields(cls):
            name = item.metadata["env"]
            if name not in os.environ:
                continue
            try:
                values[item.name] = item.type(os.environ[name])
            except ValueError:
                kind = "a whole number" if item.type is int else "a number"
                raise ValueError(f"{name} must be {kind}, got {os.environ[name]!r}") from None
        if "backend_url" in values:
            values["backend_url"] = values["backend_url"].rstrip("/")
        return cls(**values)
