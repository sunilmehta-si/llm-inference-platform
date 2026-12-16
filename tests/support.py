"""Shared by the test files: settings, a deterministic backend, and a client around an app."""

import json
from contextlib import asynccontextmanager, contextmanager

import httpx
from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.config import Settings

KEY = "test-only-key-with-more-than-24-characters"
MODEL = "test-model"
HEADERS = {"Authorization": f"Bearer {KEY}"}
PAYLOAD = {"model": MODEL, "messages": [{"role": "user", "content": "hello"}]}
STREAM = {**PAYLOAD, "stream": True}
SSE = {"content-type": "text/event-stream"}


def settings(**changes):
    return Settings(**{"api_key": KEY, "model": MODEL, **changes})


def event(message) -> bytes:
    return b"data: " + json.dumps(message).encode() + b"\n\n"


ROLE = event({"choices": [{"delta": {"role": "assistant"}}]})
HELLO = event({"choices": [{"delta": {"content": "Hello"}}]})
USAGE = event({"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 2}})
DONE = b"data: [DONE]\n\n"


class Chunks(httpx.AsyncByteStream):
    """A response body that arrives in exactly these chunks, then fails if `error` is given."""

    def __init__(self, *chunks, error=None):
        self.chunks, self.error = chunks, error

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk
        if self.error:
            raise self.error


def sse(*chunks, error=None):
    return httpx.Response(200, stream=Chunks(*chunks, error=error), headers=SSE)


def backend(request):
    if request.url.path == "/v1/models":
        return httpx.Response(200, json={"data": [{"id": MODEL}]})
    if json.loads(request.content).get("stream"):
        return sse(ROLE, HELLO, USAGE, DONE)
    message = {"message": {"role": "assistant", "content": "Hello"}}
    usage = {"prompt_tokens": 7, "completion_tokens": 2}
    return httpx.Response(200, json={"choices": [message], "usage": usage})


@contextmanager
def serve(handler=backend, **changes):
    with TestClient(create_app(settings(**changes), httpx.MockTransport(handler))) as client:
        yield client


@asynccontextmanager
async def aserve(handler=backend, **changes):
    app = create_app(settings(**changes), httpx.MockTransport(handler))
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        yield client


def chat(client, body=PAYLOAD, headers=HEADERS):
    return client.post("/v1/chat/completions", json=body, headers=headers)


def metric(client, line):
    """The value of one series in /metrics, or None when it is not exported."""
    for row in client.get("/metrics").text.splitlines():
        name, _, value = row.rpartition(" ")
        if name == line:
            return float(value)
    return None
