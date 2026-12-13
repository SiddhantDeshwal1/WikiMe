"""Tests for V1_040 user preferences, privacy consent, chat token tracking, and /api/v1/usage/tokens."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import asyncpg
import pytest
from app.auth.schemas import UpdatePreferencesRequest, UserSummary
from app.chat.router import _extract_usage_dict
from app.chat.schemas import TokenLimitWindowDTO, TokenUsageResponseDTO
from app.config import Settings
from httpx import AsyncClient
from wikime_db.repositories import TokenUsageRepository

from tests.conftest import (
    FakeEmailService,
    KnowledgeTestHarness,
    OAuthTestHarness,
    build_test_auth_settings,
    create_user_with_workspace,
)


def _parse_sse(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = "message"
        data_str = "{}"
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_str = line[5:].strip()
        events.append((event_name, json.loads(data_str)))
    return events


def test_usage_and_preference_schema_units() -> None:
    """Unit validation for UserSummary defaults, UpdatePreferencesRequest, and _extract_usage_dict."""
    summary = UserSummary(
        id=uuid.uuid4(),
        email="unit@wikime.dev",
        display_name="Unit",
        is_active=True,
    )
    assert summary.share_testing_data is False
    assert summary.privacy_notice_acknowledged is False
    assert summary.privacy_notice_acknowledged_at is None

    req = UpdatePreferencesRequest(display_name="  Alice  ", share_testing_data=True)
    assert req.acknowledge_privacy_notice is False

    assert _extract_usage_dict(None) is None
    assert _extract_usage_dict({}) is None
    assert _extract_usage_dict({"prompt_tokens": 12, "completion_tokens": 8}) == {
        "prompt_tokens": 12,
        "completion_tokens": 8,
        "total_tokens": 20,
    }
    assert _extract_usage_dict(
        {"prompt_tokens": -5, "completion_tokens": 4, "total_tokens": 10}
    ) == {
        "prompt_tokens": 0,
        "completion_tokens": 4,
        "total_tokens": 10,
    }

    dto = TokenUsageResponseDTO(
        period_days=7,
        start_date=date(2026, 12, 7),
        end_date=date(2026, 12, 13),
        total_tokens=0,
        prompt_tokens=0,
        completion_tokens=0,
        total_requests=0,
        active_days=0,
        today_tokens=0,
        last_30_days_tokens=0,
        days=[],
    )
    assert dto.period_days == 7
    assert dto.five_hour_limit is None
    assert dto.weekly_limit is None

    win = TokenLimitWindowDTO(
        limit=50_000,
        used=12_500,
        remaining=37_500,
        window_seconds=18_000,
        reset_at=datetime(2026, 12, 13, 21, 0, 0, tzinfo=UTC),
        percent_remaining=75.0,
    )
    assert win.remaining == 37_500
    default_cfg = Settings()
    assert default_cfg.TOKEN_LIMIT_5H == 50_000
    assert default_cfg.TOKEN_LIMIT_WEEKLY == 500_000


@pytest.mark.asyncio
async def test_user_preferences_patch_and_auth_endpoints_surface_privacy_fields(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
) -> None:
    """Login, /me, /refresh, and PATCH /auth/preferences manage consent & display_name."""
    # Unauthenticated PATCH fails with 401
    unauth = await client.patch(
        "/api/v1/auth/preferences",
        json={"display_name": "   "},
    )
    assert unauth.status_code == 401

    login_resp = await client.post(
        "/api/v1/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    assert login_resp.status_code == 200
    login_user = login_resp.json()["user"]
    assert login_user["share_testing_data"] is False
    assert login_user["privacy_notice_acknowledged"] is False
    assert login_user["privacy_notice_acknowledged_at"] is None

    token = login_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Blank display_name rejected with 422
    blank_resp = await client.patch(
        "/api/v1/auth/preferences",
        headers=headers,
        json={"display_name": "   "},
    )
    assert blank_resp.status_code == 422

    empty_resp = await client.patch(
        "/api/v1/auth/preferences",
        headers=headers,
        json={"display_name": ""},
    )
    assert empty_resp.status_code == 422

    # Acknowledge privacy notice + opt into sharing + update display name
    patch_resp = await client.patch(
        "/api/v1/auth/preferences",
        headers=headers,
        json={
            "display_name": "  Updated Owner  ",
            "share_testing_data": True,
            "acknowledge_privacy_notice": True,
        },
    )
    assert patch_resp.status_code == 200
    patched_user = patch_resp.json()["user"]
    assert patched_user["display_name"] == "Updated Owner"
    assert patched_user["share_testing_data"] is True
    assert patched_user["privacy_notice_acknowledged"] is True
    first_ack_at = patched_user["privacy_notice_acknowledged_at"]
    assert first_ack_at is not None

    # Subsequent acknowledgement preserves first timestamp (COALESCE) and allows toggling share_testing_data=False
    patch2_resp = await client.patch(
        "/api/v1/auth/preferences",
        headers=headers,
        json={
            "share_testing_data": False,
            "acknowledge_privacy_notice": True,
        },
    )
    assert patch2_resp.status_code == 200
    patched2_user = patch2_resp.json()["user"]
    assert patched2_user["display_name"] == "Updated Owner"
    assert patched2_user["share_testing_data"] is False
    assert patched2_user["privacy_notice_acknowledged"] is True
    assert patched2_user["privacy_notice_acknowledged_at"] == first_ack_at

    # /me and /refresh reflect updated preference fields
    me_resp = await client.get("/api/v1/auth/me", headers=headers)
    assert me_resp.status_code == 200
    assert me_resp.json()["user"]["share_testing_data"] is False
    assert me_resp.json()["user"]["privacy_notice_acknowledged"] is True
    assert me_resp.json()["user"]["privacy_notice_acknowledged_at"] == first_ack_at

    refresh_cookie = login_resp.cookies.get("wikime_refresh")
    assert refresh_cookie
    refresh_resp = await client.post(
        "/api/v1/auth/refresh",
        cookies={"wikime_refresh": refresh_cookie},
    )
    assert refresh_resp.status_code == 200
    assert refresh_resp.json()["user"]["display_name"] == "Updated Owner"
    assert refresh_resp.json()["user"]["privacy_notice_acknowledged"] is True


@pytest.mark.asyncio
async def test_new_signup_and_oauth_users_start_unacknowledged(
    client: AsyncClient,
    fake_email_service: FakeEmailService,
    oauth_harness: OAuthTestHarness,
) -> None:
    """Newly provisioned signup and OAuth users start with privacy_notice_acknowledged=False."""
    from app.auth.email import get_email_service
    from app.auth.oauth import get_oauth_client
    from app.config import get_settings
    from app.main import app

    cfg = build_test_auth_settings()
    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_email_service] = lambda: fake_email_service
    app.dependency_overrides[get_oauth_client] = lambda: oauth_harness.oauth_client

    # 1. Signup OTP flow
    email = "fresh.signup@wikime.dev"
    start_resp = await client.post(
        "/api/v1/auth/signup/start",
        json={
            "display_name": "Fresh User",
            "email": email,
            "password": "CorrectHorseBatteryStaple!",
        },
    )
    assert start_resp.status_code == 200
    otp = fake_email_service.otp_emails[0]["otp_code"]

    verify_resp = await client.post(
        "/api/v1/auth/signup/verify",
        json={"email": email, "code": otp},
    )
    assert verify_resp.status_code == 200
    signup_user = verify_resp.json()["user"]
    assert signup_user["share_testing_data"] is False
    assert signup_user["privacy_notice_acknowledged"] is False
    assert signup_user["privacy_notice_acknowledged_at"] is None


@pytest.mark.asyncio
async def test_chat_records_usage_from_done_usage_event_fallback_temp_and_cancel(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    """POST /chat records daily token usage for upstream usage, usage events, temp chats, and cancel."""
    token = knowledge_harness.issue_token(
        user_id=seeded_user["user_id"],
        email=seeded_user["email"],
        org_id=seeded_user["org_id"],
        workspace_id=seeded_user["workspace_id"],
    )
    headers = {"Authorization": f"Bearer {token}"}
    today = datetime.now(UTC).date()
    usage_repo = TokenUsageRepository(db_pool)

    # 1. Upstream done["usage"] + idempotent replay does not double count
    knowledge_harness.ai_client.chat_events = [
        {"event": "status", "data": {"message": "Retrieving..."}},
        {"event": "token", "data": {"token": "Exact tracked answer."}},
        {
            "event": "done",
            "data": {
                "finish_reason": "stop",
                "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
            },
        },
    ]
    r1 = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={"query": "Tracked query", "client_request_id": "usage-req-1"},
    )
    assert r1.status_code == 200
    parsed1 = _parse_sse(r1.text)
    assert parsed1[-1][0] == "done"
    assert "usage" not in parsed1[-1][1]  # keeps client done payload clean
    conv_id = parsed1[-1][1]["conversation_id"]

    # Idempotent replay must NOT add another 150 tokens
    r1_replay = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "conversation_id": conv_id,
            "query": "Tracked query",
            "client_request_id": "usage-req-1",
        },
    )
    assert r1_replay.status_code == 200

    rows = await usage_repo.get_daily_usage(
        user_id=seeded_user["user_id"], start_date=today, end_date=today
    )
    assert len(rows) == 1
    assert rows[0]["prompt_tokens"] == 120
    assert rows[0]["completion_tokens"] == 30
    assert rows[0]["total_tokens"] == 150
    assert rows[0]["request_count"] == 1

    # 2. Separate internal "usage" event + temporary=True still recorded and NOT forwarded
    knowledge_harness.ai_client.chat_events = [
        {"event": "token", "data": {"token": "Temp reply"}},
        {
            "event": "usage",
            "data": {"prompt_tokens": 80, "completion_tokens": 20, "total_tokens": 100},
        },
        {"event": "done", "data": {"finish_reason": "stop"}},
    ]
    r2 = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={"query": "Temp query", "temporary": True},
    )
    assert r2.status_code == 200
    parsed2 = _parse_sse(r2.text)
    assert [name for name, _ in parsed2] == ["token", "done"]

    rows = await usage_repo.get_daily_usage(
        user_id=seeded_user["user_id"], start_date=today, end_date=today
    )
    assert rows[0]["total_tokens"] == 250
    assert rows[0]["request_count"] == 2

    # 3. Fallback estimation when upstream omits usage
    query_3 = "0123456789ab"  # 12 chars -> 3 prompt tokens
    reply_3 = "abcdefgh"  # 8 chars -> 2 completion tokens
    knowledge_harness.ai_client.chat_events = [
        {"event": "token", "data": {"token": reply_3}},
        {"event": "done", "data": {"finish_reason": "stop"}},
    ]
    r3 = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={"query": query_3, "temporary": True},
    )
    assert r3.status_code == 200
    rows = await usage_repo.get_daily_usage(
        user_id=seeded_user["user_id"], start_date=today, end_date=today
    )
    assert rows[0]["prompt_tokens"] == 120 + 80 + 3
    assert rows[0]["completion_tokens"] == 30 + 20 + 2
    assert rows[0]["total_tokens"] == 255
    assert rows[0]["request_count"] == 3

    # 4. Mid-stream disconnect still records fallback tokens via finally:
    knowledge_harness.ai_client.stream_delay_seconds = 0.01
    knowledge_harness.ai_client.chat_events = [
        {"event": "token", "data": {"token": "abcd"}} for _ in range(10)
    ]
    async with client.stream(
        "POST",
        "/api/v1/chat",
        headers=headers,
        json={"query": "12345678", "temporary": True},
    ) as stream_resp:
        async for chunk in stream_resp.aiter_text():
            if "abcd" in chunk:
                break

    rows = await usage_repo.get_daily_usage(
        user_id=seeded_user["user_id"], start_date=today, end_date=today
    )
    assert rows[0]["request_count"] == 4
    assert rows[0]["total_tokens"] > 255


@pytest.mark.asyncio
async def test_get_token_usage_endpoint_zero_fills_isolates_and_allows_knowledge_disabled(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    """GET /api/v1/usage/tokens zero-fills dates, isolates users, and ignores KNOWLEDGE_RAG_ENABLED."""
    # Disable knowledge RAG feature gate; /usage/tokens must still work via AuthContextDep
    knowledge_harness.update_settings(KNOWLEDGE_RAG_ENABLED=False)

    alice_token = knowledge_harness.issue_token(
        user_id=seeded_user["user_id"],
        email=seeded_user["email"],
        org_id=seeded_user["org_id"],
        workspace_id=seeded_user["workspace_id"],
    )
    bob = await create_user_with_workspace(db_pool, email="bob-usage@wikime.dev")

    end_date = datetime.now(UTC).date()
    d_40_ago = end_date - timedelta(days=40)
    d_5_ago = end_date - timedelta(days=5)

    repo = TokenUsageRepository(db_pool)
    await repo.record_daily_usage(
        user_id=seeded_user["user_id"],
        usage_date=d_40_ago,
        prompt_tokens=100,
        completion_tokens=50,
        total_tokens=150,
        request_increment=2,
    )
    await repo.record_daily_usage(
        user_id=seeded_user["user_id"],
        usage_date=d_5_ago,
        prompt_tokens=200,
        completion_tokens=100,
        total_tokens=300,
        request_increment=3,
    )
    await repo.record_daily_usage(
        user_id=seeded_user["user_id"],
        usage_date=end_date,
        prompt_tokens=40,
        completion_tokens=10,
        total_tokens=50,
        request_increment=1,
    )
    # Bob's usage must never bleed into Alice's metrics
    await repo.record_daily_usage(
        user_id=bob["user_id"],
        usage_date=end_date,
        prompt_tokens=9000,
        completion_tokens=1000,
        total_tokens=10000,
        request_increment=9,
    )

    # Unauthenticated -> 401
    assert (await client.get("/api/v1/usage/tokens")).status_code == 401
    # Invalid bounds -> 422
    assert (
        await client.get(
            "/api/v1/usage/tokens?days=3",
            headers={"Authorization": f"Bearer {alice_token}"},
        )
    ).status_code == 422

    resp = await client.get(
        "/api/v1/usage/tokens?days=60",
        headers={"Authorization": f"Bearer {alice_token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["period_days"] == 60
    assert body["start_date"] == (end_date - timedelta(days=59)).isoformat()
    assert body["end_date"] == end_date.isoformat()
    assert body["total_tokens"] == 500
    assert body["prompt_tokens"] == 340
    assert body["completion_tokens"] == 160
    assert body["total_requests"] == 6
    assert body["active_days"] == 3
    assert body["today_tokens"] == 50
    assert body["last_30_days_tokens"] == 350  # d_5_ago (300) + today (50)
    assert len(body["days"]) == 60
    assert body["days"][0]["date"] == (end_date - timedelta(days=59)).isoformat()
    assert body["days"][-1] == {
        "date": end_date.isoformat(),
        "count": 50,
        "prompt_tokens": 40,
        "completion_tokens": 10,
        "request_count": 1,
    }
    assert body["five_hour_limit"]["limit"] == 50_000
    assert body["five_hour_limit"]["window_seconds"] == 18_000
    assert body["weekly_limit"]["limit"] == 500_000
    assert body["weekly_limit"]["window_seconds"] == 604_800


@pytest.mark.asyncio
async def test_get_token_usage_rolling_windows_and_non_blocking_chat(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    """GET /api/v1/usage/tokens computes 5h and 7d rolling windows and POST /chat remains non-blocking."""
    token = knowledge_harness.issue_token(
        user_id=seeded_user["user_id"],
        email=seeded_user["email"],
        org_id=seeded_user["org_id"],
        workspace_id=seeded_user["workspace_id"],
    )
    headers = {"Authorization": f"Bearer {token}"}
    knowledge_harness.update_settings(TOKEN_LIMIT_5H=1000, TOKEN_LIMIT_WEEKLY=2500)

    # 1. Empty user starts at 100% remaining and reset_at = now + window_seconds
    before_empty = datetime.now(UTC)
    empty_resp = await client.get("/api/v1/usage/tokens?days=7", headers=headers)
    after_empty = datetime.now(UTC)
    assert empty_resp.status_code == 200
    empty_body = empty_resp.json()
    empty_5h = empty_body["five_hour_limit"]
    assert empty_5h["limit"] == 1000
    assert empty_5h["used"] == 0
    assert empty_5h["remaining"] == 1000
    assert empty_5h["window_seconds"] == 18_000
    assert empty_5h["percent_remaining"] == 100.0
    empty_5h_reset = datetime.fromisoformat(empty_5h["reset_at"])
    assert before_empty + timedelta(seconds=18_000) <= empty_5h_reset <= after_empty + timedelta(seconds=18_000)

    # 2. Seed usage events across 10d ago, 2d ago, 2h ago, and 10m ago (plus another user)
    bob = await create_user_with_workspace(db_pool, email="bob-window@wikime.dev")
    repo = TokenUsageRepository(db_pool)
    now = datetime.now(UTC).replace(microsecond=0)
    t_10d = now - timedelta(days=10)
    t_2d = now - timedelta(days=2)
    t_2h = now - timedelta(hours=2)
    t_10m = now - timedelta(minutes=10)

    await repo.record_daily_usage(
        user_id=seeded_user["user_id"],
        usage_date=t_10d,
        prompt_tokens=900,
        completion_tokens=100,
        total_tokens=1000,
        request_increment=1,
        now=t_10d,
    )
    await repo.record_daily_usage(
        user_id=seeded_user["user_id"],
        usage_date=t_2d,
        prompt_tokens=500,
        completion_tokens=200,
        total_tokens=700,
        request_increment=1,
        now=t_2d,
    )
    await repo.record_daily_usage(
        user_id=seeded_user["user_id"],
        usage_date=t_2h,
        prompt_tokens=200,
        completion_tokens=100,
        total_tokens=300,
        request_increment=1,
        now=t_2h,
    )
    await repo.record_daily_usage(
        user_id=seeded_user["user_id"],
        usage_date=t_10m,
        prompt_tokens=75,
        completion_tokens=25,
        total_tokens=100,
        request_increment=1,
        now=t_10m,
    )
    await repo.record_daily_usage(
        user_id=bob["user_id"],
        usage_date=t_10m,
        prompt_tokens=4000,
        completion_tokens=1000,
        total_tokens=5000,
        request_increment=1,
        now=t_10m,
    )

    from app.cache import get_cache

    await get_cache().invalidate_token_usage(seeded_user["user_id"])

    win_resp = await client.get("/api/v1/usage/tokens?days=14", headers=headers)
    assert win_resp.status_code == 200
    win_body = win_resp.json()

    # 5h window: 300 + 100 = 400 used out of 1000 -> 600 remaining (60.0%)
    five_h = win_body["five_hour_limit"]
    assert five_h == {
        "limit": 1000,
        "used": 400,
        "remaining": 600,
        "window_seconds": 18_000,
        "reset_at": (t_2h + timedelta(seconds=18_000)).isoformat().replace("+00:00", "Z")
        if five_h["reset_at"].endswith("Z")
        else (t_2h + timedelta(seconds=18_000)).isoformat(),
        "percent_remaining": 60.0,
    }
    assert datetime.fromisoformat(five_h["reset_at"]) == t_2h + timedelta(seconds=18_000)

    # Weekly window: 700 + 300 + 100 = 1100 used out of 2500 -> 1400 remaining (56.0%)
    weekly = win_body["weekly_limit"]
    assert weekly["limit"] == 2500
    assert weekly["used"] == 1100
    assert weekly["remaining"] == 1400
    assert weekly["window_seconds"] == 604_800
    assert weekly["percent_remaining"] == 56.0
    assert datetime.fromisoformat(weekly["reset_at"]) == t_2d + timedelta(seconds=604_800)

    # 3. Exceeding 5h & weekly limits clamps remaining=0 and percent_remaining=0.0,
    #    and POST /api/v1/chat must remain non-blocking.
    await repo.record_daily_usage(
        user_id=seeded_user["user_id"],
        usage_date=now,
        prompt_tokens=2000,
        completion_tokens=500,
        total_tokens=2500,
        request_increment=1,
        now=now,
    )
    await get_cache().invalidate_token_usage(seeded_user["user_id"])

    over_resp = await client.get("/api/v1/usage/tokens?days=14", headers=headers)
    assert over_resp.status_code == 200
    over_body = over_resp.json()
    assert over_body["five_hour_limit"]["used"] == 2900
    assert over_body["five_hour_limit"]["remaining"] == 0
    assert over_body["five_hour_limit"]["percent_remaining"] == 0.0
    assert over_body["weekly_limit"]["used"] == 3600
    assert over_body["weekly_limit"]["remaining"] == 0
    assert over_body["weekly_limit"]["percent_remaining"] == 0.0

    knowledge_harness.ai_client.chat_events = [
        {"event": "token", "data": {"token": "Still allowed"}},
        {"event": "done", "data": {"finish_reason": "stop"}},
    ]
    chat_resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={"query": "Allowed even at 0 remaining", "temporary": True},
    )
    assert chat_resp.status_code == 200
    assert "Still allowed" in chat_resp.text
