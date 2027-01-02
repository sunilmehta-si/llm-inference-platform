import asyncio
import json
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.routing import APIRoute
from fastapi.security import HTTPBearer
from fastapi.staticfiles import StaticFiles
from prometheus_client import generate_latest
from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    Tag,
    ValidationInfo,
    field_validator,
    model_validator,
)
from starlette.datastructures import Headers, MutableHeaders

from gateway import __version__
from gateway.admission import Admission, Rejected
from gateway.config import Settings
from gateway.errors import HANDLERS, ApiError, http_error, invalid_request
from gateway.errors import body as error_body
from gateway.keys import Keys
from gateway.protocol import StreamMonitor, as_dict, as_list, decoded, reported
from gateway.telemetry import Call, Telemetry, log_to_stderr

# The backend's answers that are about the request or the moment, not about a fault. Its 401, 403
# and 404 are not here: the key was accepted and the model is the configured one, so they mean the
# gateway is set up wrong. vLLM's 404 is "The model `X` does not exist": not the name it serves.
STREAM_FAILED = (
    b"data: "
    + json.dumps(error_body(502, "model_server_error", "Backend stream failed")).encode()
    + b"\n\n"
)
REFUSED = {400, 413, 422}
BUSY = {429, 503}
DEFAULT_MAX_TOKENS = 128
# Only for /docs, which sends the key of a security scheme and drops a header parameter named
# Authorization, as OpenAPI says to. What is accepted is for Keys to say.
BEARER = HTTPBearer(auto_error=False, scheme_name="GatewayKey")


def retry_after(upstream: httpx.Response) -> str:
    value = upstream.headers.get("retry-after", "")
    return value if value.isascii() and value.isdigit() else "1"


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str = Field(pattern="^(system|user|assistant)$")
    content: str = Field(min_length=1, max_length=32000)


StopText = Annotated[str, Field(min_length=1, max_length=256)]


def form(value) -> str:
    """Which of its two forms `stop` came in, so that an error is about that one and not about
    the first one tried: a list was told it is no string, whatever was wrong with it."""
    return "texts" if isinstance(value, list) else "text"


Stop = Annotated[
    Annotated[StopText, Tag("text")]
    | Annotated[list[StopText], Field(min_length=1, max_length=4), Tag("texts")],
    Discriminator(form),
]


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
    stop: Stop | None = None
    seed: int | None = Field(default=None, ge=-(2**63), lt=2**63)
    presence_penalty: float | None = Field(default=None, ge=-2, le=2)
    frequency_penalty: float | None = Field(default=None, ge=-2, le=2)
    response_format: ResponseFormat | None = None
    # SDKs send these; one answer is all the gateway gives, and who the user is stays here.
    n: Literal[1] | None = Field(default=None, exclude=True)
    user: str | None = Field(default=None, max_length=256, exclude=True)
    stream: bool = False
    stream_options: dict[str, bool] | None = None

    @field_validator("temperature", "stream", mode="before")
    @classmethod
    def null_is_not_sent(cls, value, field: ValidationInfo):
        """OpenAI reads null as a parameter left out. The other fields default to None already."""
        return cls.model_fields[field.field_name].default if value is None else value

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
    """Take in a POST body of a bounded size in a bounded time, chunked or not.

    This comes before the key is checked, so both bounds hold for anyone who can connect.
    """

    def __init__(self, app, limit, seconds, rejected):
        self.app, self.limit, self.seconds, self.rejected = app, limit, seconds, rejected

    async def refuse(self, status, code, message, scope, receive, send):
        self.rejected.labels(code).inc()
        content = error_body(status, code, message)
        # The rest of the body is not going to be read, so the connection cannot be used again.
        response = JSONResponse(content, status, headers={"Connection": "close"})
        await response(scope, receive, send)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        body = bytearray()
        try:
            async with asyncio.timeout(self.seconds):
                while True:
                    event = await receive()
                    if event["type"] == "http.disconnect":
                        return
                    body.extend(event.get("body", b""))
                    if len(body) > self.limit:
                        text = f"The body is over {self.limit} bytes"
                        return await self.refuse(413, "body_size", text, scope, receive, send)
                    if not event.get("more_body", False):
                        break
        except TimeoutError:
            text = f"The body did not arrive within {self.seconds:g} seconds"
            return await self.refuse(408, "body_timeout", text, scope, receive, send)
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


