import html
import logging
import os
import socket
from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Annotated, Any, Protocol, cast, runtime_checkable
from uuid import UUID

import asyncpg
import resend
from fastapi import Depends

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)

_OTP_SUBJECT = "Your WikiMe verification code"
_WELCOME_SUBJECT = "Welcome to WikiMe"

OUTBOX_METRIC_STATUSES = (
    "pending",
    "sending",
    "accepted",
    "delivered",
    "failed",
    "needs_reconciliation",
    "dead_letter",
)
_DELIVERED_PROVIDER_EVENTS = frozenset({"delivered", "opened", "clicked"})
_TERMINAL_FAILURE_PROVIDER_EVENTS = frozenset(
    {"bounced", "complained", "failed", "canceled", "cancelled"}
)


class EmailDeliveryError(Exception):
    """Raised when transactional email delivery cannot be completed."""


@runtime_checkable
class EmailService(Protocol):
    """Transactional email contract for signup verification and welcome messages."""

    async def send_signup_otp(
        self,
        *,
        to_email: str,
        display_name: str,
        otp_code: str,
        expires_minutes: int,
        idempotency_key: str,
    ) -> str: ...

    async def send_welcome_email(
        self,
        *,
        to_email: str,
        display_name: str,
        dashboard_url: str,
        idempotency_key: str,
    ) -> str: ...

    async def get_email_delivery_status(
        self,
        *,
        message_id: str,
    ) -> str | None: ...


def _clean_single_line(value: str, fallback: str) -> str:
    collapsed = " ".join(value.splitlines()).strip()
    return collapsed if collapsed else fallback


def _safe_http_url(url: str) -> str:
    candidate = " ".join(url.splitlines()).strip()
    if candidate.startswith(("https://", "http://")):
        return candidate
    raise EmailDeliveryError("Invalid dashboard URL scheme for email link.")


def _render_signup_otp_bodies(
    *,
    display_name: str,
    otp_code: str,
    expires_minutes: int,
) -> tuple[str, str]:
    clean_name = _clean_single_line(display_name, "there")
    clean_code = _clean_single_line(otp_code, "")
    escaped_name = html.escape(clean_name, quote=True)
    escaped_code = html.escape(clean_code, quote=True)
    unit = "minute" if expires_minutes == 1 else "minutes"

    text_body = (
        f"WikiMe Verification\n"
        f"===================\n\n"
        f"Hi {clean_name},\n\n"
        f"Your 6-digit WikiMe verification code is:\n\n"
        f"    {clean_code}\n\n"
        f"This verification code expires in {expires_minutes} {unit}.\n\n"
        f"If you did not request a WikiMe account, you can safely ignore this email—"
        f"no account will be created.\n"
    )

    html_body = (
        '<!DOCTYPE html>'
        '<html lang="en">'
        '<head>'
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">'
        '<meta name="color-scheme" content="dark light">'
        '<meta name="supported-color-schemes" content="dark light">'
        f"<title>{_OTP_SUBJECT}</title>"
        "</head>"
        '<body bgcolor="#000000" style="margin:0;padding:32px 16px;background-color:#000000;'
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;"
        'color:#f4f4f6;line-height:1.55;">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" bgcolor="#000000" '
        'style="width:100%;background-color:#000000;">'
        "<tr>"
        '<td align="center">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" bgcolor="#0d0d10" '
        'style="max-width:560px;margin:0 auto;background-color:#0d0d10;'
        'border:1px solid #27272a;border-radius:12px;overflow:hidden;">'
        "<tr>"
        '<td style="height:3px;background-color:#3b82f6;font-size:0;line-height:0;">&nbsp;</td>'
        "</tr>"
        "<tr>"
        '<td style="padding:32px;">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
        'style="margin:0 0 20px 0;">'
        "<tr>"
        '<td style="font-size:15px;font-weight:700;letter-spacing:0.2px;color:#f4f4f6;">'
        "WikiMe"
        "</td>"
        '<td align="right">'
        '<span style="display:inline-block;padding:4px 10px;border-radius:999px;'
        'background-color:#0a1f13;border:1px solid #22c55e;'
        'font-size:11px;font-weight:600;color:#22c55e;">'
        "Verification Code"
        "</span>"
        "</td>"
        "</tr>"
        "</table>"
        '<h1 style="margin:0 0 12px 0;font-size:22px;font-weight:600;color:#f4f4f6;'
        'letter-spacing:-0.01em;">'
        "Verify your email address"
        "</h1>"
        f'<p style="margin:0 0 12px 0;font-size:15px;color:#f4f4f6;">Hi {escaped_name},</p>'
        '<p style="margin:0 0 22px 0;font-size:15px;color:#a1a1aa;">'
        "Enter the 6-digit verification code below to finish creating your WikiMe account:"
        "</p>"
        '<div role="region" aria-label="Verification code" '
        'style="margin:0 0 20px 0;padding:18px 20px;background-color:#000000;'
        'border:1px solid #3b82f6;border-radius:8px;text-align:center;'
        "font-family:ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,'Liberation Mono',monospace;"
        'font-size:32px;font-weight:700;letter-spacing:8px;color:#f4f4f6;">'
        f"{escaped_code}"
        "</div>"
        '<p style="margin:0 0 16px 0;font-size:14px;color:#f4f4f6;">'
        f'This code expires in <strong style="color:#3b82f6;">{expires_minutes} {unit}</strong>.'
        "</p>"
        '<p style="margin:0;padding-top:16px;border-top:1px solid #27272a;'
        'font-size:13px;color:#a1a1aa;">'
        "If you did not request this verification code, you can safely ignore this email—"
        "no account will be created."
        "</p>"
        "</td>"
        "</tr>"
        "</table>"
        "</td>"
        "</tr>"
        "</table>"
        "</body>"
        "</html>"
    )
    return html_body, text_body


