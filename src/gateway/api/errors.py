"""OpenAI-compatible error hierarchy and FastAPI exception handlers."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from gateway.observability.logging import get_logger

logger = get_logger(__name__)


class GatewayError(Exception):
    """Base exception serialized into an OpenAI-compatible error payload."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR,
        error_type: str = "gateway_error",
        code: str | None = None,
        param: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.error_type = error_type
        self.code = code
        self.param = param
        self.headers = headers or {}

    def to_payload(self) -> dict[str, Any]:
        return {
            "error": {
                "message": self.message,
                "type": self.error_type,
                "param": self.param,
                "code": self.code,
            }
        }


class BadRequestError(GatewayError):
    def __init__(self, message: str, *, code: str = "invalid_request", param: str | None = None) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_400_BAD_REQUEST,
            error_type="invalid_request_error",
            code=code,
            param=param,
        )


class AuthenticationError(GatewayError):
    def __init__(self, message: str = "Invalid or missing API key.", *, code: str = "invalid_api_key") -> None:
        super().__init__(
            message,
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_type="authentication_error",
            code=code,
        )


class AuthorizationError(GatewayError):
    def __init__(self, message: str = "Access denied for this resource or model.", *, code: str = "forbidden") -> None:
        super().__init__(
            message,
            status_code=status.HTTP_403_FORBIDDEN,
            error_type="permission_error",
            code=code,
        )


class RateLimitError(GatewayError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "rate_limit_exceeded",
        retry_after_seconds: int | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        headers = dict(extra_headers or {})
        if retry_after_seconds is not None:
            headers["Retry-After"] = str(max(1, retry_after_seconds))
        super().__init__(
            message,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            error_type="rate_limit_error",
            code=code,
            headers=headers,
        )


class BudgetExceededError(RateLimitError):
    def __init__(self, message: str = "USD spend cap exceeded.") -> None:
        super().__init__(message, code="budget_exceeded")


class GuardrailViolationError(GatewayError):
    def __init__(self, message: str, *, code: str = "guardrail_blocked") -> None:
        super().__init__(
            message,
            status_code=status.HTTP_400_BAD_REQUEST,
            error_type="guardrail_violation",
            code=code,
        )


class UpstreamProviderError(GatewayError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int = status.HTTP_502_BAD_GATEWAY,
        code: str = "upstream_error",
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            error_type="upstream_provider_error",
            code=code,
        )


def _with_request_id_header(request: Request, headers: dict[str, str] | None = None) -> dict[str, str]:
    merged = dict(headers or {})
    request_id = getattr(request.state, "request_id", None)
    if request_id:
        merged["X-Gateway-Request-ID"] = str(request_id)
    return merged


def register_exception_handlers(app: FastAPI) -> None:
    """Attach OpenAI-compatible JSON exception handlers to the FastAPI app."""

    @app.exception_handler(GatewayError)
    async def handle_gateway_error(request: Request, exc: GatewayError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=exc.to_payload(),
            headers=_with_request_id_header(request, exc.headers),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        first_err = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(part) for part in first_err.get("loc", ())) or None
        msg = first_err.get("msg", "Request validation failed.")
        payload = {
            "error": {
                "message": f"Invalid request payload: {msg}",
                "type": "invalid_request_error",
                "param": loc,
                "code": "validation_error",
            }
        }
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=payload,
            headers=_with_request_id_header(request),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        payload = {
            "error": {
                "message": str(exc.detail),
                "type": "http_error",
                "param": None,
                "code": f"http_{exc.status_code}",
            }
        }
        return JSONResponse(
            status_code=exc.status_code,
            content=payload,
            headers=_with_request_id_header(request),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled_exception", path=request.url.path)
        payload = {
            "error": {
                "message": "An unexpected internal gateway error occurred.",
                "type": "internal_server_error",
                "param": None,
                "code": "internal_error",
            }
        }
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=payload,
            headers=_with_request_id_header(request),
        )