class JsonBody(Request):
    """A body that json.loads gives up on in its own way is not valid JSON either.

    Text that is not UTF-8, brackets nested deeper than Python follows them and a number of more
    digits than it converts are no JSONDecodeError, so FastAPI answered them with a 400 of its own,
    which no metric counted.
    """

    async def json(self):
        try:
            return await super().json()
        except json.JSONDecodeError:
            raise
        except (ValueError, RecursionError):
            raise json.JSONDecodeError(
                "Not UTF-8, nested too deep, or too long a number", "", 0
            ) from None


class JsonRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def read(request: Request):
            return await handle(JsonBody(request.scope, request.receive))

        return read


class RequestId:
    """Name every request: the client's X-Request-ID if it is a plain one, else a new one.

    It is on every response, in the log line, and on the request to the model server.
    """

    HEADER = "x-request-id"
    PLAIN = re.compile(r"[A-Za-z0-9._-]{1,64}")

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        given = Headers(scope=scope).get(self.HEADER, "")
        name = given if self.PLAIN.fullmatch(given) else uuid4().hex
        scope.setdefault("state", {})["request_id"] = name

        async def named(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[self.HEADER] = name
            await send(message)

        await self.app(scope, receive, named)


class Fresh:
    """The answer of an async function, asked again only when it is older than `seconds`."""

    def __init__(self, ask, seconds: float, clock=time.monotonic):
        self.ask, self.seconds, self.clock = ask, seconds, clock
        self.lock, self.value, self.asked = asyncio.Lock(), None, None

    async def get(self, *args):
        async with self.lock:  # those who come while it is being asked share its answer
            if self.asked is None or self.clock() - self.asked >= self.seconds:
                self.value = await self.ask(*args)
                self.asked = self.clock()
            return self.value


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


class SlotStream(StreamingResponse):
    """A stream that holds a slot, given back with `close` however it ends.

    Its generator keeps the deadline and calls `close` too, but only once it has begun, and that is
    after the headers: a client that does not read, or has left, can keep them from being sent.
    """

    def __init__(self, content, remaining, close, **options):
        super().__init__(content, **options)
        self.remaining, self.close = remaining, close

    async def __call__(self, scope, receive, send):
        async def send_in_time(message):
            if message["type"] != "http.response.start":
                return await send(message)
            async with asyncio.timeout(self.remaining()):
                await send(message)

        try:
            await super().__call__(scope, receive, send_in_time)
        except TimeoutError:
            pass  # nothing was sent, and nothing can be
        finally:
            await self.body_iterator.aclose()
            await self.close()


def create_app(settings: Settings | None = None, transport=None):
    settings = settings or Settings.from_env()
    telemetry = Telemetry(settings.request_timeout, settings.queue_timeout)
    rejected = telemetry.rejected
    keys = Keys(
        settings.api_key,
        settings.api_keys_file,
        on_reload=lambda outcome: telemetry.reloads.labels(outcome).inc(),
    )
    admission = Admission(
        settings.max_inflight,
        settings.requests_per_minute,
        per_client=settings.max_inflight_per_key,
        tokens=settings.tokens_per_minute,
        queue=settings.max_queued,
    )
    telemetry.watch(admission)

    engine_key = {}
    if settings.backend_api_key:
        engine_key["Authorization"] = f"Bearer {settings.backend_api_key}"

    @asynccontextmanager
    async def lifespan(app):
        log_to_stderr()
        async with httpx.AsyncClient(
            base_url=settings.backend_url,
            headers=engine_key,
            transport=transport,
            timeout=httpx.Timeout(settings.request_timeout, connect=5),
            limits=httpx.Limits(max_connections=settings.max_inflight + 2),
            trust_env=False,
        ) as client:
            app.state.client = client
            yield

    app = FastAPI(
        title="LLM Inference Platform",
        version=__version__,
        lifespan=lifespan,
        exception_handlers=HANDLERS,
    )
    app.router.route_class = JsonRoute
    app.add_middleware(
        BodyLimit,
        limit=settings.max_body_bytes,
        seconds=settings.body_timeout,
        rejected=rejected,
    )

    app.add_middleware(RequestId)  # added last, so it is outermost and names refusals too

    def unknown_key() -> ApiError:
        rejected.labels("auth").inc()
        return ApiError(
            401, "invalid_api_key", "Invalid bearer token", {"WWW-Authenticate": "Bearer"}
        )

    @app.exception_handler(RequestValidationError)
    async def count_invalid(request: Request, error: RequestValidationError):
        not_json = error.errors()[0]["type"] == "json_invalid"
        if not_json and keys.client(request.headers.get("authorization")) is None:
            # FastAPI reads the body as JSON before it asks for the key, so only this mistake
            # arrives here from a caller without one. The route that takes a body wants the key.
            return await http_error(request, unknown_key())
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

    async def authorize(request: Request, _: Annotated[object, Depends(BEARER)]):
        client = keys.client(request.headers.get("authorization"))
        if client is None:
            raise unknown_key()
        return client

    async def admit(client: str, request: Request):
        arrived = time.monotonic()
        try:
            await unless_client_leaves(request, admission.wait(client, settings.queue_timeout))
        except Rejected as refused:
            rejected.labels(refused.reason).inc()
            code = {"rate": "rate_limited", "tokens": "token_budget"}.get(
                refused.reason, refused.reason
            )
            headers = {"Retry-After": str(refused.retry_after)}
            raise ApiError(429, code, refused.message, headers) from None
        finally:
            if settings.max_queued:
                telemetry.queue_seconds.observe(time.monotonic() - arrived)

    @app.get("/healthz")
    async def health():
        return {"status": "ok"}

    async def look_at_model(client: httpx.AsyncClient) -> str:
        try:
            response = await client.get("/v1/models", timeout=5)
            response.raise_for_status()
            served = as_list(as_dict(decoded(response.content)).get("data"))
        except (httpx.HTTPError, ValueError):
            return "backend_unavailable"
        known = any(as_dict(model).get("id") == settings.model for model in served)
        return "ready" if known else "model_unavailable"

    readiness = Fresh(look_at_model, seconds=2)

    @app.get("/readyz")
    async def ready(request: Request):
        """Anyone may ask, so however often it is asked the engine hears it once in two seconds."""
        status = await readiness.get(request.app.state.client)
        telemetry.model_ready.set(status == "ready")
        if status != "ready":
            return JSONResponse({"status": status}, status_code=503)
        return {"status": status, "model": settings.model}

    @app.get("/metrics", include_in_schema=False)
    async def metrics():
        return Response(generate_latest(telemetry.registry), media_type="text/plain; version=0.0.4")

    started = int(time.time())

    @app.get("/v1/models", dependencies=[Depends(authorize)])
    async def models():
        """The fields of OpenAI's Model object, all of them required there."""
        model = {"id": settings.model, "object": "model", "created": started, "owned_by": "gateway"}
        return {"object": "list", "data": [model]}

    @app.post("/v1/chat/completions")
    async def chat(body: ChatRequest, request: Request, key: str = Depends(authorize)):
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
        if body.stream_options is not None and not body.stream:
            # The model server refuses it too, and the client would be told its prompt is too long.
            rejected.labels("invalid").inc()
            raise ApiError(
                400, "stream_options_without_stream", "stream_options needs stream: true"
            )
        name = request.state.request_id
        call = Call(telemetry, name, key, "stream" if body.stream else "json")
        try:
            await admit(key, request)
        except ClientGone:
            rejected.labels("left_queue").inc()
            return Response(status_code=499)
        upstream = None
        owns_slot = True
        finished = False
        generating = False  # the model server may have worked on it, counted or not

        def remaining() -> float:
            """One deadline from arrival to the last byte, the wait for a slot included."""
            return max(0.001, settings.request_timeout - call.elapsed)

        async def finish():
            """Give the slot back and record the outcome, whatever became of the upstream."""
            nonlocal finished
            if finished:
                return
            finished = True
            try:
                if upstream is not None:
                    await upstream.aclose()
            finally:
                spent = call.prompt_tokens + call.completion_tokens
                if generating and not spent:
                    # No usage came, because the client left or the stream broke: charge the most it
                    # could have cost, so hanging up before the end is not a way round the budget.
                    spent = max_tokens
                # Before the slot goes: the next in line may be of the same key, on the same budget.
                admission.spend(key, spent)
                admission.leave(key)
                call.end()

        try:
            async with asyncio.timeout(remaining()):
                payload = body.model_dump(exclude_none=True) | {"max_tokens": max_tokens}
                if body.stream:
                    payload["stream_options"] = {"include_usage": True}
                client = request.app.state.client
                forwarded = client.build_request(
                    "POST", "/v1/chat/completions", json=payload, headers={RequestId.HEADER: name}
                )
                upstream = await unless_client_leaves(request, client.send(forwarded, stream=True))
                if upstream.status_code in REFUSED:
                    call.outcome = "refused"
                    raise ApiError(
                        400,
                        "refused_by_model_server",
                        "The model server refused the request; the usual reason is a prompt and "
                        "max_tokens that do not fit the model's context",
                    )
                if upstream.status_code in BUSY:
                    call.reason = "busy"
                    raise ApiError(
                        503,
                        "model_server_busy",
                        "The model server is busy",
                        {"Retry-After": retry_after(upstream)},
                    )
                upstream.raise_for_status()
                generating = True
                if not body.stream:
                    raw = await unless_client_leaves(request, upstream.aread())
                    result = decoded(raw)
                    if as_dict(result).get("error") or not as_list(as_dict(result).get("choices")):
                        raise ValueError("Invalid backend response")
                    call.prompt_tokens = reported(result, "prompt_tokens")
                    call.completion_tokens = reported(result, "completion_tokens")
                    call.outcome = "success"
                    return JSONResponse(result)
            if "text/event-stream" not in upstream.headers.get("content-type", ""):
                raise ValueError("Backend did not return SSE")

            async def stream():
                wants_usage = bool((body.stream_options or {}).get("include_usage"))
                monitor = StreamMonitor(keep_usage=wants_usage)
                try:
                    async with asyncio.timeout(remaining()):
                        async for chunk in upstream.aiter_bytes():
                            whole = monitor.feed(chunk)
                            call.saw(monitor)
                            if whole:
                                yield whole
                    if last := monitor.finish():
                        yield last
                    if not monitor.done or monitor.failed:
                        raise ValueError("Incomplete or failed backend stream")
                    call.outcome = "success"
                except (httpx.HTTPError, TimeoutError, ValueError) as error:
                    call.failed(error)
                    if not monitor.passed_done:  # after [DONE] a client reads nothing more
                        yield STREAM_FAILED
                        yield b"data: [DONE]\n\n"
                finally:
                    call.prompt_tokens = monitor.prompt_tokens
                    call.completion_tokens = monitor.completion_tokens
                    await finish()

            owns_slot = False
            call.outcome = "cancelled"  # unless the stream comes to its end
            return SlotStream(
                stream(),
                remaining,
                finish,
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )
        except (TimeoutError, httpx.TimeoutException) as error:
            generating = not isinstance(error, httpx.ConnectTimeout)
            call.failed(error)
            raise ApiError(504, "model_server_timeout", "Backend request timed out") from None
        except (httpx.HTTPError, ValueError) as error:
            call.failed(error)
            raise ApiError(502, "model_server_error", "Backend request failed") from None
        except ClientGone:
            # A plain answer's headers come only when it is complete: until then, work was going on.
            generating = True
            call.outcome = "cancelled"
            return Response(status_code=499)  # nginx's number for this; nobody is there to read it
        except asyncio.CancelledError:
            call.outcome = "cancelled"
            raise
        finally:
            if owns_slot:
                await finish()

    return app