def _render_welcome_bodies(
    *,
    display_name: str,
    dashboard_url: str,
) -> tuple[str, str]:
    clean_name = _clean_single_line(display_name, "there")
    validated_url = _safe_http_url(dashboard_url)
    escaped_name = html.escape(clean_name, quote=True)
    escaped_url = html.escape(validated_url, quote=True)

    text_body = (
        f"Welcome to WikiMe\n"
        f"=================\n\n"
        f"Hi {clean_name},\n\n"
        f"Your personal WikiMe knowledge workspace is ready. Capture notes, organize "
        f"sources, and chat with your knowledge base in one place.\n\n"
        f"Open your workspace: {validated_url}\n\n"
        f"— The WikiMe Team\n"
    )

    html_body = (
        '<!DOCTYPE html>'
        '<html lang="en">'
        '<head>'
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">'
        '<meta name="color-scheme" content="dark light">'
        '<meta name="supported-color-schemes" content="dark light">'
        f"<title>{_WELCOME_SUBJECT}</title>"
        "</head>"
        '<body bgcolor="#000000" style="margin:0;padding:32px 16px;background-color:#000000;'
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;"
        'color:#f4f4f6;line-height:1.55;">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" bgcolor="#000000" '
        'style="width:100%;background-color:#000000;">'
        "<tr>"
        '<td align="center">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" bgcolor="#0d0d10" '
        'style="max-width:560px;margin:0 auto;background-color:#0d0d10;'
        'border:1px solid #27272a;border-radius:12px;overflow:hidden;">'
        "<tr>"
        '<td style="height:3px;background-color:#3b82f6;font-size:0;line-height:0;">&nbsp;</td>'
        "</tr>"
        "<tr>"
        '<td style="padding:32px;">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
        'style="margin:0 0 20px 0;">'
        "<tr>"
        '<td style="font-size:15px;font-weight:700;letter-spacing:0.2px;color:#f4f4f6;">'
        "WikiMe"
        "</td>"
        '<td align="right">'
        '<span style="display:inline-block;padding:4px 10px;border-radius:999px;'
        'background-color:#0a1f13;border:1px solid #22c55e;'
        'font-size:11px;font-weight:600;color:#22c55e;">'
        "Workspace Ready"
        "</span>"
        "</td>"
        "</tr>"
        "</table>"
        '<h1 style="margin:0 0 12px 0;font-size:22px;font-weight:600;color:#f4f4f6;'
        'letter-spacing:-0.01em;">'
        "Welcome to WikiMe"
        "</h1>"
        f'<p style="margin:0 0 12px 0;font-size:15px;color:#f4f4f6;">Hi {escaped_name},</p>'
        '<p style="margin:0 0 24px 0;font-size:15px;color:#a1a1aa;">'
        "Your personal WikiMe knowledge workspace is ready. Capture notes, organize "
        "sources, and chat with your knowledge base in one place."
        "</p>"
        '<p style="margin:0 0 24px 0;">'
        f'<a href="{escaped_url}" '
        'style="display:inline-block;padding:12px 22px;background-color:#3b82f6;'
        'border:1px solid #2563eb;color:#ffffff;text-decoration:none;'
        'font-size:15px;font-weight:600;border-radius:8px;">'
        "Open your workspace"
        "</a>"
        "</p>"
        '<p style="margin:0;padding-top:16px;border-top:1px solid #27272a;'
        'font-size:13px;color:#a1a1aa;word-break:break-word;">'
        f'Or copy and paste this link into your browser: <a href="{escaped_url}" '
        f'style="color:#3b82f6;text-decoration:underline;">{escaped_url}</a>'
        "</p>"
        "</td>"
        "</tr>"
        "</table>"
        "</td>"
        "</tr>"
        "</table>"
        "</body>"
        "</html>"
    )
    return html_body, text_body


