import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.config import Settings

_password_hasher = PasswordHasher(type=Type.ID)

# Precomputed once at module import so missing-user login checks still run Argon2id
# verification in comparable time before returning a generic 401.
_DUMMY_PASSWORD_HASH: str = _password_hasher.hash("wikime-constant-time-dummy-password")


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored Argon2id hash."""
    if not password_hash:
        return False
    try:
        return _password_hasher.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError, VerificationError):
        return False


def verify_dummy_password(password: str) -> None:
    """Execute Argon2id verification against the dummy hash for unknown accounts."""
    verify_password(password, _DUMMY_PASSWORD_HASH)


def create_access_token(
    user_id: uuid.UUID | str,
    email: str,
    org_id: uuid.UUID | str | None,
    workspace_id: uuid.UUID | str | None,
    role: str | None,
    settings: Settings,
) -> tuple[str, int]:
    """Sign a short-lived JWT access token and return (token, expires_in_seconds)."""
    if not settings.JWT_SECRET:
        raise ValueError("JWT_SECRET must be configured to sign access tokens.")

    now = datetime.now(UTC)
    expires_in = settings.ACCESS_TOKEN_TTL_MINUTES * 60
    exp = now + timedelta(seconds=expires_in)

    payload: dict[str, Any] = {
        "sub": str(user_id),
        "email": email,
        "org_id": str(org_id) if org_id is not None else None,
        "workspace_id": str(workspace_id) if workspace_id is not None else None,
        "role": role,
        "type": "access",
        "jti": str(uuid.uuid4()),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    token = jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)
    return token, expires_in


def decode_access_token(token: str, settings: Settings) -> dict[str, Any]:
    """Decode and validate an access JWT (signature, exp, type=='access')."""
    if not settings.JWT_SECRET:
        raise jwt.InvalidTokenError("JWT_SECRET is not configured.")

    payload = jwt.decode(
        token,
        settings.JWT_SECRET,
        algorithms=[settings.JWT_ALGORITHM],
        options={"require": ["sub", "exp", "iat", "jti", "type"]},
    )
    if payload.get("type") != "access":
        raise jwt.InvalidTokenError("Invalid token type.")
    return payload


def generate_refresh_token() -> str:
    """Generate a high-entropy opaque refresh token."""
    return secrets.token_urlsafe(48)


def hash_refresh_token(raw_token: str) -> str:
    """Compute the SHA-256 hex digest of a raw refresh token for database storage."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
