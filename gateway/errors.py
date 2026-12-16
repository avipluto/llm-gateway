"""Errors returned to callers, in OpenAI's error shape so SDKs understand them."""
from __future__ import annotations

from fastapi.responses import JSONResponse


class GatewayError(Exception):
    def __init__(self, status: int, code: str, message: str, *, kind: str = "invalid_request_error",
                 headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.kind = kind
        self.headers = headers or {}

    def response(self) -> JSONResponse:
        return JSONResponse(
            status_code=self.status,
            content={"error": {"message": self.message, "type": self.kind, "code": self.code}},
            headers=self.headers,
        )


class ProviderError(Exception):
    """A provider call failed. `retryable` says whether trying another provider makes sense."""

    def __init__(self, provider: str, message: str, *, status: int | None = None, retryable: bool = True):
        super().__init__(f"{provider}: {message}")
        self.provider = provider
        self.status = status
        self.retryable = retryable


def provider_error_from_status(provider: str, status: int, body: str) -> ProviderError:
    # 400/404/422 mean the request itself is bad: another provider would likely reject it too.
    # 401/403 mean *our* key for this provider is wrong, so the provider is unusable: fail over.
    retryable = status not in (400, 404, 422)
    return ProviderError(provider, f"HTTP {status}: {body[:300]}", status=status, retryable=retryable)
