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


async def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
    """The first problem and where it is. The value is left out: it can be a prompt."""
    first = error.errors()[0]
    if first["type"] == "json_invalid":  # its place is a character offset, not a field
        content = body(422, "invalid_json", "The body is not valid JSON", "body")
        return JSONResponse(content, 422)
    where = ".".join(str(part) for part in first["loc"][1:]) or "body"
    content = body(422, "invalid_request", f"{where}: {first['msg']}", where)
    return JSONResponse(content, 422)


HANDLERS = {StarletteHTTPException: http_error}