class ResendEmailService:
    """Async Resend SDK implementation of EmailService."""

    def __init__(self, cfg: Settings) -> None:
        self._cfg = cfg
        self._api_key = cfg.RESEND_API_KEY.strip()
        self._from_email = cfg.RESEND_FROM_EMAIL.strip()
        self._welcome_from_email = cfg.RESEND_WELCOME_FROM_EMAIL.strip()

    async def _send(
        self,
        *,
        from_email: str,
        to_email: str,
        subject: str,
        html_body: str,
        text_body: str,
        idempotency_key: str,
    ) -> str:
        if not self._cfg.is_resend_configured:
            raise EmailDeliveryError("Resend email delivery is not configured.")

        sender = _clean_single_line(from_email, "")
        if not sender:
            raise EmailDeliveryError("Sender email must not be empty.")

        recipient = _clean_single_line(to_email, "")
        if not recipient:
            raise EmailDeliveryError("Recipient email must not be empty.")

        params = cast(
            resend.Emails.SendParams,
            {
                "from": sender,
                "to": [recipient],
                "subject": subject,
                "html": html_body,
                "text": text_body,
            },
        )
        options = cast(
            resend.Emails.SendOptions,
            {"idempotency_key": idempotency_key},
        )

        if resend.api_key != self._api_key:
            resend.api_key = self._api_key

        try:
            response: Any = await resend.Emails.send_async(params, options=options)
        except EmailDeliveryError:
            raise
        except Exception as exc:
            logger.warning(
                "Resend send_async failed (error_type=%s)",
                exc.__class__.__name__,
            )
            raise EmailDeliveryError("Failed to send email via Resend.") from exc

        message_id: Any = None
        if isinstance(response, Mapping):
            message_id = response.get("id")
        else:
            message_id = getattr(response, "id", None)

        if not isinstance(message_id, str) or not message_id.strip():
            raise EmailDeliveryError("Resend response did not return a message id.")

        return message_id.strip()

    async def send_signup_otp(
        self,
        *,
        to_email: str,
        display_name: str,
        otp_code: str,
        expires_minutes: int,
        idempotency_key: str,
    ) -> str:
        html_body, text_body = _render_signup_otp_bodies(
            display_name=display_name,
            otp_code=otp_code,
            expires_minutes=expires_minutes,
        )
        return await self._send(
            from_email=self._from_email,
            to_email=to_email,
            subject=_OTP_SUBJECT,
            html_body=html_body,
            text_body=text_body,
            idempotency_key=idempotency_key,
        )

    async def send_welcome_email(
        self,
        *,
        to_email: str,
        display_name: str,
        dashboard_url: str,
        idempotency_key: str,
    ) -> str:
        html_body, text_body = _render_welcome_bodies(
            display_name=display_name,
            dashboard_url=dashboard_url,
        )
        return await self._send(
            from_email=self._welcome_from_email,
            to_email=to_email,
            subject=_WELCOME_SUBJECT,
            html_body=html_body,
            text_body=text_body,
            idempotency_key=idempotency_key,
        )

    async def get_email_delivery_status(
        self,
        *,
        message_id: str,
    ) -> str | None:
        if not self._cfg.is_resend_configured:
            return None
        clean_id = _clean_single_line(message_id, "")
        if not clean_id:
            return None

        if resend.api_key != self._api_key:
            resend.api_key = self._api_key

        try:
            email_obj: Any = await resend.Emails.get_async(clean_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Resend get_async failed (error_type=%s)",
                exc.__class__.__name__,
            )
            return None

        if isinstance(email_obj, Mapping):
            last_event = email_obj.get("last_event")
        else:
            last_event = getattr(email_obj, "last_event", None)

        if isinstance(last_event, str) and last_event.strip():
            return last_event.strip().lower()
        return None


