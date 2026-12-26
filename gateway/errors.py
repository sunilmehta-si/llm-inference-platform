"""Every error the gateway answers with, in the shape OpenAI clients read: {"error": {...}}."""

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class ApiError(HTTPException):
    """An error with a code a program can branch on; the message is for people."""

    def __init__(self, status: int, code: str, message: str, headers: dict | None = None):
        super().__init__(status, message, headers)
        self.code = code


def body(status: int, code: str, message: str, param: str | None = None) -> dict:
    kind = "invalid_request_error" if status < 500 else "server_error"
    if status == 429:
        kind = "rate_limit_error"
    return {"error": {"message": message, "type": kind, "param": param, "code": code}}


async def http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
    code = getattr(error, "code", None) or {404: "not_found", 405: "method_not_allowed"}.get(
        error.status_code, "error"
    )
    content = body(error.status_code, code, str(error.detail))
    return JSONResponse(content, error.status_code, headers=error.headers)


def place(first: dict, value) -> str:
    """Where in the body an error is: the keys and indexes that lead there.

    For a field with more than one form, `loc` also has the name of the form that was tried, which
    is in no body: a part that is no key of an object and no index of a list is left out. Only a
    field that is missing is a key the body does not have.
    """
    parts = []
    for part in first["loc"][1:]:
        if isinstance(part, str) and isinstance(value, dict):
            if part not in value and first["type"] != "missing":
                continue
            parts.append(part)
            value = value.get(part)
        elif isinstance(part, int) and isinstance(value, list):
            parts.append(str(part))
            value = value[part] if part < len(value) else None
    return ".".join(parts) or "body"


async def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
    """The first problem and where it is. The value is left out: it can be a prompt."""
    first = error.errors()[0]
    if first["type"] == "json_invalid":  # its place is a character offset, not a field
        content = body(422, "invalid_json", "The body is not valid JSON", "body")
        return JSONResponse(content, 422)
    if isinstance(error.body, bytes):
        # FastAPI reads a body as JSON only when its Content-Type says so, and validates the bytes
        # otherwise: the client was told its JSON object should be a dictionary or object.
        text = "The body must be JSON, sent with the header Content-Type: application/json"
        return JSONResponse(body(422, "invalid_request", text, "body"), 422)
    where = place(first, error.body)
    content = body(422, "invalid_request", f"{where}: {first['msg']}", where)
    return JSONResponse(content, 422)


HANDLERS = {StarletteHTTPException: http_error}
