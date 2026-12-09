"""Integration and unit tests for email OTP signup, Google/GitHub OAuth, and identities."""

from __future__ import annotations

import asyncio
from http.cookies import SimpleCookie
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlparse

import asyncpg
import pytest
import resend
from fastapi import Response
from httpx import ASGITransport, AsyncClient

from app.auth.email import ResendEmailService, retry_pending_outbox_emails
from app.auth.router import get_auth_capabilities
from app.config import Settings, get_settings, validate_runtime_settings
from app.main import app
from app.security import verify_otp_code
from tests.conftest import (
    FakeEmailService,
    OAuthTestHarness,
    build_test_auth_settings,
)


def _extract_set_cookie(response: Any, cookie_name: str = "wikime_refresh") -> Any:
    """Parse the Set-Cookie header for `cookie_name` using stdlib SimpleCookie."""
    for header_val in response.headers.get_list("set-cookie"):
        parsed = SimpleCookie()
        parsed.load(header_val)
        if cookie_name in parsed:
            return parsed[cookie_name]
    return None


def _extract_error_fields(response: Any) -> dict[str, Any]:
    """Normalize FastAPI error bodies whether detail is a dict or top-level fields."""
    body = response.json()
    detail = body.get("detail")
    detail_dict = detail if isinstance(detail, dict) else {}
    return {
        "code": detail_dict.get("code") or body.get("code"),
        "message": (
            detail_dict.get("message")
            or (detail if isinstance(detail, str) else None)
            or body.get("message")
        ),
        "attempts_remaining": (
            detail_dict.get("attempts_remaining")
            if detail_dict.get("attempts_remaining") is not None
            else body.get("attempts_remaining")
        ),
        "retry_after": (
            detail_dict.get("retry_after")
            if detail_dict.get("retry_after") is not None
            else body.get("retry_after")
        ),
    }


def _parse_redirect(response: Any) -> tuple[str, dict[str, str]]:
    """Extract path and flattened query parameters from a 302 Location header."""
    assert response.status_code == 302
    location = response.headers["location"]
    parsed = urlparse(location)
    query = {k: v[0] for k, v in parse_qs(parsed.query).items() if v}
    return location, query


async def _complete_oauth_auth_flow(
    client: AsyncClient,
    oauth_harness: OAuthTestHarness,
    provider: str,
    *,
    code: str = "oauth-code-1",
) -> tuple[Any, dict[str, Any]]:
    """Run GET /oauth/{provider}/start -> /callback -> POST /oauth/exchange."""
    start_resp = await client.get(
        f"/api/v1/auth/oauth/{provider}/start",
        follow_redirects=False,
    )
    _, start_query = _parse_redirect(start_resp)
    if provider == "google":
        oauth_harness.google_nonce = start_query["nonce"]

    callback_resp = await client.get(
        f"/api/v1/auth/oauth/{provider}/callback",
        params={"code": code, "state": start_query["state"]},
        follow_redirects=False,
    )
    _, callback_query = _parse_redirect(callback_resp)
    assert "error" not in callback_query, f"Unexpected OAuth callback error: {callback_query}"
    assert callback_query["provider"] == provider
    assert callback_query["intent"] == "authenticate"

    exchange_resp = await client.post(
        "/api/v1/auth/oauth/exchange",
        json={"code": callback_query["code"]},
    )
    return exchange_resp, callback_query


# ---------------------------------------------------------------------------
# Settings Validation Tests
# ---------------------------------------------------------------------------


def test_validate_runtime_settings_rejects_invalid_resend_and_oauth_in_production() -> None:
    """Production validation rejects missing, placeholder, or non-https provider configs."""
    base_prod = {
        "ENVIRONMENT": "production",
        "POSTGRES_URL": "postgresql://user:pass@localhost:5432/wikime",
        "JWT_SECRET": "a-very-strong-production-random-jwt-signing-key-2026!",
        "PUBLIC_WEB_URL": "https://wikime.dev",
    }

    with pytest.raises(ValueError, match="PUBLIC_WEB_URL"):
        validate_runtime_settings(Settings(**{**base_prod, "PUBLIC_WEB_URL": "http://wikime.dev"}))

    # Resend validation failures
    with pytest.raises(ValueError, match="RESEND_API_KEY"):
        validate_runtime_settings(Settings(**{**base_prod, "RESEND_ENABLED": True}))

    with pytest.raises(ValueError, match="RESEND_API_KEY"):
        validate_runtime_settings(
            Settings(
                **{
                    **base_prod,
                    "RESEND_ENABLED": True,
                    "RESEND_API_KEY": "placeholder-resend-api-key",
                }
            )
        )

    with pytest.raises(ValueError, match="RESEND_FROM_EMAIL"):
        validate_runtime_settings(
            Settings(
                **{
                    **base_prod,
                    "RESEND_ENABLED": True,
                    "RESEND_API_KEY": "re_live_1234567890abcdef",
                    "RESEND_FROM_EMAIL": "invalid-sender-without-at",
                }
            )
        )

    with pytest.raises(ValueError, match="RESEND_WELCOME_FROM_EMAIL"):
        validate_runtime_settings(
            Settings(
                **{
                    **base_prod,
                    "RESEND_ENABLED": True,
                    "RESEND_API_KEY": "re_live_1234567890abcdef",
                    "RESEND_WELCOME_FROM_EMAIL": "invalid-welcome-without-at",
                }
            )
        )

    # Extra OPENBAO_* deployment env vars are ignored cleanly
    cfg_with_openbao = Settings(
        **{
            **base_prod,
            "OPENBAO_ADDR": "https://bao.alpha.internal",
            "OPENBAO_ROLE_ID": "role-123",
            "OPENBAO_SECRET_ID": "secret-456",
        }
    )
    validate_runtime_settings(cfg_with_openbao)

    # Google OAuth validation failures
    with pytest.raises(ValueError, match="GOOGLE_CLIENT_ID"):
        validate_runtime_settings(Settings(**{**base_prod, "GOOGLE_OAUTH_ENABLED": True}))

    with pytest.raises(ValueError, match="GOOGLE_CLIENT_SECRET"):
        validate_runtime_settings(
            Settings(
                **{
                    **base_prod,
                    "GOOGLE_OAUTH_ENABLED": True,
                    "GOOGLE_CLIENT_ID": "real-google-client-id",
                    "GOOGLE_CLIENT_SECRET": "changeme-google-secret",
                }
            )
        )

    with pytest.raises(ValueError, match="GOOGLE_REDIRECT_URI"):
        validate_runtime_settings(
            Settings(
                **{
                    **base_prod,
                    "GOOGLE_OAUTH_ENABLED": True,
                    "GOOGLE_CLIENT_ID": "real-google-client-id",
                    "GOOGLE_CLIENT_SECRET": "real-google-client-secret",
                    "GOOGLE_REDIRECT_URI": "http://wikime.dev/api/v1/auth/oauth/google/callback",
                }
            )
        )

    # GitHub OAuth validation failures
    with pytest.raises(ValueError, match="GITHUB_CLIENT_ID"):
        validate_runtime_settings(
            Settings(
                **{
                    **base_prod,
                    "GITHUB_OAUTH_ENABLED": True,
                    "GITHUB_CLIENT_ID": "placeholder-github-id",
                }
            )
        )

    with pytest.raises(ValueError, match="GITHUB_CLIENT_SECRET"):
        validate_runtime_settings(
            Settings(
                **{
                    **base_prod,
                    "GITHUB_OAUTH_ENABLED": True,
                    "GITHUB_CLIENT_ID": "real-github-client-id",
                }
            )
        )

    with pytest.raises(ValueError, match="GITHUB_REDIRECT_URI"):
        validate_runtime_settings(
            Settings(
                **{
                    **base_prod,
                    "GITHUB_OAUTH_ENABLED": True,
                    "GITHUB_CLIENT_ID": "real-github-client-id",
                    "GITHUB_CLIENT_SECRET": "real-github-client-secret",
                    "GITHUB_REDIRECT_URI": "http://wikime.dev/api/v1/auth/oauth/github/callback",
                }
            )
        )