def get_email_service(
    cfg: Annotated[Settings, Depends(get_settings)],
) -> EmailService:
    """FastAPI dependency providing the configured transactional email service."""
    return ResendEmailService(cfg)


def _default_claim_owner() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def _sanitize_error_message(
    exc: BaseException,
    cfg: Settings,
    *,
    redact_values: Sequence[str] = (),
) -> str:
    raw = str(exc).strip() or exc.__class__.__name__
    candidates = [cfg.RESEND_API_KEY.strip(), *redact_values]
    for secret in candidates:
        cleaned = secret.strip()
        if cleaned and cleaned in raw:
            raw = raw.replace(cleaned, "[REDACTED]")
    return raw[:500]


def _map_provider_status(event: str) -> str:
    if event in _DELIVERED_PROVIDER_EVENTS:
        return "delivered"
    if event == "delivery_delayed":
        return "delivery_delayed"
    if event in ("bounced", "complained", "failed"):
        return event
    if event in ("canceled", "cancelled"):
        return "failed"
    return "accepted"


async def _get_delivery_status_safe(
    email_service: EmailService,
    message_id: str,
) -> str | None:
    getter = getattr(email_service, "get_email_delivery_status", None)
    if not callable(getter):
        return None
    try:
        status = await getter(message_id=message_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Outbox delivery status lookup failed (error_type=%s)",
            exc.__class__.__name__,
        )
        return None
    if isinstance(status, str) and status.strip():
        return status.strip().lower()
    return None


