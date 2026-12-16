import asyncio
import json
import logging
import math
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

import httpx
from fastapi import Depends, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from pydantic import BaseModel, ConfigDict, Field, model_validator

from gateway.config import Settings
from gateway.errors import HANDLERS, ApiError, invalid_request
from gateway.errors import body as error_body
from gateway.protocol import StreamMonitor, as_dict, as_list, reported

logger = logging.getLogger("gateway")

# The backend's answers that are about the request or the moment, not about a fault. Its 401 and 403
# are not here: the client's key was accepted, so they mean the gateway is set up wrong.
STREAM_FAILED = (
    b"data: "
    + json.dumps(error_body(502, "model_server_error", "Backend stream failed")).encode()
    + b"\n\n"
)
REFUSED = {400, 404, 413, 422}
BUSY = {429, 503}
DEFAULT_MAX_TOKENS = 128


def retry_after(upstream: httpx.Response) -> str:
    value = upstream.headers.get("retry-after", "")
    return value if value.isascii() and value.isdigit() else "1"


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str = Field(pattern="^(system|user|assistant)$")
    content: str = Field(min_length=1, max_length=32000)


StopText = Annotated[str, Field(min_length=1, max_length=256)]


class ResponseFormat(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["text", "json_object"]


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str
    messages: list[Message] = Field(min_length=1, max_length=64)
    max_tokens: int | None = Field(default=None, ge=1)
    max_completion_tokens: int | None = Field(default=None, ge=1)
    temperature: float = Field(default=0.2, ge=0, le=2)
    top_p: float | None = Field(default=None, gt=0, le=1)
    stop: StopText | Annotated[list[StopText], Field(min_length=1, max_length=4)] | None = None
    seed: int | None = Field(default=None, ge=-(2**63), lt=2**63)
    presence_penalty: float | None = Field(default=None, ge=-2, le=2)
    frequency_penalty: float | None = Field(default=None, ge=-2, le=2)
    response_format: ResponseFormat | None = None
    # SDKs send these; one answer is all the gateway gives, and who the user is stays here.
    n: Literal[1] | None = Field(default=None, exclude=True)
    user: str | None = Field(default=None, max_length=256, exclude=True)
    stream: bool = False
    stream_options: dict[str, bool] | None = None

    @model_validator(mode="after")
    def one_output_limit(self):
        """OpenAI renamed max_tokens; the model server gets the old name, which all of them know."""
        new, old = self.max_completion_tokens, self.max_tokens
        if new is not None:
            if old is not None and old != new:
                raise ValueError("max_tokens and max_completion_tokens differ")
            self.max_tokens, self.max_completion_tokens = new, None
        return self


class BodyLimit:
    """Enforce body size for both Content-Length and chunked requests."""

    def __init__(self, app, limit, on_reject):
        self.app, self.limit, self.on_reject = app, limit, on_reject

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        body = bytearray()
        while True:
            event = await receive()
            if event["type"] == "http.disconnect":
                return
            body.extend(event.get("body", b""))
            if len(body) > self.limit:
                self.on_reject()
                response = JSONResponse(
                    error_body(413, "body_too_large", f"The body is over {self.limit} bytes"), 413
                )
                return await response(scope, receive, send)
            if not event.get("more_body", False):
                break
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


class ClientGone(Exception):
    """The client closed its connection before there was anything to send it."""


async def unless_client_leaves(request: Request, work):
    """Await `work`, or cancel it and raise ClientGone as soon as the client hangs up."""

    async def hang_up():
        while (await request.receive())["type"] != "http.disconnect":
            pass

    working, gone = asyncio.ensure_future(work), asyncio.ensure_future(hang_up())
    try:
        await asyncio.wait({working, gone}, return_when=asyncio.FIRST_COMPLETED)
        if not working.done():
            raise ClientGone
        return working.result()
    finally:
        working.cancel()
        gone.cancel()
        await asyncio.gather(working, gone, return_exceptions=True)


def create_app(settings: Settings | None = None, transport=None):
    settings = settings or Settings.from_env()
    registry = CollectorRegistry()
    requests = Counter("llm_requests_total", "Completed requests", ["outcome"], registry=registry)
    rejected = Counter("llm_rejected_total", "Rejected requests", ["reason"], registry=registry)
    inflight = Gauge("llm_inflight", "Active upstream requests", registry=registry)
    latency = Histogram(
        "llm_request_duration_seconds",
        "Request duration",
        ["mode"],
        buckets=(0.1, 0.5, 1, 2, 5, 10, 30, 60, 120),
        registry=registry,
    )
    ttft = Histogram(
        "llm_ttft_seconds",
        "Time to first content in a stream",
        buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30),
        registry=registry,
    )
    tokens = Counter("llm_completion_tokens_total", "Backend-reported tokens", registry=registry)
    active = 0
    bucket_tokens = float(settings.requests_per_minute)
    bucket_updated = time.monotonic()
    lock = asyncio.Lock()

    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(
            base_url=settings.backend_url,
            transport=transport,
            timeout=httpx.Timeout(settings.request_timeout, connect=5),
            limits=httpx.Limits(max_connections=settings.max_inflight + 2),
            trust_env=False,
        ) as client:
            app.state.client = client
            yield

    app = FastAPI(
        title="LLM Inference Platform",
        version="0.2.0",
        lifespan=lifespan,
        exception_handlers=HANDLERS,
    )
    app.add_middleware(
        BodyLimit, limit=settings.max_body_bytes, on_reject=rejected.labels("body_size").inc
    )

    @app.exception_handler(RequestValidationError)
    async def count_invalid(request: Request, error: RequestValidationError):
        rejected.labels("invalid").inc()
        return await invalid_request(request, error)

    app.state.settings = settings
    static = Path(__file__).parent / "static"
    app.mount("/assets", StaticFiles(directory=static), name="assets")

    @app.get("/", include_in_schema=False)
    async def interface():
        policy = (
            "default-src 'self'; style-src 'self'; script-src 'self'; "
            "connect-src 'self'; img-src 'self' data:; "
            "frame-ancestors 'none'; base-uri 'none'"
        )
        return FileResponse(
            static / "index.html",
            headers={
                "Content-Security-Policy": policy,
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get("/ui/config", include_in_schema=False)
    async def ui_config():
        return {"model": settings.model, "max_output_tokens": settings.max_output_tokens}

    async def authorize(authorization: str | None = Header(default=None)):
        supplied = (authorization or "").removeprefix("Bearer ")
        if (
            not authorization
            or not authorization.startswith("Bearer ")
            or not secrets.compare_digest(
                supplied.encode(),
                settings.api_key.encode(),
            )
        ):
            rejected.labels("auth").inc()
            raise ApiError(
                401, "invalid_api_key", "Invalid bearer token", {"WWW-Authenticate": "Bearer"}
            )

    async def admit():
        nonlocal active, bucket_tokens, bucket_updated
        async with lock:
            now = time.monotonic()
            bucket_tokens = min(
                settings.requests_per_minute,
                bucket_tokens + (now - bucket_updated) * settings.requests_per_minute / 60,
            )
            bucket_updated = now
            if active >= settings.max_inflight:
                rejected.labels("capacity").inc()
                raise ApiError(429, "capacity", "Inference capacity reached", {"Retry-After": "1"})
            if bucket_tokens < 1:
                rejected.labels("rate").inc()
                retry = math.ceil((1 - bucket_tokens) * 60 / settings.requests_per_minute)
                raise ApiError(
                    429, "rate_limited", "Rate limit reached", {"Retry-After": str(retry)}
                )
            bucket_tokens -= 1
            active += 1
            inflight.inc()

    async def release():
        nonlocal active
        async with lock:
            active -= 1
            inflight.dec()

    @app.get("/healthz")
    async def health():
        return {"status": "ok"}

    @app.get("/readyz")
    async def ready(request: Request):
        try:
            response = await request.app.state.client.get("/v1/models", timeout=5)
            response.raise_for_status()
            models = response.json().get("data", [])
            if not any(model.get("id") == settings.model for model in models):
                return JSONResponse({"status": "model_unavailable"}, status_code=503)
            return {"status": "ready", "model": settings.model}
        except (httpx.HTTPError, ValueError):
            return JSONResponse({"status": "backend_unavailable"}, status_code=503)

    @app.get("/metrics", include_in_schema=False)
    async def metrics():
        return Response(generate_latest(registry), media_type="text/plain; version=0.0.4")

    @app.get("/v1/models", dependencies=[Depends(authorize)])
    async def models():
        return {"object": "list", "data": [{"id": settings.model, "object": "model"}]}

    @app.post("/v1/chat/completions", dependencies=[Depends(authorize)])
    async def chat(body: ChatRequest, request: Request):
        if body.model != settings.model:
            rejected.labels("model").inc()
            raise ApiError(404, "model_not_found", "Model is not configured")
        max_tokens = body.max_tokens or min(DEFAULT_MAX_TOKENS, settings.max_output_tokens)
        if max_tokens > settings.max_output_tokens:
            rejected.labels("output_limit").inc()
            raise ApiError(
                400, "max_tokens_too_high", f"max_tokens is over {settings.max_output_tokens}"
            )
        if body.stream_options and set(body.stream_options) - {"include_usage"}:
            rejected.labels("invalid").inc()
            raise ApiError(400, "unsupported_stream_option", "Unsupported stream option")
        await admit()
        start = time.monotonic()
        upstream = None
        owns_slot = True
        mode = "stream" if body.stream else "json"
        outcome = "error"
        try:
            async with asyncio.timeout(settings.request_timeout):
                payload = body.model_dump(exclude_none=True) | {"max_tokens": max_tokens}
                if body.stream:
                    payload["stream_options"] = {"include_usage": True}
                client = request.app.state.client
                forwarded = client.build_request("POST", "/v1/chat/completions", json=payload)
                upstream = await unless_client_leaves(request, client.send(forwarded, stream=True))
                if upstream.status_code in REFUSED:
                    outcome = "refused"
                    raise ApiError(
                        400,
                        "refused_by_model_server",
                        "The model server refused the request; the usual reason is a prompt and "
                        "max_tokens that do not fit the model's context",
                    )
                if upstream.status_code in BUSY:
                    raise ApiError(
                        503,
                        "model_server_busy",
                        "The model server is busy",
                        {"Retry-After": retry_after(upstream)},
                    )
                upstream.raise_for_status()
                if not body.stream:
                    raw = await unless_client_leaves(request, upstream.aread())
                    result = json.loads(raw)
                    if as_dict(result).get("error") or not as_list(as_dict(result).get("choices")):
                        raise ValueError("Invalid backend response")
                    tokens.inc(reported(result, "completion_tokens"))
                    outcome = "success"
                    return JSONResponse(result)
            if "text/event-stream" not in upstream.headers.get("content-type", ""):
                raise ValueError("Backend did not return SSE")

            async def stream():
                stream_outcome = "cancelled"
                wants_usage = bool((body.stream_options or {}).get("include_usage"))
                monitor = StreamMonitor(keep_usage=wants_usage)
                observed_ttft = False
                try:
                    remaining = max(0.001, settings.request_timeout - (time.monotonic() - start))
                    async with asyncio.timeout(remaining):
                        async for chunk in upstream.aiter_bytes():
                            whole = monitor.feed(chunk)
                            if monitor.has_content and not observed_ttft:
                                ttft.observe(time.monotonic() - start)
                                observed_ttft = True
                            if whole:
                                yield whole
                    if last := monitor.finish():
                        yield last
                    if not monitor.done or monitor.failed:
                        raise ValueError("Incomplete or failed backend stream")
                    stream_outcome = "success"
                    tokens.inc(monitor.completion_tokens)
                except (httpx.HTTPError, TimeoutError, ValueError):
                    stream_outcome = "error"
                    yield STREAM_FAILED
                    yield b"data: [DONE]\n\n"
                finally:
                    await upstream.aclose()
                    await release()
                    requests.labels(stream_outcome).inc()
                    latency.labels("stream").observe(time.monotonic() - start)
                    logger.info("inference mode=stream outcome=%s", stream_outcome)

            owns_slot = False
            return StreamingResponse(
                stream(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )
        except (TimeoutError, httpx.TimeoutException):
            raise ApiError(504, "model_server_timeout", "Backend request timed out") from None
        except (httpx.HTTPError, ValueError):
            raise ApiError(502, "model_server_error", "Backend request failed") from None
        except ClientGone:
            outcome = "cancelled"
            return Response(status_code=499)  # nginx's number for this; nobody is there to read it
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            if owns_slot:
                if upstream is not None:
                    await upstream.aclose()
                await release()
                requests.labels(outcome).inc()
                latency.labels(mode).observe(time.monotonic() - start)
                logger.info("inference mode=%s outcome=%s", mode, outcome)

    return app