def test_validate_runtime_settings_accepts_valid_production_providers() -> None:
    """Production validation passes when enabled providers have valid keys and https URLs."""
    validate_runtime_settings(
        Settings(
            ENVIRONMENT="production",
            POSTGRES_URL="postgresql://user:pass@localhost:5432/wikime",
            JWT_SECRET="a-very-strong-production-random-jwt-signing-key-2026!",
            PUBLIC_WEB_URL="https://wikime.dev",
            RESEND_ENABLED=True,
            RESEND_API_KEY="re_live_1234567890abcdef",
            RESEND_FROM_EMAIL="WikiMe <no-reply@wikime.dev>",
            GOOGLE_OAUTH_ENABLED=True,
            GOOGLE_CLIENT_ID="1234567890.apps.googleusercontent.com",
            GOOGLE_CLIENT_SECRET="GOCSPX-real-production-secret",
            GOOGLE_REDIRECT_URI="https://wikime.dev/api/v1/auth/oauth/google/callback",
            GITHUB_OAUTH_ENABLED=True,
            GITHUB_CLIENT_ID="Iv1.realgithubclientid",
            GITHUB_CLIENT_SECRET="real-github-production-secret",
            GITHUB_REDIRECT_URI="https://wikime.dev/api/v1/auth/oauth/github/callback",
        )
    )