async def _claim_outbox_rows(
    conn: asyncpg.Connection,
    *,
    claim_owner: str,
    lease_seconds: int,
    max_attempts: int,
    idempotency_ttl_hours: int,
    outbox_id: UUID | None = None,
    batch_size: int = 1,
) -> list[asyncpg.Record]:
    """Atomically claim due or stale-leased email_outbox rows using SKIP LOCKED."""
    lease_interval = timedelta(seconds=lease_seconds)
    ttl_interval = timedelta(hours=idempotency_ttl_hours)

    if outbox_id is not None:
        id_or_limit_filter = "AND id = $5"
        limit_clause = ""
        sixth_arg: Any = outbox_id
    else:
        id_or_limit_filter = ""
        limit_clause = "LIMIT $5"
        sixth_arg = batch_size

    sql = f"""
        WITH candidates AS (
            SELECT
                id,
                (
                    resend_message_id IS NULL
                    AND attempt_count > 0
                    AND idempotency_window_expires_at IS NOT NULL
                    AND idempotency_window_expires_at <= NOW()
                ) AS ambiguous_expired,
                (
                    resend_message_id IS NULL
                    AND delivery_status = 'sending'
                    AND attempt_count >= $1
                    AND NOT (
                        attempt_count > 0
                        AND idempotency_window_expires_at IS NOT NULL
                        AND idempotency_window_expires_at <= NOW()
                    )
                ) AS lease_exhausted
            FROM email_outbox
            WHERE (
                (
                    delivery_status IN ('pending', 'failed')
                    AND next_attempt_at <= NOW()
                    AND attempt_count < $1
                )
                OR (
                    delivery_status = 'sending'
                    AND (lease_expires_at IS NULL OR lease_expires_at < NOW())
                )
            )
            {id_or_limit_filter}
            ORDER BY next_attempt_at ASC, created_at ASC
            {limit_clause}
            FOR UPDATE SKIP LOCKED
        )
        UPDATE email_outbox eo
        SET
            delivery_status = CASE
                WHEN candidates.ambiguous_expired THEN 'needs_reconciliation'
                WHEN candidates.lease_exhausted THEN 'dead_letter'
                ELSE 'sending'
            END,
            provider_delivery_status = CASE
                WHEN candidates.ambiguous_expired THEN 'ambiguous'
                WHEN candidates.lease_exhausted THEN 'failed'
                ELSE eo.provider_delivery_status
            END,
            claim_owner = CASE
                WHEN candidates.ambiguous_expired OR candidates.lease_exhausted THEN NULL
                ELSE $2
            END,
            claimed_at = CASE
                WHEN candidates.ambiguous_expired OR candidates.lease_exhausted THEN NULL
                ELSE NOW()
            END,
            lease_expires_at = CASE
                WHEN candidates.ambiguous_expired OR candidates.lease_exhausted THEN NULL
                ELSE NOW() + $3::interval
            END,
            idempotency_window_expires_at = COALESCE(
                eo.idempotency_window_expires_at,
                NOW() + $4::interval
            ),
            attempt_count = CASE
                WHEN candidates.ambiguous_expired
                     OR candidates.lease_exhausted
                     OR eo.resend_message_id IS NOT NULL
                THEN eo.attempt_count
                ELSE eo.attempt_count + 1
            END,
            last_error = CASE
                WHEN candidates.ambiguous_expired
                    THEN 'Idempotency window expired after ambiguous delivery attempt.'
                WHEN candidates.lease_exhausted
                    THEN 'Maximum delivery attempts exhausted after worker lease expiration.'
                ELSE eo.last_error
            END,
            updated_at = NOW()
        FROM candidates
        WHERE eo.id = candidates.id
        RETURNING
            eo.id,
            eo.event_key,
            eo.template_type,
            eo.recipient_email,
            eo.recipient_name,
            eo.attempt_count,
            eo.resend_message_id,
            eo.delivery_status,
            eo.provider_delivery_status,
            eo.idempotency_window_expires_at,
            candidates.ambiguous_expired,
            candidates.lease_exhausted
    """
    return await conn.fetch(
        sql,
        max_attempts,
        claim_owner,
        lease_interval,
        ttl_interval,
        sixth_arg,
    )


