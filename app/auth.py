"""API key authentication dependency."""
from __future__ import annotations

import hmac

from fastapi import HTTPException, Security, status
from fastapi.security import APIKeyHeader

from app.config import settings

API_KEY_HEADER = APIKeyHeader(name="X-API-Key", auto_error=False)

# Request headers that carry credentials. They are never copied into workflow context.
CREDENTIAL_HEADERS = frozenset({"x-api-key", "authorization", "proxy-authorization", "cookie"})


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)


def require_api_key(api_key: str | None = Security(API_KEY_HEADER)) -> None:
    """Require a valid X-API-Key header.

    Refuses every request when no key is configured, unless AUTH_DISABLED=true. A
    configured key is always enforced, whatever AUTH_DISABLED says.
    """
    expected = settings.api_key
    if not expected:
        if settings.auth_disabled:
            return
        raise _unauthorized(
            "No API key is configured. Set API_KEY, or AUTH_DISABLED=true for local development."
        )
    if not api_key or not hmac.compare_digest(api_key.encode(), expected.encode()):
        raise _unauthorized("Invalid or missing API key. Set X-API-Key header.")