# ---------------------------------------------------------------------------
# Email Signup & OTP Flow Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_signup_start_stores_hashed_otp_and_sends_email(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    fake_email_service: FakeEmailService,
) -> None:
    """POST /signup/start dispatches a 6-digit OTP and stores only its HMAC hash."""
    cfg = build_test_auth_settings()
    app.dependency_overrides[get_settings] = lambda: cfg

    resp = await client.post(
        "/api/v1/auth/signup/start",
        json={
            "display_name": "Ada Lovelace",
            "email": "Ada@Example.com",
            "password": "CorrectHorseBatteryStaple!",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "verification_required"
    assert body["email"] == "ada@example.com"
    assert body["expires_in"] == cfg.SIGNUP_OTP_TTL_SECONDS
    assert body["resend_cooldown_seconds"] == cfg.SIGNUP_RESEND_COOLDOWN_SECONDS

    assert len(fake_email_service.otp_emails) == 1
    sent = fake_email_service.otp_emails[0]
    assert sent["to_email"] == "ada@example.com"
    assert sent["display_name"] == "Ada Lovelace"
    assert len(sent["otp_code"]) == 6 and sent["otp_code"].isdigit()
    assert sent["idempotency_key"]

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM signup_challenges WHERE email = $1;",
            "ada@example.com",
        )
        assert row is not None
        assert row["otp_hash"] != sent["otp_code"]
        assert verify_otp_code("ada@example.com", sent["otp_code"], row["otp_hash"], cfg.JWT_SECRET)
        assert row["password_hash"].startswith("$argon2id$")

        assert await conn.fetchval("SELECT COUNT(*) FROM users;") == 0
        assert await conn.fetchval("SELECT COUNT(*) FROM workspaces;") == 0
        assert await conn.fetchval("SELECT COUNT(*) FROM refresh_sessions;") == 0


@pytest.mark.asyncio
async def test_signup_start_delivery_failure_returns_503_and_cleans_challenge(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    fake_email_service: FakeEmailService,
) -> None:
    """Resend failure on /signup/start returns 503 EMAIL_DELIVERY_FAILED and leaves zero rows."""
    cfg = build_test_auth_settings()
    app.dependency_overrides[get_settings] = lambda: cfg
    fake_email_service.fail_otp = True

    resp = await client.post(
        "/api/v1/auth/signup/start",
        json={
            "display_name": "Ada Lovelace",
            "email": "ada@example.com",
            "password": "CorrectHorseBatteryStaple!",
        },
    )
    assert resp.status_code == 503
    err = _extract_error_fields(resp)
    assert err["code"] == "EMAIL_DELIVERY_FAILED"

    async with db_pool.acquire() as conn:
        assert await conn.fetchval("SELECT COUNT(*) FROM signup_challenges;") == 0
        assert await conn.fetchval("SELECT COUNT(*) FROM users;") == 0
        assert await conn.fetchval("SELECT COUNT(*) FROM workspaces;") == 0
        assert await conn.fetchval("SELECT COUNT(*) FROM refresh_sessions;") == 0


@pytest.mark.asyncio
async def test_signup_start_concurrent_user_race_never_sends_otp_email(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    fake_email_service: FakeEmailService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If an account is created before challenge insert, /signup/start rolls back and sends zero emails."""
    cfg = build_test_auth_settings()
    app.dependency_overrides[get_settings] = lambda: cfg

    from app.auth import repository as auth_repo

    original_user_exists = auth_repo.user_exists_by_email
    call_count = 0

    async def race_user_exists(conn: asyncpg.Connection, email: str) -> bool:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return False
        return await original_user_exists(conn, email)

    monkeypatch.setattr(auth_repo, "user_exists_by_email", race_user_exists)

    resp = await client.post(
        "/api/v1/auth/signup/start",
        json={
            "display_name": "Race Signup",
            "email": seeded_user["email"],
            "password": "CorrectHorseBatteryStaple!",
        },
    )
    assert resp.status_code == 409
    assert _extract_error_fields(resp)["code"] == "EMAIL_ALREADY_EXISTS"
    assert len(fake_email_service.otp_emails) == 0

    async with db_pool.acquire() as conn:
        assert await conn.fetchval("SELECT COUNT(*) FROM signup_challenges;") == 0


@pytest.mark.asyncio
async def test_signup_start_duplicate_existing_email_returns_409(
    client: AsyncClient,
    seeded_user: dict[str, Any],
    fake_email_service: FakeEmailService,
) -> None:
    """POST /signup/start rejects an already-registered email with 409 EMAIL_ALREADY_EXISTS."""
    cfg = build_test_auth_settings()
    app.dependency_overrides[get_settings] = lambda: cfg

    resp = await client.post(
        "/api/v1/auth/signup/start",
        json={
            "display_name": "Duplicate Owner",
            "email": seeded_user["email"].upper(),
            "password": "CorrectHorseBatteryStaple!",
        },
    )
    assert resp.status_code == 409
    err = _extract_error_fields(resp)
    assert err["code"] == "EMAIL_ALREADY_EXISTS"
    assert len(fake_email_service.otp_emails) == 0


@pytest.mark.asyncio
async def test_signup_resend_cooldown_invalidation_and_delivery_failure(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    fake_email_service: FakeEmailService,
) -> None:
    """Resend enforces 60s cooldown, invalidates old OTPs, and handles Resend failures."""
    cfg = build_test_auth_settings()
    app.dependency_overrides[get_settings] = lambda: cfg
    email = "resend.user@example.com"

    start_resp = await client.post(
        "/api/v1/auth/signup/start",
        json={
            "display_name": "Resend User",
            "email": email,
            "password": "CorrectHorseBatteryStaple!",
        },
    )
    assert start_resp.status_code == 200
    first_otp = fake_email_service.otp_emails[0]["otp_code"]

    # Immediate resend hits 60s cooldown
    cooldown_resp = await client.post("/api/v1/auth/signup/resend", json={"email": email})
    assert cooldown_resp.status_code == 429
    cooldown_err = _extract_error_fields(cooldown_resp)
    assert cooldown_err["code"] == "RESEND_COOLDOWN"
    assert "Retry-After" in cooldown_resp.headers
    assert int(cooldown_resp.headers["Retry-After"]) > 0

    # Advance cooldown in DB and resend successfully
    async with db_pool.acquire() as conn:
        first_challenge_id = await conn.fetchval(
            "SELECT id FROM signup_challenges WHERE email = $1;",
            email,
        )
        await conn.execute(
            "UPDATE signup_challenges SET resend_available_at = NOW() - INTERVAL '1 second' WHERE id = $1;",
            first_challenge_id,
        )

    resend_resp = await client.post("/api/v1/auth/signup/resend", json={"email": email})
    assert resend_resp.status_code == 200
    assert resend_resp.json()["status"] == "verification_required"
    assert len(fake_email_service.otp_emails) == 2
    second_otp = fake_email_service.otp_emails[1]["otp_code"]

    async with db_pool.acquire() as conn:
        old_invalidated_at = await conn.fetchval(
            "SELECT invalidated_at FROM signup_challenges WHERE id = $1;",
            first_challenge_id,
        )
        assert old_invalidated_at is not None

    if first_otp != second_otp:
        old_verify_resp = await client.post(
            "/api/v1/auth/signup/verify",
            json={"email": email, "code": first_otp},
        )
        assert old_verify_resp.status_code == 400
        assert _extract_error_fields(old_verify_resp)["code"] == "OTP_INVALID"

    # Simulate Resend delivery failure on resend -> transaction rolls back so prior valid OTP remains usable!
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE signup_challenges SET resend_available_at = NOW() - INTERVAL '1 second' WHERE email = $1;",
            email,
        )
    fake_email_service.fail_otp = True

    fail_resend_resp = await client.post("/api/v1/auth/signup/resend", json={"email": email})
    assert fail_resend_resp.status_code == 503
    assert _extract_error_fields(fail_resend_resp)["code"] == "EMAIL_DELIVERY_FAILED"

    async with db_pool.acquire() as conn:
        active_rows = await conn.fetch(
            """
            SELECT id, otp_hash
            FROM signup_challenges
            WHERE email = $1 AND consumed_at IS NULL AND invalidated_at IS NULL;
            """,
            email,
        )
        assert len(active_rows) == 1
        assert verify_otp_code(email, second_otp, active_rows[0]["otp_hash"], cfg.JWT_SECRET)

    # The prior valid OTP still verifies successfully after a failed resend
    verify_after_failed_resend = await client.post(
        "/api/v1/auth/signup/verify",
        json={"email": email, "code": second_otp},
    )
    assert verify_after_failed_resend.status_code == 200


@pytest.mark.asyncio
async def test_signup_resend_anti_enumeration_for_unknown_and_existing_email(
    client: AsyncClient,
    seeded_user: dict[str, Any],
    fake_email_service: FakeEmailService,
) -> None:
    """Resend returns generic 200 without sending email for unknown or existing users."""
    cfg = build_test_auth_settings()
    app.dependency_overrides[get_settings] = lambda: cfg

    for target_email in [seeded_user["email"], "unknown.person@example.com"]:
        resp = await client.post("/api/v1/auth/signup/resend", json={"email": target_email})
        assert resp.status_code == 200
        assert resp.json()["status"] == "verification_required"

    assert len(fake_email_service.otp_emails) == 0


@pytest.mark.asyncio
async def test_signup_daily_email_and_ip_send_caps(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    fake_email_service: FakeEmailService,
) -> None:
    """Signup start and resend enforce daily per-email and per-IP send caps."""
    # Test per-email cap
    email_cap_cfg = build_test_auth_settings(
        SIGNUP_DAILY_EMAIL_CAP=2,
        SIGNUP_DAILY_IP_CAP=25,
    )
    app.dependency_overrides[get_settings] = lambda: email_cap_cfg
    email = "capped.email@example.com"

    resp1 = await client.post(
        "/api/v1/auth/signup/start",
        json={"display_name": "Cap User", "email": email, "password": "StrongPassword123!"},
        headers={"X-Forwarded-For": "198.51.100.1"},
    )
    assert resp1.status_code == 200

    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE signup_challenges SET resend_available_at = NOW() - INTERVAL '1 second' WHERE email = $1;",
            email,
        )
    resp2 = await client.post(
        "/api/v1/auth/signup/resend",
        json={"email": email},
        headers={"X-Forwarded-For": "198.51.100.1"},
    )
    assert resp2.status_code == 200

    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE signup_challenges SET resend_available_at = NOW() - INTERVAL '1 second' WHERE email = $1;",
            email,
        )
    resp3 = await client.post(
        "/api/v1/auth/signup/resend",
        json={"email": email},
        headers={"X-Forwarded-For": "198.51.100.1"},
    )
    assert resp3.status_code == 429
    assert _extract_error_fields(resp3)["code"] == "DAILY_SEND_LIMIT_EXCEEDED"

    # Test per-IP cap across distinct emails
    ip_cap_cfg = build_test_auth_settings(
        SIGNUP_DAILY_EMAIL_CAP=10,
        SIGNUP_DAILY_IP_CAP=2,
    )
    app.dependency_overrides[get_settings] = lambda: ip_cap_cfg
    shared_ip = "203.0.113.77"

    for idx in range(2):
        r = await client.post(
            "/api/v1/auth/signup/start",
            json={
                "display_name": f"IP User {idx}",
                "email": f"ipuser{idx}@example.com",
                "password": "StrongPassword123!",
            },
            headers={"X-Forwarded-For": shared_ip},
        )
        assert r.status_code == 200

    capped_ip_resp = await client.post(
        "/api/v1/auth/signup/start",
        json={
            "display_name": "IP User 2",
            "email": "ipuser2@example.com",
            "password": "StrongPassword123!",
        },
        headers={"X-Forwarded-For": shared_ip},
    )
    assert capped_ip_resp.status_code == 429
    assert _extract_error_fields(capped_ip_resp)["code"] == "DAILY_SEND_LIMIT_EXCEEDED"


@pytest.mark.asyncio
async def test_signup_verify_wrong_otp_locks_out_after_max_attempts_until_resend(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    fake_email_service: FakeEmailService,
) -> None:
    """Wrong OTPs decrement attempts_remaining and lock out after SIGNUP_MAX_VERIFY_ATTEMPTS."""
    cfg = build_test_auth_settings()
    app.dependency_overrides[get_settings] = lambda: cfg
    email = "attempts@example.com"

    start_resp = await client.post(
        "/api/v1/auth/signup/start",
        json={"display_name": "Attempt User", "email": email, "password": "StrongPassword123!"},
    )
    assert start_resp.status_code == 200
    real_otp = fake_email_service.otp_emails[0]["otp_code"]
    wrong_otp = "000000" if real_otp != "000000" else "999999"

    for attempt in range(1, cfg.SIGNUP_MAX_VERIFY_ATTEMPTS):
        resp = await client.post(
            "/api/v1/auth/signup/verify",
            json={"email": email, "code": wrong_otp},
        )
        assert resp.status_code == 400
        err = _extract_error_fields(resp)
        assert err["code"] == "OTP_INVALID"
        assert err["attempts_remaining"] == cfg.SIGNUP_MAX_VERIFY_ATTEMPTS - attempt

    # 5th failed attempt triggers lockout
    max_resp = await client.post(
        "/api/v1/auth/signup/verify",
        json={"email": email, "code": wrong_otp},
    )
    assert max_resp.status_code == 429
    assert _extract_error_fields(max_resp)["code"] == "OTP_MAX_ATTEMPTS"

    # Even the correct OTP is rejected after max attempts until resend
    locked_correct_resp = await client.post(
        "/api/v1/auth/signup/verify",
        json={"email": email, "code": real_otp},
    )
    assert locked_correct_resp.status_code == 429
    assert _extract_error_fields(locked_correct_resp)["code"] == "OTP_MAX_ATTEMPTS"

    # Resend creates a fresh challenge and allows verification
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE signup_challenges SET resend_available_at = NOW() - INTERVAL '1 second' WHERE email = $1;",
            email,
        )
    resend_resp = await client.post("/api/v1/auth/signup/resend", json={"email": email})
    assert resend_resp.status_code == 200
    fresh_otp = fake_email_service.otp_emails[1]["otp_code"]

    ok_resp = await client.post(
        "/api/v1/auth/signup/verify",
        json={"email": email, "code": fresh_otp},
    )
    assert ok_resp.status_code == 200


@pytest.mark.asyncio
async def test_signup_verify_expired_otp_returns_400(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    fake_email_service: FakeEmailService,
) -> None:
    """Expired OTP verification returns 400 OTP_EXPIRED without creating a user."""
    cfg = build_test_auth_settings()
    app.dependency_overrides[get_settings] = lambda: cfg
    email = "expired@example.com"

    await client.post(
        "/api/v1/auth/signup/start",
        json={"display_name": "Expired User", "email": email, "password": "StrongPassword123!"},
    )
    otp_code = fake_email_service.otp_emails[0]["otp_code"]

    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE signup_challenges SET expires_at = NOW() - INTERVAL '1 minute' WHERE email = $1;",
            email,
        )

    resp = await client.post(
        "/api/v1/auth/signup/verify",
        json={"email": email, "code": otp_code},
    )
    assert resp.status_code == 400
    assert _extract_error_fields(resp)["code"] == "OTP_EXPIRED"


@pytest.mark.asyncio
async def test_signup_verify_provisions_account_outbox_and_full_session_lifecycle(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    fake_email_service: FakeEmailService,
) -> None:
    """Valid OTP provisions user, workspace, credentials, welcome email, and working session."""
    cfg = build_test_auth_settings()
    app.dependency_overrides[get_settings] = lambda: cfg
    email = "newbie@example.com"
    password = "CorrectHorseBatteryStaple!"

    await client.post(
        "/api/v1/auth/signup/start",
        json={"display_name": "Newbie", "email": email, "password": password},
    )
    otp_code = fake_email_service.otp_emails[0]["otp_code"]

    verify_resp = await client.post(
        "/api/v1/auth/signup/verify",
        json={"email": email, "code": otp_code},
    )
    assert verify_resp.status_code == 200
    token_body = verify_resp.json()
    assert token_body["token_type"] == "bearer"
    assert token_body["user"]["email"] == email
    assert token_body["workspace"]["name"] == "Personal"
    assert token_body["workspace"]["role"] == "owner"

    refresh_morsel = _extract_set_cookie(verify_resp, "wikime_refresh")
    assert refresh_morsel is not None and refresh_morsel.value
    assert refresh_morsel["httponly"] is True

    async with db_pool.acquire() as conn:
        user_row = await conn.fetchrow("SELECT * FROM users WHERE email = $1;", email)
        assert user_row is not None
        assert user_row["email_verified_at"] is not None

        cred_hash = await conn.fetchval(
            "SELECT password_hash FROM user_credentials WHERE user_id = $1;",
            user_row["id"],
        )
        assert cred_hash is not None and cred_hash.startswith("$argon2id$")

        outbox_rows = await conn.fetch(
            "SELECT * FROM email_outbox WHERE user_id = $1;",
            user_row["id"],
        )
        assert len(outbox_rows) == 1
        assert outbox_rows[0]["event_key"] == f"welcome:{user_row['id']}"
        assert outbox_rows[0]["delivery_status"] == "accepted"
        assert outbox_rows[0]["provider_delivery_status"] == "accepted"
        assert outbox_rows[0]["accepted_at"] is not None
        assert outbox_rows[0]["resend_message_id"]

    assert len(fake_email_service.welcome_emails) == 1

    # Verify /me, /refresh, /logout, and subsequent password /login
    me_resp = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token_body['access_token']}"},
    )
    assert me_resp.status_code == 200
    assert me_resp.json()["user"]["email"] == email

    refresh_resp = await client.post(
        "/api/v1/auth/refresh",
        cookies={"wikime_refresh": refresh_morsel.value},
    )
    assert refresh_resp.status_code == 200
    rotated_cookie = _extract_set_cookie(refresh_resp, "wikime_refresh").value
    assert rotated_cookie != refresh_morsel.value

    logout_resp = await client.post(
        "/api/v1/auth/logout",
        cookies={"wikime_refresh": rotated_cookie},
    )
    assert logout_resp.status_code == 200

    login_resp = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login_resp.status_code == 200
    assert login_resp.json()["user"]["email"] == email


@pytest.mark.asyncio
async def test_signup_verify_welcome_failure_still_succeeds_and_retries_outbox(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    fake_email_service: FakeEmailService,
) -> None:
    """Welcome email failure does not abort signup and retries cleanly via email_outbox."""
    cfg = build_test_auth_settings()
    app.dependency_overrides[get_settings] = lambda: cfg
    email = "outbox.retry@example.com"

    await client.post(
        "/api/v1/auth/signup/start",
        json={"display_name": "Outbox Retry", "email": email, "password": "StrongPassword123!"},
    )
    otp_code = fake_email_service.otp_emails[0]["otp_code"]

    fake_email_service.fail_welcome = True
    verify_resp = await client.post(
        "/api/v1/auth/signup/verify",
        json={"email": email, "code": otp_code},
    )
    assert verify_resp.status_code == 200
    assert _extract_set_cookie(verify_resp, "wikime_refresh") is not None

    async with db_pool.acquire() as conn:
        user_id = await conn.fetchval("SELECT id FROM users WHERE email = $1;", email)
        outbox = await conn.fetchrow(
            "SELECT * FROM email_outbox WHERE user_id = $1;",
            user_id,
        )
        assert outbox is not None
        assert outbox["delivery_status"] == "failed"
        assert outbox["attempt_count"] == 1
        assert outbox["resend_message_id"] is None

        # Retry after clearing failure and making entry due
        fake_email_service.fail_welcome = False
        await conn.execute(
            "UPDATE email_outbox SET next_attempt_at = NOW() - INTERVAL '1 second' WHERE id = $1;",
            outbox["id"],
        )
        delivered = await retry_pending_outbox_emails(conn, fake_email_service, cfg)
        assert delivered == 1

        outbox_after = await conn.fetch(
            "SELECT * FROM email_outbox WHERE user_id = $1;",
            user_id,
        )
        assert len(outbox_after) == 1
        assert outbox_after[0]["delivery_status"] == "accepted"
        assert outbox_after[0]["provider_delivery_status"] == "accepted"
        assert outbox_after[0]["attempt_count"] == 2
        assert outbox_after[0]["resend_message_id"]
        assert await conn.fetchval("SELECT COUNT(*) FROM users WHERE email = $1;", email) == 1


@pytest.mark.asyncio
async def test_signup_verify_concurrent_requests_create_strictly_one_account(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    fake_email_service: FakeEmailService,
) -> None:
    """Concurrent /signup/verify calls atomically grant one 200 and one 409 EMAIL_ALREADY_EXISTS."""
    cfg = build_test_auth_settings()
    app.dependency_overrides[get_settings] = lambda: cfg
    email = "race@example.com"

    await client.post(
        "/api/v1/auth/signup/start",
        json={"display_name": "Race User", "email": email, "password": "StrongPassword123!"},
    )
    otp_code = fake_email_service.otp_emails[0]["otp_code"]

    resp_a, resp_b = await asyncio.gather(
        client.post("/api/v1/auth/signup/verify", json={"email": email, "code": otp_code}),
        client.post("/api/v1/auth/signup/verify", json={"email": email, "code": otp_code}),
    )

    statuses = sorted([resp_a.status_code, resp_b.status_code])
    assert statuses == [200, 409]
    conflict_resp = resp_a if resp_a.status_code == 409 else resp_b
    assert _extract_error_fields(conflict_resp)["code"] == "EMAIL_ALREADY_EXISTS"

    async with db_pool.acquire() as conn:
        assert await conn.fetchval("SELECT COUNT(*) FROM users WHERE email = $1;", email) == 1
        assert await conn.fetchval("SELECT COUNT(*) FROM workspaces;") == 1
        assert await conn.fetchval("SELECT COUNT(*) FROM email_outbox;") == 1


# ---------------------------------------------------------------------------
# Google OIDC & GitHub OAuth Flows
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_oauth_start_sets_state_cookie_and_pkce_redirect(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    oauth_harness: OAuthTestHarness,
) -> None:
    """GET /oauth/{provider}/start stores PKCE + nonce state and redirects with expected scopes."""
    cfg = build_test_auth_settings()

    google_start = await client.get(
        "/api/v1/auth/oauth/google/start",
        follow_redirects=False,
    )
    google_loc, google_q = _parse_redirect(google_start)
    assert google_loc.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert google_q["redirect_uri"] == cfg.GOOGLE_REDIRECT_URI
    assert google_q["scope"] == "openid email profile"
    assert google_q["code_challenge_method"] == "S256"
    assert google_q["nonce"]
    assert _extract_set_cookie(google_start, "wikime_oauth_state") is not None

    github_start = await client.get(
        "/api/v1/auth/oauth/github/start",
        follow_redirects=False,
    )
    github_loc, github_q = _parse_redirect(github_start)
    assert github_loc.startswith("https://github.com/login/oauth/authorize?")
    assert github_q["redirect_uri"] == cfg.GITHUB_REDIRECT_URI
    assert "user:email" in github_q["scope"].split()
    assert github_q["code_challenge_method"] == "S256"
    assert _extract_set_cookie(github_start, "wikime_oauth_state") is not None

    async with db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT provider, intent, nonce, code_verifier FROM oauth_states;")
        by_provider = {r["provider"]: r for r in rows}
        assert set(by_provider.keys()) == {"google", "github"}
        assert by_provider["google"]["intent"] == "authenticate"
        assert by_provider["google"]["nonce"] == google_q["nonce"]
        assert by_provider["google"]["code_verifier"]
        assert by_provider["github"]["intent"] == "authenticate"
        assert by_provider["github"]["code_verifier"]


@pytest.mark.asyncio
async def test_google_oauth_signup_creates_passwordless_user_and_one_use_exchange(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    fake_email_service: FakeEmailService,
    oauth_harness: OAuthTestHarness,
) -> None:
    """Google OIDC signup creates passwordless account, welcome email, and one-use exchange code."""
    oauth_harness.google_sub = "google-oidc-sub-777"
    oauth_harness.google_email = "ada.google@example.com"
    oauth_harness.google_name = "Ada Google"

    start_resp = await client.get("/api/v1/auth/oauth/google/start", follow_redirects=False)
    _, start_q = _parse_redirect(start_resp)
    oauth_harness.google_nonce = start_q["nonce"]

    callback_resp = await client.get(
        "/api/v1/auth/oauth/google/callback",
        params={"code": "google-code-777", "state": start_q["state"]},
        follow_redirects=False,
    )
    callback_loc, callback_q = _parse_redirect(callback_resp)
    assert callback_loc.startswith("https://wikime.dev/auth/callback?")
    assert callback_q["provider"] == "google"
    assert callback_q["intent"] == "authenticate"
    assert "access_token" not in callback_loc
    assert "refresh_token" not in callback_loc
    assert "id_token" not in callback_loc
    assert _extract_set_cookie(callback_resp, "wikime_refresh") is None

    exchange_code = callback_q["code"]
    exchange_resp = await client.post(
        "/api/v1/auth/oauth/exchange",
        json={"code": exchange_code},
    )
    assert exchange_resp.status_code == 200
    token_body = exchange_resp.json()
    assert token_body["user"]["email"] == "ada.google@example.com"
    assert token_body["workspace"]["name"] == "Personal"
    assert _extract_set_cookie(exchange_resp, "wikime_refresh") is not None

    # Replaying the same exchange code must fail with 401
    replay_resp = await client.post(
        "/api/v1/auth/oauth/exchange",
        json={"code": exchange_code},
    )
    assert replay_resp.status_code == 401

    assert len(oauth_harness.google_token_requests) == 1
    assert oauth_harness.google_token_requests[0]["code_verifier"]
    assert len(fake_email_service.welcome_emails) == 1

    async with db_pool.acquire() as conn:
        user_id = await conn.fetchval(
            "SELECT id FROM users WHERE email = $1;",
            "ada.google@example.com",
        )
        assert user_id is not None
        assert (
            await conn.fetchval("SELECT COUNT(*) FROM user_credentials WHERE user_id = $1;", user_id)
            == 0
        )
        ident = await conn.fetchrow(
            "SELECT provider, provider_subject FROM oauth_identities WHERE user_id = $1;",
            user_id,
        )
        assert ident["provider"] == "google"
        assert ident["provider_subject"] == "google-oidc-sub-777"
        assert (
            await conn.fetchval(
                "SELECT delivery_status FROM email_outbox WHERE user_id = $1;",
                user_id,
            )
            == "accepted"
        )


@pytest.mark.asyncio
async def test_github_oauth_signup_email_selection_and_immutable_id_relogin(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    fake_email_service: FakeEmailService,
    oauth_harness: OAuthTestHarness,
) -> None:
    """GitHub selects non-noreply verified email and matches immutable numeric id across handle changes."""
    oauth_harness.github_id = 5551234
    oauth_harness.github_login = "original_handle"
    oauth_harness.github_name = "GitHub User"
    oauth_harness.github_emails = [
        {"email": "unverified-primary@example.com", "primary": True, "verified": False},
        {"email": "5551234+original@users.noreply.github.com", "primary": False, "verified": True},
        {"email": "real.builder@example.com", "primary": False, "verified": True},
    ]

    first_exchange, _ = await _complete_oauth_auth_flow(
        client,
        oauth_harness,
        "github",
        code="gh-code-1",
    )
    assert first_exchange.status_code == 200
    first_user_id = first_exchange.json()["user"]["id"]
    assert first_exchange.json()["user"]["email"] == "real.builder@example.com"
    assert len(fake_email_service.welcome_emails) == 1

    # Simulate GitHub login handle and primary email changing later while numeric id stays constant
    oauth_harness.github_login = "renamed_handle"
    oauth_harness.github_emails = [
        {"email": "changed.email@example.com", "primary": True, "verified": True},
    ]

    second_exchange, _ = await _complete_oauth_auth_flow(
        client,
        oauth_harness,
        "github",
        code="gh-code-2",
    )
    assert second_exchange.status_code == 200
    assert second_exchange.json()["user"]["id"] == first_user_id
    assert len(fake_email_service.welcome_emails) == 1

    async with db_pool.acquire() as conn:
        assert await conn.fetchval("SELECT COUNT(*) FROM users;") == 1
        assert await conn.fetchval("SELECT COUNT(*) FROM email_outbox;") == 1
        assert (
            await conn.fetchval("SELECT provider_subject FROM oauth_identities;")
            == "5551234"
        )


@pytest.mark.asyncio
async def test_oauth_callback_rejects_invalid_missing_cookie_and_replayed_state(
    client: AsyncClient,
    oauth_harness: OAuthTestHarness,
) -> None:
    """Callback rejects invalid state, missing browser state cookie, and replayed state."""
    # Invalid state parameter
    invalid_resp = await client.get(
        "/api/v1/auth/oauth/google/callback",
        params={"code": "code-1", "state": "not-a-valid-state"},
        follow_redirects=False,
    )
    _, invalid_q = _parse_redirect(invalid_resp)
    assert invalid_q["error"] == "invalid_state"

    # Missing browser state cookie
    start_resp = await client.get("/api/v1/auth/oauth/google/start", follow_redirects=False)
    _, start_q = _parse_redirect(start_resp)
    oauth_harness.google_nonce = start_q["nonce"]

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="https://testserver",
    ) as cookieless_client:
        missing_cookie_resp = await cookieless_client.get(
            "/api/v1/auth/oauth/google/callback",
            params={"code": "code-2", "state": start_q["state"]},
            follow_redirects=False,
        )
        _, missing_q = _parse_redirect(missing_cookie_resp)
        assert missing_q["error"] == "invalid_state"

    # Valid state works once, then replay fails with invalid_state
    fresh_start = await client.get("/api/v1/auth/oauth/github/start", follow_redirects=False)
    _, fresh_q = _parse_redirect(fresh_start)
    state_cookie = _extract_set_cookie(fresh_start, "wikime_oauth_state").value

    ok_cb = await client.get(
        "/api/v1/auth/oauth/github/callback",
        params={"code": "code-3", "state": fresh_q["state"]},
        cookies={"wikime_oauth_state": state_cookie},
        follow_redirects=False,
    )
    _, ok_q = _parse_redirect(ok_cb)
    assert "code" in ok_q

    replay_cb = await client.get(
        "/api/v1/auth/oauth/github/callback",
        params={"code": "code-3", "state": fresh_q["state"]},
        cookies={"wikime_oauth_state": state_cookie},
        follow_redirects=False,
    )
    _, replay_q = _parse_redirect(replay_cb)
    assert replay_q["error"] == "invalid_state"


@pytest.mark.asyncio
async def test_oauth_callback_provider_consent_refusal(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    oauth_harness: OAuthTestHarness,
) -> None:
    """Provider ?error=access_denied redirects with oauth_access_denied and creates no user."""
    start_resp = await client.get("/api/v1/auth/oauth/google/start", follow_redirects=False)
    _, start_q = _parse_redirect(start_resp)

    cb_resp = await client.get(
        "/api/v1/auth/oauth/google/callback",
        params={"error": "access_denied", "state": start_q["state"]},
        follow_redirects=False,
    )
    _, cb_q = _parse_redirect(cb_resp)
    assert cb_q["error"] == "oauth_access_denied"

    async with db_pool.acquire() as conn:
        assert await conn.fetchval("SELECT COUNT(*) FROM users;") == 0


@pytest.mark.asyncio
async def test_oauth_callback_rejects_unverified_email_for_google_and_github(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    oauth_harness: OAuthTestHarness,
) -> None:
    """Unverified Google or GitHub emails redirect with unverified_email and create no account."""
    oauth_harness.google_email_verified = False
    g_start = await client.get("/api/v1/auth/oauth/google/start", follow_redirects=False)
    _, g_start_q = _parse_redirect(g_start)
    oauth_harness.google_nonce = g_start_q["nonce"]

    g_cb = await client.get(
        "/api/v1/auth/oauth/google/callback",
        params={"code": "g-unverified", "state": g_start_q["state"]},
        follow_redirects=False,
    )
    _, g_cb_q = _parse_redirect(g_cb)
    assert g_cb_q["error"] == "unverified_email"

    oauth_harness.github_emails = [
        {"email": "unverified@example.com", "primary": True, "verified": False},
    ]
    gh_start = await client.get("/api/v1/auth/oauth/github/start", follow_redirects=False)
    _, gh_start_q = _parse_redirect(gh_start)

    gh_cb = await client.get(
        "/api/v1/auth/oauth/github/callback",
        params={"code": "gh-unverified", "state": gh_start_q["state"]},
        follow_redirects=False,
    )
    _, gh_cb_q = _parse_redirect(gh_cb)
    assert gh_cb_q["error"] == "unverified_email"

    async with db_pool.acquire() as conn:
        assert await conn.fetchval("SELECT COUNT(*) FROM users;") == 0


@pytest.mark.asyncio
async def test_oauth_callback_refuses_email_collision_without_autolink(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    oauth_harness: OAuthTestHarness,
) -> None:
    """Existing-email OAuth sign-in refuses silent auto-linking and returns email_collision."""
    oauth_harness.google_email = seeded_user["email"]
    oauth_harness.google_sub = "collision-sub-999"

    start_resp = await client.get("/api/v1/auth/oauth/google/start", follow_redirects=False)
    _, start_q = _parse_redirect(start_resp)
    oauth_harness.google_nonce = start_q["nonce"]

    cb_resp = await client.get(
        "/api/v1/auth/oauth/google/callback",
        params={"code": "collision-code", "state": start_q["state"]},
        follow_redirects=False,
    )
    _, cb_q = _parse_redirect(cb_resp)
    assert cb_q["error"] == "email_collision"

    async with db_pool.acquire() as conn:
        assert await conn.fetchval("SELECT COUNT(*) FROM oauth_identities;") == 0
        assert await conn.fetchval("SELECT COUNT(*) FROM users;") == 1


@pytest.mark.asyncio
async def test_oauth_explicit_linking_and_conflict_rejection(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    fake_email_service: FakeEmailService,
    oauth_harness: OAuthTestHarness,
) -> None:
    """Explicit authenticated linking binds provider to user and rejects cross-user conflicts."""
    login_resp = await client.post(
        "/api/v1/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    owner_token = login_resp.json()["access_token"]

    oauth_harness.google_sub = "shared-google-sub-1"
    oauth_harness.google_email = "owner.gmail@gmail.com"

    link_start = await client.post(
        "/api/v1/auth/oauth/google/link/start",
        headers={"Authorization": f"Bearer {owner_token}"},
    )
    assert link_start.status_code == 200
    auth_url = link_start.json()["authorization_url"]
    auth_q = {k: v[0] for k, v in parse_qs(urlparse(auth_url).query).items() if v}
    oauth_harness.google_nonce = auth_q["nonce"]

    link_cb = await client.get(
        "/api/v1/auth/oauth/google/callback",
        params={"code": "link-code-1", "state": auth_q["state"]},
        follow_redirects=False,
    )
    _, link_cb_q = _parse_redirect(link_cb)
    assert link_cb_q["provider"] == "google"
    assert link_cb_q["intent"] == "link"

    exchange_resp = await client.post(
        "/api/v1/auth/oauth/exchange",
        json={"code": link_cb_q["code"]},
    )
    assert exchange_resp.status_code == 200
    assert exchange_resp.json()["user"]["id"] == str(seeded_user["user_id"])

    # Create a second user via GitHub and try to link the already-linked Google identity
    oauth_harness.github_id = 888999
    oauth_harness.github_emails = [
        {"email": "second.user@example.com", "primary": True, "verified": True},
    ]
    second_exchange, _ = await _complete_oauth_auth_flow(
        client,
        oauth_harness,
        "github",
        code="second-gh-code",
    )
    second_token = second_exchange.json()["access_token"]

    conflict_link_start = await client.post(
        "/api/v1/auth/oauth/google/link/start",
        headers={"Authorization": f"Bearer {second_token}"},
    )
    assert conflict_link_start.status_code == 200
    conflict_url = conflict_link_start.json()["authorization_url"]
    conflict_q = {k: v[0] for k, v in parse_qs(urlparse(conflict_url).query).items() if v}
    oauth_harness.google_nonce = conflict_q["nonce"]

    conflict_cb = await client.get(
        "/api/v1/auth/oauth/google/callback",
        params={"code": "link-code-conflict", "state": conflict_q["state"]},
        follow_redirects=False,
    )
    _, conflict_cb_q = _parse_redirect(conflict_cb)
    assert conflict_cb_q["error"] == "identity_already_linked"

    async with db_pool.acquire() as conn:
        linked_owner = await conn.fetchval(
            "SELECT user_id FROM oauth_identities WHERE provider = 'google' AND provider_subject = $1;",
            "shared-google-sub-1",
        )
        assert linked_owner == seeded_user["user_id"]


@pytest.mark.asyncio
async def test_identities_list_and_unlink_last_method_protection(
    client: AsyncClient,
    seeded_user: dict[str, Any],
    fake_email_service: FakeEmailService,
    oauth_harness: OAuthTestHarness,
) -> None:
    """GET/DELETE /identities enforces last-sign-in-method protection across password/OAuth users."""
    # 1. Password + Google user: can_unlink=True, unlinking succeeds, password login still works
    login_resp = await client.post(
        "/api/v1/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    owner_token = login_resp.json()["access_token"]

    oauth_harness.google_sub = "owner-google-sub"
    oauth_harness.google_email = "owner.linked@gmail.com"
    link_start = await client.post(
        "/api/v1/auth/oauth/google/link/start",
        headers={"Authorization": f"Bearer {owner_token}"},
    )
    link_q = {
        k: v[0]
        for k, v in parse_qs(urlparse(link_start.json()["authorization_url"]).query).items()
        if v
    }
    oauth_harness.google_nonce = link_q["nonce"]
    link_cb = await client.get(
        "/api/v1/auth/oauth/google/callback",
        params={"code": "owner-link-1", "state": link_q["state"]},
        follow_redirects=False,
    )
    _, link_cb_q = _parse_redirect(link_cb)
    await client.post("/api/v1/auth/oauth/exchange", json={"code": link_cb_q["code"]})

    ident_resp = await client.get(
        "/api/v1/auth/identities",
        headers={"Authorization": f"Bearer {owner_token}"},
    )
    assert ident_resp.status_code == 200
    ident_body = ident_resp.json()
    assert ident_body["has_password"] is True
    assert len(ident_body["identities"]) == 1
    assert ident_body["identities"][0]["provider"] == "google"
    assert ident_body["identities"][0]["can_unlink"] is True

    unlink_resp = await client.delete(
        "/api/v1/auth/identities/google",
        headers={"Authorization": f"Bearer {owner_token}"},
    )
    assert unlink_resp.status_code == 200
    assert unlink_resp.json()["identities"] == []

    # Password login still works
    relogin_resp = await client.post(
        "/api/v1/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    assert relogin_resp.status_code == 200

    # 2. Passwordless Google-only user: can_unlink=False, DELETE returns 400 LAST_SIGN_IN_METHOD
    oauth_harness.google_sub = "passwordless-google-sub"
    oauth_harness.google_email = "passwordless@example.com"
    g_exchange, _ = await _complete_oauth_auth_flow(
        client,
        oauth_harness,
        "google",
        code="pwless-g-1",
    )
    pwless_token = g_exchange.json()["access_token"]

    pwless_ident = await client.get(
        "/api/v1/auth/identities",
        headers={"Authorization": f"Bearer {pwless_token}"},
    )
    assert pwless_ident.status_code == 200
    pwless_body = pwless_ident.json()
    assert pwless_body["has_password"] is False
    assert pwless_body["identities"][0]["can_unlink"] is False

    blocked_unlink = await client.delete(
        "/api/v1/auth/identities/google",
        headers={"Authorization": f"Bearer {pwless_token}"},
    )
    assert blocked_unlink.status_code == 400
    assert _extract_error_fields(blocked_unlink)["code"] == "LAST_SIGN_IN_METHOD"

    # 3. Passwordless Google + GitHub user: both can_unlink=True, unlinking one locks the remaining
    oauth_harness.github_id = 314159
    oauth_harness.github_emails = [
        {"email": "passwordless@example.com", "primary": True, "verified": True},
    ]
    gh_link_start = await client.post(
        "/api/v1/auth/oauth/github/link/start",
        headers={"Authorization": f"Bearer {pwless_token}"},
    )
    assert gh_link_start.status_code == 200
    gh_link_q = {
        k: v[0]
        for k, v in parse_qs(urlparse(gh_link_start.json()["authorization_url"]).query).items()
        if v
    }
    gh_link_cb = await client.get(
        "/api/v1/auth/oauth/github/callback",
        params={"code": "gh-link-1", "state": gh_link_q["state"]},
        follow_redirects=False,
    )
    _, gh_link_cb_q = _parse_redirect(gh_link_cb)
    await client.post("/api/v1/auth/oauth/exchange", json={"code": gh_link_cb_q["code"]})

    both_ident = await client.get(
        "/api/v1/auth/identities",
        headers={"Authorization": f"Bearer {pwless_token}"},
    )
    assert both_ident.status_code == 200
    both_items = both_ident.json()["identities"]
    assert len(both_items) == 2
    assert all(item["can_unlink"] is True for item in both_items)

    unlink_google = await client.delete(
        "/api/v1/auth/identities/google",
        headers={"Authorization": f"Bearer {pwless_token}"},
    )
    assert unlink_google.status_code == 200
    remaining = unlink_google.json()["identities"]
    assert len(remaining) == 1
    assert remaining[0]["provider"] == "github"
    assert remaining[0]["can_unlink"] is False

    unlink_last_github = await client.delete(
        "/api/v1/auth/identities/github",
        headers={"Authorization": f"Bearer {pwless_token}"},
    )
    assert unlink_last_github.status_code == 400
    assert _extract_error_fields(unlink_last_github)["code"] == "LAST_SIGN_IN_METHOD"


# ---------------------------------------------------------------------------
# Public Capabilities & Email Service Unit Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_email_signup_capability_requires_configured_resend() -> None:
    disabled = build_test_auth_settings(RESEND_ENABLED=False, RESEND_API_KEY="")
    response = await get_auth_capabilities(Response(), disabled)
    assert response.email_signup.enabled is False

    enabled = build_test_auth_settings()
    response = await get_auth_capabilities(Response(), enabled)
    assert response.email_signup.enabled is True


@pytest.mark.asyncio
async def test_unconfigured_resend_hides_signup_and_rejects_challenges(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    fake_email_service: FakeEmailService,
) -> None:
    """An unavailable email provider must not advertise or create signup challenges."""
    cfg = build_test_auth_settings(RESEND_ENABLED=False, RESEND_API_KEY="")
    app.dependency_overrides[get_settings] = lambda: cfg

    capabilities = await client.get("/api/v1/auth/capabilities")
    assert capabilities.status_code == 200
    assert capabilities.json()["email_signup"] == {"enabled": False}

    start = await client.post(
        "/api/v1/auth/signup/start",
        json={
            "display_name": "Ada Lovelace",
            "email": "ada@example.com",
            "password": "CorrectHorseBatteryStaple!",
        },
    )
    resend_response = await client.post(
        "/api/v1/auth/signup/resend", json={"email": "ada@example.com"}
    )
    assert start.status_code == resend_response.status_code == 503
    assert start.json()["code"] == resend_response.json()["code"] == "EMAIL_DELIVERY_FAILED"
    assert fake_email_service.otp_emails == []
    async with db_pool.acquire() as conn:
        assert await conn.fetchval("SELECT COUNT(*) FROM signup_challenges") == 0


@pytest.mark.asyncio
async def test_auth_capabilities_endpoint_reflects_providers_and_hides_secrets(
    client: AsyncClient,
) -> None:
    """GET /api/v1/auth/capabilities returns non-secret flags with Cache-Control: no-store."""
    disabled_cfg = build_test_auth_settings(
        GOOGLE_OAUTH_ENABLED=False,
        GITHUB_OAUTH_ENABLED=False,
    )
    app.dependency_overrides[get_settings] = lambda: disabled_cfg

    resp_none = await client.get("/api/v1/auth/capabilities")
    assert resp_none.status_code == 200
    assert resp_none.headers.get("cache-control") == "no-store"
    assert resp_none.json() == {
        "email_signup": {"enabled": True},
        "oauth": {"google": {"enabled": False}, "github": {"enabled": False}},
    }

    google_only_cfg = build_test_auth_settings(
        GOOGLE_OAUTH_ENABLED=True,
        GITHUB_OAUTH_ENABLED=False,
    )
    app.dependency_overrides[get_settings] = lambda: google_only_cfg

    resp_google = await client.get("/api/v1/auth/capabilities")
    assert resp_google.status_code == 200
    assert resp_google.headers.get("cache-control") == "no-store"
    assert resp_google.json() == {
        "email_signup": {"enabled": True},
        "oauth": {"google": {"enabled": True}, "github": {"enabled": False}},
    }

    both_cfg = build_test_auth_settings(
        GOOGLE_OAUTH_ENABLED=True,
        GITHUB_OAUTH_ENABLED=True,
    )
    app.dependency_overrides[get_settings] = lambda: both_cfg

    resp_both = await client.get("/api/v1/auth/capabilities")
    assert resp_both.status_code == 200
    raw_text = resp_both.text
    assert resp_both.json() == {
        "email_signup": {"enabled": True},
        "oauth": {"google": {"enabled": True}, "github": {"enabled": True}},
    }
    for secret in (
        both_cfg.GOOGLE_CLIENT_ID,
        both_cfg.GOOGLE_CLIENT_SECRET,
        both_cfg.GITHUB_CLIENT_ID,
        both_cfg.GITHUB_CLIENT_SECRET,
        both_cfg.RESEND_API_KEY,
        both_cfg.RESEND_FROM_EMAIL,
        both_cfg.RESEND_WELCOME_FROM_EMAIL,
    ):
        assert secret not in raw_text


@pytest.mark.asyncio
async def test_resend_email_service_renders_escaped_html_text_and_idempotency_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ResendEmailService sends OTP and Welcome from distinct senders with OLED HTML and status lookup."""
    mock_send_async = AsyncMock(return_value={"id": "re_unit_msg_1"})
    mock_get_async = AsyncMock(return_value={"id": "re_unit_msg_1", "last_event": "delivered"})
    monkeypatch.setattr(resend.Emails, "send_async", mock_send_async)
    monkeypatch.setattr(resend.Emails, "get_async", mock_get_async)

    cfg = build_test_auth_settings()
    service = ResendEmailService(cfg)

    otp_msg_id = await service.send_signup_otp(
        to_email="ada@example.com",
        display_name='<Ada & "Bob">',
        otp_code="654321",
        expires_minutes=10,
        idempotency_key="otp-idem-123",
    )
    assert otp_msg_id == "re_unit_msg_1"

    otp_call = mock_send_async.call_args_list[0]
    otp_params = otp_call.args[0]
    otp_options = otp_call.kwargs["options"]
    assert otp_params["from"] == "WikiMe <no-reply@wikime.dev>"
    assert otp_params["to"] == ["ada@example.com"]
    assert "654321" in otp_params["html"]
    assert "654321" in otp_params["text"]
    assert "10 minutes" in otp_params["html"]
    assert "10 minutes" in otp_params["text"]
    assert "#000000" in otp_params["html"]
    assert "#0d0d10" in otp_params["html"]
    assert "#3b82f6" in otp_params["html"]
    assert "#22c55e" in otp_params["html"]
    assert "&lt;Ada &amp; &quot;Bob&quot;&gt;" in otp_params["html"]
    assert "<Ada" not in otp_params["html"]
    assert otp_options == {"idempotency_key": "otp-idem-123"}

    welcome_msg_id = await service.send_welcome_email(
        to_email="ada@example.com",
        display_name='<script>alert(1)</script>',
        dashboard_url="https://wikime.dev/chat",
        idempotency_key="welcome:user-1",
    )
    assert welcome_msg_id == "re_unit_msg_1"

    welcome_call = mock_send_async.call_args_list[1]
    welcome_params = welcome_call.args[0]
    welcome_options = welcome_call.kwargs["options"]
    assert welcome_params["from"] == "WikiMe <welcome-no-reply@wikime.dev>"
    assert welcome_params["to"] == ["ada@example.com"]
    assert "https://wikime.dev/chat" in welcome_params["html"]
    assert "https://wikime.dev/chat" in welcome_params["text"]
    assert "#000000" in welcome_params["html"]
    assert "#0d0d10" in welcome_params["html"]
    assert "#3b82f6" in welcome_params["html"]
    assert "#22c55e" in welcome_params["html"]
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in welcome_params["html"]
    assert "<script>" not in welcome_params["html"]
    assert welcome_options == {"idempotency_key": "welcome:user-1"}

    delivery_status = await service.get_email_delivery_status(message_id="re_unit_msg_1")
    assert delivery_status == "delivered"
    mock_get_async.assert_awaited_once_with("re_unit_msg_1")