async def _reconcile_claimed_with_message_id(
    conn: asyncpg.Connection,
    row: Mapping[str, Any],
    email_service: EmailService,
) -> str:
    """Reconcile an outbox row that already has a recorded resend_message_id."""
    outbox_id = row["id"]
    message_id = str(row["resend_message_id"])
    event = await _get_delivery_status_safe(email_service, message_id)

    if event is not None and event in _DELIVERED_PROVIDER_EVENTS:
        await conn.execute(
            """
            UPDATE email_outbox
            SET delivery_status = 'delivered',
                provider_delivery_status = 'delivered',
                last_event_type = $2,
                accepted_at = COALESCE(accepted_at, sent_at, NOW()),
                sent_at = COALESCE(sent_at, NOW()),
                delivered_at = COALESCE(delivered_at, NOW()),
                claim_owner = NULL,
                claimed_at = NULL,
                lease_expires_at = NULL,
                last_error = NULL,
                updated_at = NOW()
            WHERE id = $1
            """,
            outbox_id,
            event,
        )
        return "delivered"

    if event is not None and event in _TERMINAL_FAILURE_PROVIDER_EVENTS:
        mapped = _map_provider_status(event)
        await conn.execute(
            """
            UPDATE email_outbox
            SET delivery_status = 'needs_reconciliation',
                provider_delivery_status = $2,
                last_event_type = $3,
                claim_owner = NULL,
                claimed_at = NULL,
                lease_expires_at = NULL,
                last_error = $4,
                updated_at = NOW()
            WHERE id = $1
            """,
            outbox_id,
            mapped,
            event,
            f"Provider reported delivery event: {event}",
        )
        return "needs_reconciliation"

    mapped = _map_provider_status(event) if event is not None else "accepted"
    await conn.execute(
        """
        UPDATE email_outbox
        SET delivery_status = 'accepted',
            provider_delivery_status = $2,
            last_event_type = COALESCE($3, last_event_type),
            accepted_at = COALESCE(accepted_at, sent_at, NOW()),
            sent_at = COALESCE(sent_at, NOW()),
            claim_owner = NULL,
            claimed_at = NULL,
            lease_expires_at = NULL,
            last_error = NULL,
            updated_at = NOW()
        WHERE id = $1
        """,
        outbox_id,
        mapped,
        event,
    )
    return "accepted"


async def _deliver_claimed_row(
    conn: asyncpg.Connection,
    row: Mapping[str, Any],
    email_service: EmailService,
    cfg: Settings,
) -> str:
    """Process one already-claimed email_outbox row and return its resulting status."""
    outbox_id = row["id"]

    if row["ambiguous_expired"] or row["delivery_status"] == "needs_reconciliation":
        logger.warning(
            "Outbox entry moved to needs_reconciliation after idempotency window expiry "
            "(outbox_id=%s)",
            outbox_id,
        )
        return "needs_reconciliation"

    if row["lease_exhausted"] or row["delivery_status"] == "dead_letter":
        logger.warning(
            "Outbox entry moved to dead_letter after lease expiry at max attempts "
            "(outbox_id=%s)",
            outbox_id,
        )
        return "dead_letter"

    if row["resend_message_id"]:
        try:
            return await _reconcile_claimed_with_message_id(conn, row, email_service)
        except (asyncpg.PostgresError, OSError, TimeoutError) as exc:
            logger.warning(
                "Failed to reconcile claimed outbox entry (outbox_id=%s, error_type=%s)",
                outbox_id,
                exc.__class__.__name__,
            )
            return "failed"

    try:
        template_type = row["template_type"]
        if template_type and template_type != "welcome":
            raise EmailDeliveryError(
                f"Unsupported outbox template_type '{template_type}'."
            )

        dashboard_url = f"{cfg.PUBLIC_WEB_URL.rstrip('/')}/chat"
        display_name = (row["recipient_name"] or "").strip() or "there"
        message_id = await email_service.send_welcome_email(
            to_email=row["recipient_email"],
            display_name=display_name,
            dashboard_url=dashboard_url,
            idempotency_key=row["event_key"],
        )
        await conn.execute(
            """
            UPDATE email_outbox
            SET delivery_status = 'accepted',
                provider_delivery_status = 'accepted',
                resend_message_id = $2,
                accepted_at = NOW(),
                sent_at = COALESCE(sent_at, NOW()),
                claim_owner = NULL,
                claimed_at = NULL,
                lease_expires_at = NULL,
                last_error = NULL,
                updated_at = NOW()
            WHERE id = $1
            """,
            outbox_id,
            message_id,
        )
        return "accepted"
    except (
        EmailDeliveryError,
        asyncpg.PostgresError,
        OSError,
        TimeoutError,
        ValueError,
    ) as exc:
        attempt_count = int(row["attempt_count"])
        is_exhausted = attempt_count >= cfg.OUTBOX_MAX_ATTEMPTS
        next_status = "dead_letter" if is_exhausted else "failed"
        exponent = min(max(attempt_count, 0), 30)
        backoff_seconds = min(
            cfg.OUTBOX_MAX_BACKOFF_SECONDS,
            cfg.OUTBOX_BASE_BACKOFF_SECONDS * (2**exponent),
        )
        backoff_interval = timedelta(seconds=backoff_seconds)
        sanitized_error = _sanitize_error_message(
            exc,
            cfg,
            redact_values=(str(row["recipient_email"]),),
        )
        logger.warning(
            "Outbox email delivery failed (outbox_id=%s, attempt=%d, next_status=%s, error_type=%s)",
            outbox_id,
            attempt_count,
            next_status,
            exc.__class__.__name__,
        )
        try:
            await conn.execute(
                """
                UPDATE email_outbox
                SET delivery_status = $2,
                    provider_delivery_status = 'failed',
                    claim_owner = NULL,
                    claimed_at = NULL,
                    lease_expires_at = NULL,
                    last_error = $3,
                    next_attempt_at = CASE
                        WHEN $2 = 'dead_letter' THEN next_attempt_at
                        ELSE NOW() + $4::interval
                    END,
                    updated_at = NOW()
                WHERE id = $1
                """,
                outbox_id,
                next_status,
                sanitized_error,
                backoff_interval,
            )
        except (asyncpg.PostgresError, OSError, TimeoutError) as db_exc:
            logger.warning(
                "Failed to record outbox failure state (outbox_id=%s, error_type=%s)",
                outbox_id,
                db_exc.__class__.__name__,
            )
        return next_status


