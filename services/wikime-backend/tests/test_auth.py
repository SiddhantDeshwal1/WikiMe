"""Integration and unit tests for wikime-backend authentication, cookies, CORS, and health."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from typing import Any

import asyncpg
import jwt
import pytest
from app.config import Settings, get_settings, validate_runtime_settings
from app.main import app
from app.security import decode_access_token, hash_refresh_token
from httpx import AsyncClient


def _extract_set_cookie(response: Any, cookie_name: str = "wikime_refresh") -> Any:
    """Parse the Set-Cookie header for `cookie_name` using stdlib SimpleCookie."""
    for header_val in response.headers.get_list("set-cookie"):
        parsed = SimpleCookie()
        parsed.load(header_val)
        if cookie_name in parsed:
            return parsed[cookie_name]
    return None


def _raw_set_cookie_header(response: Any, cookie_name: str = "wikime_refresh") -> str:
    for header_val in response.headers.get_list("set-cookie"):
        if header_val.startswith(f"{cookie_name}="):
            return header_val
    return ""


def test_validate_runtime_settings_rejects_weak_production_secrets() -> None:
    """Production runtime validation rejects missing, short, or placeholder JWT secrets."""
    with pytest.raises(ValueError, match="JWT_SECRET"):
        validate_runtime_settings(
            Settings(
                ENVIRONMENT="production",
                POSTGRES_URL="postgresql://user:pass@localhost:5432/wikime",
                JWT_SECRET="short-secret",
            )
        )

    with pytest.raises(ValueError, match="insecure"):
        validate_runtime_settings(
            Settings(
                ENVIRONMENT="production",
                POSTGRES_URL="postgresql://user:pass@localhost:5432/wikime",
                JWT_SECRET="changeme-this-is-a-placeholder-jwt-secret-value-1234",
            )
        )

    validate_runtime_settings(
        Settings(
            ENVIRONMENT="production",
            POSTGRES_URL="postgresql://user:pass@localhost:5432/wikime",
            JWT_SECRET="a-very-strong-production-random-jwt-signing-key-2026!",
        )
    )


@pytest.mark.asyncio
async def test_healthz_returns_ok_without_database_and_readyz_checks_db(
    client: AsyncClient,
) -> None:
    """GET /healthz is DB-free liveness; GET /readyz reports database ok when pool is healthy."""
    health_resp = await client.get("/healthz")
    assert health_resp.status_code == 200
    health_body = health_resp.json()
    assert health_body["status"] == "ok"
    assert health_body["service"] == "wikime-backend"
    assert "database" not in health_body

    ready_resp = await client.get("/readyz")
    assert ready_resp.status_code == 200
    ready_body = ready_resp.json()
    assert ready_body["status"] == "ok"
    assert ready_body["database"] == "ok"
    assert ready_body["service"] == "wikime-backend"


@pytest.mark.asyncio
async def test_login_success_issues_jwt_and_secure_httponly_cookie(
    client: AsyncClient,
    seeded_user: dict[str, Any],
) -> None:
    """Successful login returns an access JWT and sets a Secure, HttpOnly, SameSite=lax cookie."""
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] > 0
    assert isinstance(body["access_token"], str) and len(body["access_token"]) > 20
    assert body["user"]["email"] == seeded_user["email"]
    assert body["user"]["display_name"] == seeded_user["display_name"]
    assert body["workspace"]["name"] == "Personal"
    assert body["workspace"]["role"] == "owner"

    morsel = _extract_set_cookie(resp, "wikime_refresh")
    raw_header = _raw_set_cookie_header(resp, "wikime_refresh")
    assert morsel is not None
    assert morsel.value
    assert morsel["path"] == "/api/v1/auth"
    assert morsel["samesite"].lower() == "lax"
    assert morsel["httponly"] is True
    assert "httponly" in raw_header.lower()
    assert "secure" in raw_header.lower()


@pytest.mark.asyncio
async def test_login_omits_secure_flag_when_cookie_secure_false(
    client: AsyncClient,
    seeded_user: dict[str, Any],
) -> None:
    """When COOKIE_SECURE=false, the refresh cookie omits the Secure attribute."""
    base_settings = get_settings()
    insecure_cookie_settings = base_settings.model_copy(update={"COOKIE_SECURE": False})
    app.dependency_overrides[get_settings] = lambda: insecure_cookie_settings

    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    assert resp.status_code == 200
    raw_header = _raw_set_cookie_header(resp, "wikime_refresh")
    assert "httponly" in raw_header.lower()
    assert "; secure" not in raw_header.lower()


@pytest.mark.asyncio
async def test_unknown_email_and_wrong_password_return_identical_401(
    client: AsyncClient,
    seeded_user: dict[str, Any],
) -> None:
    """Unknown email and wrong password both return identical generic 401 responses."""
    unknown_resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@wikime.dev", "password": seeded_user["password"]},
    )
    wrong_pw_resp = await client.post(
        "/api/v1/auth/login",
        json={"email": seeded_user["email"], "password": "definitely-wrong-password"},
    )

    assert unknown_resp.status_code == 401
    assert wrong_pw_resp.status_code == 401
    assert unknown_resp.json() == {"detail": "Invalid email or password."}
    assert wrong_pw_resp.json() == unknown_resp.json()


@pytest.mark.asyncio
async def test_me_validates_jwt_and_rejects_expired_or_tampered_tokens(
    client: AsyncClient,
    seeded_user: dict[str, Any],
) -> None:
    """GET /api/v1/auth/me accepts a valid access JWT and rejects missing, tampered, or expired JWTs."""
    login_resp = await client.post(
        "/api/v1/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    access_token = login_resp.json()["access_token"]

    me_resp = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert me_resp.status_code == 200
    me_body = me_resp.json()
    assert me_body["user"]["email"] == seeded_user["email"]
    assert me_body["workspace"]["name"] == "Personal"

    # Missing header
    no_auth_resp = await client.get("/api/v1/auth/me")
    assert no_auth_resp.status_code == 401

    # Tampered signature
    tampered_token = access_token[:-4] + ("aaaa" if not access_token.endswith("aaaa") else "bbbb")
    tampered_resp = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {tampered_token}"},
    )
    assert tampered_resp.status_code == 401

    # Expired JWT
    cfg = get_settings()
    now = datetime.now(UTC)
    expired_payload = {
        "sub": str(seeded_user["user_id"]),
        "email": seeded_user["email"],
        "org_id": str(seeded_user["org_id"]),
        "workspace_id": str(seeded_user["workspace_id"]),
        "role": "owner",
        "type": "access",
        "jti": "expired-jti",
        "iat": int((now - timedelta(minutes=30)).timestamp()),
        "exp": int((now - timedelta(minutes=5)).timestamp()),
    }
    expired_token = jwt.encode(expired_payload, cfg.JWT_SECRET, algorithm=cfg.JWT_ALGORITHM)
    expired_resp = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {expired_token}"},
    )
    assert expired_resp.status_code == 401


@pytest.mark.asyncio
async def test_refresh_rotation_and_reuse_detection_revokes_entire_family(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
) -> None:
    """Refresh rotates cookie/JWT, revokes old token, and revokes the whole family on reuse."""
    login_resp = await client.post(
        "/api/v1/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    assert login_resp.status_code == 200
    first_cookie = _extract_set_cookie(login_resp, "wikime_refresh").value

    # Rotate once using the valid first refresh token
    refresh_resp = await client.post(
        "/api/v1/auth/refresh",
        cookies={"wikime_refresh": first_cookie},
    )
    assert refresh_resp.status_code == 200
    rotated_data = refresh_resp.json()
    assert rotated_data["access_token"]
    second_cookie = _extract_set_cookie(refresh_resp, "wikime_refresh").value
    assert second_cookie != first_cookie

    # Confirm the rotated access token works on /me
    claims = decode_access_token(rotated_data["access_token"], get_settings())
    assert claims["sub"] == str(seeded_user["user_id"])

    # Verify old token is marked revoked & replaced in DB
    async with db_pool.acquire() as conn:
        old_session = await conn.fetchrow(
            "SELECT family_id, revoked_at, replaced_by_id FROM refresh_sessions WHERE token_hash = $1;",
            hash_refresh_token(first_cookie),
        )
        assert old_session is not None
        assert old_session["revoked_at"] is not None
        assert old_session["replaced_by_id"] is not None
        family_id = old_session["family_id"]

    # Reuse the already-rotated first token -> 401 and revokes entire family
    reuse_resp = await client.post(
        "/api/v1/auth/refresh",
        cookies={"wikime_refresh": first_cookie},
    )
    assert reuse_resp.status_code == 401
    assert "reuse" in reuse_resp.json()["detail"].lower()

    # The previously valid second token in the same family must now be revoked too
    async with db_pool.acquire() as conn:
        unrevoked_in_family = await conn.fetchval(
            "SELECT COUNT(*) FROM refresh_sessions WHERE family_id = $1 AND revoked_at IS NULL;",
            family_id,
        )
        assert unrevoked_in_family == 0

    second_after_compromise = await client.post(
        "/api/v1/auth/refresh",
        cookies={"wikime_refresh": second_cookie},
    )
    assert second_after_compromise.status_code == 401


@pytest.mark.asyncio
async def test_logout_revokes_refresh_session_and_clears_cookie(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
) -> None:
    """POST /api/v1/auth/logout revokes the DB session, clears the cookie, and blocks refresh."""
    login_resp = await client.post(
        "/api/v1/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    refresh_cookie = _extract_set_cookie(login_resp, "wikime_refresh").value

    logout_resp = await client.post(
        "/api/v1/auth/logout",
        cookies={"wikime_refresh": refresh_cookie},
    )
    assert logout_resp.status_code == 200
    assert logout_resp.json() == {"status": "logged_out"}

    cleared_morsel = _extract_set_cookie(logout_resp, "wikime_refresh")
    assert cleared_morsel is not None
    assert cleared_morsel.value == ""
    assert cleared_morsel["path"] == "/api/v1/auth"

    async with db_pool.acquire() as conn:
        revoked_at = await conn.fetchval(
            "SELECT revoked_at FROM refresh_sessions WHERE token_hash = $1;",
            hash_refresh_token(refresh_cookie),
        )
        assert revoked_at is not None

    post_logout_refresh = await client.post(
        "/api/v1/auth/refresh",
        cookies={"wikime_refresh": refresh_cookie},
    )
    assert post_logout_refresh.status_code == 401


@pytest.mark.asyncio
async def test_login_lockout_returns_429_with_retry_after_after_max_failures(
    client: AsyncClient,
    seeded_user: dict[str, Any],
) -> None:
    """Repeated failed logins trigger account lockout returning 429 with Retry-After."""
    max_attempts = get_settings().LOGIN_MAX_ATTEMPTS
    for _ in range(max_attempts):
        failed_resp = await client.post(
            "/api/v1/auth/login",
            json={"email": seeded_user["email"], "password": "wrong-password"},
        )
        assert failed_resp.status_code == 401

    # Even with the right password, the locked account returns 429 + Retry-After
    locked_resp = await client.post(
        "/api/v1/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    assert locked_resp.status_code == 429
    assert "Retry-After" in locked_resp.headers
    retry_after = int(locked_resp.headers["Retry-After"])
    assert retry_after > 0
    assert locked_resp.json()["retry_after"] == retry_after


@pytest.mark.asyncio
async def test_cors_allows_trusted_origin_and_blocks_untrusted_origin(
    client: AsyncClient,
) -> None:
    """CORS allows https://wikime.dev with credentials and denies untrusted origins."""
    allowed_resp = await client.options(
        "/api/v1/auth/login",
        headers={
            "Origin": "https://wikime.dev",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization, Content-Type",
        },
    )
    assert allowed_resp.status_code == 200
    assert allowed_resp.headers.get("access-control-allow-origin") == "https://wikime.dev"
    assert allowed_resp.headers.get("access-control-allow-credentials") == "true"

    blocked_resp = await client.options(
        "/api/v1/auth/login",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type",
        },
    )
    assert "access-control-allow-origin" not in blocked_resp.headers

    # Also test normal GET from untrusted origin
    get_blocked = await client.get(
        "/healthz",
        headers={"Origin": "https://evil.example"},
    )
    assert get_blocked.status_code == 200
    assert "access-control-allow-origin" not in get_blocked.headers
