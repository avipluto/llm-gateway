"""API keys. Only SHA-256 hashes are stored, so a leaked config or database leaks no keys."""
from __future__ import annotations

import hashlib
import hmac

from fastapi import Request

from .errors import GatewayError


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def key_from_request(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip() or None
    return request.headers.get("x-api-key") or None


def require_admin(request: Request, admin_key_sha256: str | None) -> None:
    key = key_from_request(request)
    if not (key and admin_key_sha256 and hmac.compare_digest(hash_key(key), admin_key_sha256)):
        raise GatewayError(401, "invalid_admin_key", "Admin key required.", kind="authentication_error")