async def deliver_outbox_entry(
    conn: asyncpg.Connection,
    outbox_id: UUID,
    email_service: EmailService,
    cfg: Settings,
    *,
    claim_owner: str | None = None,
) -> bool:
    """Atomically claim and deliver a single due/stale email_outbox row.

    Never raises delivery exceptions to the caller so post-signup welcome failures
    cannot roll back or fail account creation.
    """
    owner = claim_owner or _default_claim_owner()
    try:
        rows = await _claim_outbox_rows(
            conn,
            claim_owner=owner,
            lease_seconds=cfg.OUTBOX_WORKER_LEASE_SECONDS,
            max_attempts=cfg.OUTBOX_MAX_ATTEMPTS,
            idempotency_ttl_hours=cfg.OUTBOX_IDEMPOTENCY_TTL_HOURS,
            outbox_id=outbox_id,
        )
    except (asyncpg.PostgresError, OSError, TimeoutError) as claim_exc:
        logger.warning(
            "Failed to claim outbox entry (outbox_id=%s, error_type=%s)",
            outbox_id,
            claim_exc.__class__.__name__,
        )
        return False

    if not rows:
        return False

    outcome = await _deliver_claimed_row(conn, rows[0], email_service, cfg)
    return outcome in ("accepted", "delivered")


async def reconcile_accepted_outbox_emails(
    conn: asyncpg.Connection,
    email_service: EmailService,
    limit: int = 20,
) -> dict[str, int]:
    """Poll Resend delivery status for accepted rows awaiting final confirmation."""
    summary = {
        "checked": 0,
        "delivered": 0,
        "needs_reconciliation": 0,
    }
    getter = getattr(email_service, "get_email_delivery_status", None)
    if not callable(getter):
        return summary

    rows = await conn.fetch(
        """
        SELECT id, resend_message_id
        FROM email_outbox
        WHERE delivery_status IN ('accepted', 'sent')
          AND resend_message_id IS NOT NULL
          AND delivered_at IS NULL
        ORDER BY updated_at ASC
        LIMIT $1
        """,
        limit,
    )
    for row in rows:
        summary["checked"] += 1
        outbox_id = row["id"]
        event = await _get_delivery_status_safe(
            email_service, str(row["resend_message_id"])
        )
        if event is None:
            continue

        mapped = _map_provider_status(event)
        if event in _DELIVERED_PROVIDER_EVENTS:
            await conn.execute(
                """
                UPDATE email_outbox
                SET delivery_status = 'delivered',
                    provider_delivery_status = 'delivered',
                    last_event_type = $2,
                    accepted_at = COALESCE(accepted_at, sent_at, NOW()),
                    delivered_at = COALESCE(delivered_at, NOW()),
                    updated_at = NOW()
                WHERE id = $1
                  AND delivery_status IN ('accepted', 'sent')
                """,
                outbox_id,
                event,
            )
            summary["delivered"] += 1
        elif event in _TERMINAL_FAILURE_PROVIDER_EVENTS:
            await conn.execute(
                """
                UPDATE email_outbox
                SET delivery_status = 'needs_reconciliation',
                    provider_delivery_status = $2,
                    last_event_type = $3,
                    last_error = $4,
                    updated_at = NOW()
                WHERE id = $1
                  AND delivery_status IN ('accepted', 'sent')
                """,
                outbox_id,
                mapped,
                event,
                f"Provider reported delivery event: {event}",
            )
            summary["needs_reconciliation"] += 1
        else:
            await conn.execute(
                """
                UPDATE email_outbox
                SET provider_delivery_status = $2,
                    last_event_type = $3,
                    updated_at = NOW()
                WHERE id = $1
                  AND delivery_status IN ('accepted', 'sent')
                """,
                outbox_id,
                mapped,
                event,
            )

    return summary


