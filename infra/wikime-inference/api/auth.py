"""Fail-closed bearer authentication and request ID helpers."""

from __future__ import annotations

import hmac
import re
import uuid
from typing import Callable

from fastapi import Header, HTTPException, status

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def validate_configured_api_key(
    secret: str,
    *,
    min_length: int = 32,
    env_name: str = "API_KEY",
) -> str:
    """Validate configured bearer secret at startup without echoing its value."""
    if not secret or not secret.strip():
        raise RuntimeError(f"{env_name} is not configured; refusing to start unauthenticated.")
    if len(secret) < min_length:
        raise RuntimeError(f"{env_name} must be at least {min_length} characters long.")
    return secret


def verify_bearer_token(authorization: str | None, expected_key: str) -> bool:
    """Constant-time check for an Authorization: Bearer <token> header."""
    if not authorization or not expected_key:
        return False
    parts = authorization.split()
    if len(parts) != 2:
        return False
    scheme, token = parts
    if scheme.lower() != "bearer" or not token:
        return False
    return hmac.compare_digest(token.encode("utf-8"), expected_key.encode("utf-8"))


def make_bearer_auth_dependency(
    expected_key: str,
    *,
    min_length: int = 32,
    env_name: str = "API_KEY",
) -> Callable[[str | None], None]:
    """Create a FastAPI dependency that fails closed at startup and per request."""
    validated_key = validate_configured_api_key(
        expected_key,
        min_length=min_length,
        env_name=env_name,
    )

    def _require_bearer_token(authorization: str | None = Header(default=None)) -> None:
        if not verify_bearer_token(authorization, validated_key):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized",
                headers={"WWW-Authenticate": "Bearer"},
            )

    return _require_bearer_token


def resolve_request_id(raw_request_id: str | None) -> str:
    """Accept a safe incoming X-Request-ID or generate a UUIDv4."""
    if raw_request_id:
        candidate = raw_request_id.strip()
        if _REQUEST_ID_RE.match(candidate):
            return candidate
    return str(uuid.uuid4())
