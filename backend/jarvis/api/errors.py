from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from jarvis.logs import correlation_id

_BY_STATUS = {401: "not_authenticated", 403: "forbidden", 404: "not_found", 409: "conflict", 429: "rate_limited"}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.status, self.code, self.message, self.retryable = status, code, message, retryable


def error_response(status: int, code: str, message: str, retryable: bool = False) -> JSONResponse:
    body = {"code": code, "message": message, "retryable": retryable, "correlation_id": correlation_id.get()}
    return JSONResponse({"error": body}, status)


def install(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api(_: Request, e: ApiError):
        return error_response(e.status, e.code, e.message, e.retryable)

    @app.exception_handler(HTTPException)
    async def _http(_: Request, e: HTTPException):
        return error_response(e.status_code, _BY_STATUS.get(e.status_code, "invalid_request"), str(e.detail))

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, e: RequestValidationError):
        # Field names only: the submitted value could be a password.
        fields = ", ".join(".".join(map(str, err["loc"])) for err in e.errors())
        return error_response(422, "invalid_request", f"Check these fields: {fields}")