async def process_outbox_batch(
    conn: asyncpg.Connection,
    email_service: EmailService,
    cfg: Settings,
    *,
    claim_owner: str | None = None,
    batch_size: int | None = None,
    reconcile: bool = True,
) -> dict[str, int]:
    """Claim and process a batch of due/stale email_outbox rows and optionally reconcile."""
    owner = claim_owner or _default_claim_owner()
    effective_batch = batch_size if batch_size is not None else cfg.OUTBOX_WORKER_BATCH_SIZE

    summary = {
        "claimed": 0,
        "accepted": 0,
        "delivered": 0,
        "failed": 0,
        "dead_letter": 0,
        "needs_reconciliation": 0,
        "reconciled_checked": 0,
        "reconciled_delivered": 0,
        "reconciled_needs_reconciliation": 0,
    }

    rows = await _claim_outbox_rows(
        conn,
        claim_owner=owner,
        lease_seconds=cfg.OUTBOX_WORKER_LEASE_SECONDS,
        max_attempts=cfg.OUTBOX_MAX_ATTEMPTS,
        idempotency_ttl_hours=cfg.OUTBOX_IDEMPOTENCY_TTL_HOURS,
        outbox_id=None,
        batch_size=effective_batch,
    )
    summary["claimed"] = len(rows)

    for row in rows:
        outcome = await _deliver_claimed_row(conn, row, email_service, cfg)
        if outcome in summary:
            summary[outcome] += 1

    if reconcile:
        reconcile_summary = await reconcile_accepted_outbox_emails(
            conn, email_service, limit=effective_batch
        )
        summary["reconciled_checked"] = reconcile_summary["checked"]
        summary["reconciled_delivered"] = reconcile_summary["delivered"]
        summary["reconciled_needs_reconciliation"] = reconcile_summary[
            "needs_reconciliation"
        ]

    return summary


async def get_outbox_metrics(conn: asyncpg.Connection) -> dict[str, int]:
    """Return email_outbox row counts grouped by lifecycle status."""
    counts = {status: 0 for status in OUTBOX_METRIC_STATUSES}
    rows = await conn.fetch(
        """
        SELECT delivery_status, COUNT(*) AS total
        FROM email_outbox
        GROUP BY delivery_status
        """
    )
    for row in rows:
        status = row["delivery_status"]
        if status in counts:
            counts[status] = int(row["total"])
    return counts


async def retry_pending_outbox_emails(
    conn: asyncpg.Connection,
    email_service: EmailService,
    cfg: Settings,
    limit: int = 10,
) -> int:
    """Retry due pending/failed email_outbox rows and return the number accepted/delivered."""
    summary = await process_outbox_batch(
        conn,
        email_service,
        cfg,
        batch_size=limit,
        reconcile=False,
    )
    return summary["accepted"] + summary["delivered"]
