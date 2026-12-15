"""Signed Resend (Svix) webhook receiver with pre-DB signature verification."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated, Any

import asyncpg
from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse

from app.auth.email import apply_webhook_event_to_outbox
from app.config import Settings, get_settings
from app.db import get_db_pool

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/webhooks", tags=["webhooks"])

SettingsDep = Annotated[Settings, Depends(get_settings)]


class WebhookVerificationError(Exception):
    """Raised when Svix webhook headers, timestamp, or signature fail validation."""


class WebhookConfigError(Exception):
    """Raised when webhook secret configuration is missing or malformed."""


def _decode_svix_secret(secret: str) -> bytes:
    cleaned = secret.strip()
    if not cleaned:
        raise WebhookConfigError("Webhook secret is empty.")
    if cleaned.startswith("whsec_"):
        encoded = cleaned[len("whsec_") :]
        if not encoded:
            raise WebhookConfigError("Webhook secret missing base64 payload.")
        try:
            return base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise WebhookConfigError("Webhook secret is not valid base64.") from exc
    return cleaned.encode("utf-8")


def verify_svix_signature(
    *,
    raw_body: bytes,
    headers: Mapping[str, str],
    secret: str,
    tolerance_seconds: int = 300,
    now_timestamp: int | None = None,
) -> tuple[str, int]:
    """Verify Svix ``svix-id``, ``svix-timestamp``, and ``svix-signature`` headers.

    Returns ``(svix_id, timestamp_int)`` on success or raises
    ``WebhookVerificationError`` / ``WebhookConfigError`` before any DB access.
    """
    key_bytes = _decode_svix_secret(secret)

    lowered = {k.lower(): v for k, v in headers.items()}
    svix_id = (lowered.get("svix-id") or "").strip()
    svix_timestamp_raw = (lowered.get("svix-timestamp") or "").strip()
    svix_signature = (lowered.get("svix-signature") or "").strip()

    if not svix_id or not svix_timestamp_raw or not svix_signature:
        raise WebhookVerificationError("Missing required Svix signature headers.")

    try:
        ts_int = int(svix_timestamp_raw)
    except ValueError as exc:
        raise WebhookVerificationError("Invalid svix-timestamp header.") from exc

    current_ts = int(time.time()) if now_timestamp is None else int(now_timestamp)
    if abs(current_ts - ts_int) > tolerance_seconds:
        raise WebhookVerificationError("Webhook timestamp outside tolerance window.")

    signed_content = f"{svix_id}.{svix_timestamp_raw}.".encode() + raw_body
    expected_digest = hmac.new(key_bytes, signed_content, hashlib.sha256).digest()
    expected_b64 = base64.b64encode(expected_digest).decode("ascii")

    matched = False
    saw_v1 = False
    for token in svix_signature.split():
        parts = token.split(",", 1)
        if len(parts) != 2:
            continue
        version, sig_b64 = parts[0].strip(), parts[1].strip()
        if version != "v1" or not sig_b64:
            continue
        saw_v1 = True
        if hmac.compare_digest(sig_b64, expected_b64):
            matched = True

    if not saw_v1 or not matched:
        raise WebhookVerificationError("Invalid Svix webhook signature.")

    return svix_id, ts_int


def _parse_provider_timestamp(raw_value: Any, fallback_epoch: int) -> datetime:
    if isinstance(raw_value, str) and raw_value.strip():
        candidate = raw_value.strip()
        if candidate.endswith("Z"):
            candidate = candidate[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(candidate)
            if parsed.tzinfo is None:
                return parsed.replace(tzinfo=UTC)
            return parsed.astimezone(UTC)
        except ValueError:
            pass
    return datetime.fromtimestamp(fallback_epoch, tz=UTC)


async def process_resend_webhook_event(
    conn: asyncpg.Connection,
    *,
    event_id: str,
    event_type: str,
    email_id: str,
    provider_event_at: datetime,
    raw_payload: dict[str, Any],
) -> dict[str, str]:
    """Persist and apply a verified Resend webhook event idempotently in provider-time order."""
    async with conn.transaction():
        inserted_id = await conn.fetchval(
            """
            INSERT INTO email_webhook_inbox (
                provider, event_id, provider_event_at, email_id, event_type, raw_payload
            )
            VALUES ('resend', $1, $2, $3, $4, $5::jsonb)
            ON CONFLICT (provider, event_id) DO NOTHING
            RETURNING id
            """,
            event_id,
            provider_event_at,
            email_id,
            event_type,
            json.dumps(raw_payload),
        )
        if inserted_id is None:
            return {"status": "duplicate", "event_id": event_id}

        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext($1))",
            f"resend_email:{email_id}",
        )

        outbox_row = await conn.fetchrow(
            """
            SELECT *
            FROM email_outbox
            WHERE resend_message_id = $1
            FOR UPDATE
            """,
            email_id,
        )
        if outbox_row is None:
            return {"status": "queued_for_match", "event_id": event_id}

        outcome = await apply_webhook_event_to_outbox(
            conn,
            outbox_row=outbox_row,
            inbox_id=inserted_id,
            event_id=event_id,
            event_type=event_type,
            provider_event_at=provider_event_at,
        )
        return {"status": outcome, "event_id": event_id}


@router.post("/resend", summary="Receive Signed Resend Webhook")
async def resend_webhook(
    request: Request,
    cfg: SettingsDep,
):
    """Verify Svix signature before DB access and reconcile email_outbox idempotently."""
    if not cfg.RESEND_WEBHOOK_ENABLED:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "disabled",
                "code": "RESEND_WEBHOOK_DISABLED",
                "detail": "Resend webhook ingestion is disabled.",
            },
        )

    if not cfg.RESEND_WEBHOOK_SECRET.strip():
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "misconfigured",
                "code": "RESEND_WEBHOOK_UNCONFIGURED",
                "detail": "Resend webhook secret is not configured.",
            },
        )

    raw_body = await request.body()
    try:
        svix_id, svix_ts = verify_svix_signature(
            raw_body=raw_body,
            headers=request.headers,
            secret=cfg.RESEND_WEBHOOK_SECRET,
            tolerance_seconds=cfg.RESEND_WEBHOOK_TOLERANCE_SECONDS,
        )
    except WebhookConfigError:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "misconfigured",
                "code": "RESEND_WEBHOOK_UNCONFIGURED",
                "detail": "Resend webhook secret configuration is invalid.",
            },
        )
    except WebhookVerificationError as exc:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={
                "status": "unauthorized",
                "code": "INVALID_WEBHOOK_SIGNATURE",
                "detail": str(exc),
            },
        )

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "status": "invalid",
                "code": "INVALID_WEBHOOK_PAYLOAD",
                "detail": "Webhook body must be valid UTF-8 JSON.",
            },
        )

    if not isinstance(payload, dict):
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "status": "invalid",
                "code": "INVALID_WEBHOOK_PAYLOAD",
                "detail": "Webhook JSON payload must be an object.",
            },
        )

    raw_event_type = payload.get("type")
    data = payload.get("data")
    if not isinstance(raw_event_type, str) or not raw_event_type.strip():
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "status": "invalid",
                "code": "INVALID_WEBHOOK_PAYLOAD",
                "detail": "Webhook payload missing event 'type'.",
            },
        )
    if not isinstance(data, dict):
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "status": "invalid",
                "code": "INVALID_WEBHOOK_PAYLOAD",
                "detail": "Webhook payload missing 'data' object.",
            },
        )

    raw_email_id = data.get("email_id") or data.get("id")
    if not isinstance(raw_email_id, str) or not raw_email_id.strip():
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "status": "invalid",
                "code": "INVALID_WEBHOOK_PAYLOAD",
                "detail": "Webhook payload missing 'data.email_id'.",
            },
        )

    event_type = raw_event_type.strip().lower()
    email_id = raw_email_id.strip()
    provider_event_at = _parse_provider_timestamp(
        payload.get("created_at") or data.get("created_at"),
        svix_ts,
    )

    try:
        pool = get_db_pool()
        async with pool.acquire() as conn:
            result = await process_resend_webhook_event(
                conn,
                event_id=svix_id,
                event_type=event_type,
                email_id=email_id,
                provider_event_at=provider_event_at,
                raw_payload=payload,
            )
    except (RuntimeError, asyncpg.PostgresError, OSError, TimeoutError) as exc:
        logger.warning(
            "resend_webhook_db_unavailable %s",
            json.dumps(
                {
                    "event": "resend_webhook_db_unavailable",
                    "event_id": svix_id,
                    "error_type": exc.__class__.__name__,
                },
                sort_keys=True,
            ),
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "unavailable",
                "code": "DATABASE_UNAVAILABLE",
                "detail": "Database temporarily unavailable; please retry.",
            },
        )

    return JSONResponse(status_code=status.HTTP_200_OK, content=result)
