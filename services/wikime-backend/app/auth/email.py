import html
import logging
from collections.abc import Mapping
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
        f"Hi {clean_name},\n\n"
        f"Your WikiMe verification code is:\n\n"
        f"{clean_code}\n\n"
        f"This code expires in {expires_minutes} {unit}.\n\n"
        f"If you did not request a WikiMe account, you can safely ignore this email.\n"
    )

    html_body = (
        '<!DOCTYPE html>'
        '<html lang="en">'
        '<head>'
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">'
        f"<title>{_OTP_SUBJECT}</title>"
        "</head>"
        '<body style="margin:0;padding:24px;background-color:#f9fafb;'
        'font-family:-apple-system,BlinkMacSystemFont,\'Segoe UI\',Roboto,Helvetica,Arial,sans-serif;'
        'color:#111827;line-height:1.5;">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
        'style="max-width:560px;margin:0 auto;background-color:#ffffff;'
        'border:1px solid #e5e7eb;border-radius:8px;">'
        "<tr>"
        '<td style="padding:32px;">'
        '<h1 style="margin:0 0 16px 0;font-size:20px;font-weight:600;color:#111827;">'
        "Verify your email address"
        "</h1>"
        f'<p style="margin:0 0 16px 0;font-size:15px;color:#1f2937;">Hi {escaped_name},</p>'
        '<p style="margin:0 0 20px 0;font-size:15px;color:#1f2937;">'
        "Enter the following 6-digit verification code to finish creating your WikiMe account:"
        "</p>"
        '<div role="region" aria-label="Verification code" '
        'style="margin:0 0 20px 0;padding:16px 20px;background-color:#f3f4f6;'
        'border:1px solid #d1d5db;border-radius:6px;text-align:center;'
        "font-family:ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,'Liberation Mono',monospace;"
        'font-size:32px;font-weight:700;letter-spacing:6px;color:#111827;">'
        f"{escaped_code}"
        "</div>"
        '<p style="margin:0 0 16px 0;font-size:14px;color:#374151;">'
        f"This code expires in <strong>{expires_minutes} {unit}</strong>."
        "</p>"
        '<p style="margin:0;font-size:13px;color:#4b5563;">'
        "If you did not request this email, you can safely ignore it—no account will be created."
        "</p>"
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
        f"Hi {clean_name},\n\n"
        f"Welcome to WikiMe! Your personal knowledge workspace is ready.\n\n"
        f"Open your workspace: {validated_url}\n\n"
        f"— The WikiMe Team\n"
    )

    html_body = (
        '<!DOCTYPE html>'
        '<html lang="en">'
        '<head>'
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">'
        f"<title>{_WELCOME_SUBJECT}</title>"
        "</head>"
        '<body style="margin:0;padding:24px;background-color:#f9fafb;'
        'font-family:-apple-system,BlinkMacSystemFont,\'Segoe UI\',Roboto,Helvetica,Arial,sans-serif;'
        'color:#111827;line-height:1.5;">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
        'style="max-width:560px;margin:0 auto;background-color:#ffffff;'
        'border:1px solid #e5e7eb;border-radius:8px;">'
        "<tr>"
        '<td style="padding:32px;">'
        '<h1 style="margin:0 0 16px 0;font-size:20px;font-weight:600;color:#111827;">'
        "Welcome to WikiMe"
        "</h1>"
        f'<p style="margin:0 0 16px 0;font-size:15px;color:#1f2937;">Hi {escaped_name},</p>'
        '<p style="margin:0 0 24px 0;font-size:15px;color:#1f2937;">'
        "Your personal WikiMe knowledge workspace is ready. Capture notes, organize sources, "
        "and chat with your knowledge base in one place."
        "</p>"
        '<p style="margin:0 0 24px 0;">'
        f'<a href="{escaped_url}" '
        'style="display:inline-block;padding:12px 20px;background-color:#111827;'
        'color:#ffffff;text-decoration:none;font-size:15px;font-weight:600;border-radius:6px;">'
        "Open your workspace"
        "</a>"
        "</p>"
        '<p style="margin:0;font-size:13px;color:#4b5563;">'
        f'Or copy and paste this link into your browser: <a href="{escaped_url}" '
        f'style="color:#111827;">{escaped_url}</a>'
        "</p>"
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

    async def _send(
        self,
        *,
        to_email: str,
        subject: str,
        html_body: str,
        text_body: str,
        idempotency_key: str,
    ) -> str:
        if not self._cfg.is_resend_configured:
            raise EmailDeliveryError("Resend email delivery is not configured.")

        recipient = _clean_single_line(to_email, "")
        if not recipient:
            raise EmailDeliveryError("Recipient email must not be empty.")

        params = cast(
            resend.Emails.SendParams,
            {
                "from": self._from_email,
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
            to_email=to_email,
            subject=_WELCOME_SUBJECT,
            html_body=html_body,
            text_body=text_body,
            idempotency_key=idempotency_key,
        )


def get_email_service(
    cfg: Annotated[Settings, Depends(get_settings)],
) -> EmailService:
    """FastAPI dependency providing the configured transactional email service."""
    return ResendEmailService(cfg)


def _sanitize_error_message(exc: BaseException, cfg: Settings) -> str:
    raw = str(exc).strip() or exc.__class__.__name__
    api_key = cfg.RESEND_API_KEY.strip()
    if api_key and api_key in raw:
        raw = raw.replace(api_key, "[REDACTED]")
    return raw[:500]


async def deliver_outbox_entry(
    conn: asyncpg.Connection,
    outbox_id: UUID,
    email_service: EmailService,
    cfg: Settings,
) -> bool:
    """Atomically claim and deliver a single pending/failed email_outbox row.

    Never raises delivery exceptions to the caller so post-signup welcome failures
    cannot roll back or fail account creation.
    """
    try:
        row = await conn.fetchrow(
            """
            UPDATE email_outbox
            SET delivery_status = 'sending',
                updated_at = NOW()
            WHERE id = $1
              AND delivery_status IN ('pending', 'failed')
            RETURNING id, event_key, template_type, recipient_email, recipient_name, attempt_count
            """,
            outbox_id,
        )
    except (asyncpg.PostgresError, OSError, TimeoutError) as claim_exc:
        logger.warning(
            "Failed to claim outbox entry (outbox_id=%s, error_type=%s)",
            outbox_id,
            claim_exc.__class__.__name__,
        )
        return False

    if row is None:
        return False

    try:
        template_type = row["template_type"]
        if template_type and template_type != "welcome":
            raise EmailDeliveryError(f"Unsupported outbox template_type '{template_type}'.")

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
            SET delivery_status = 'sent',
                resend_message_id = $2,
                attempt_count = attempt_count + 1,
                sent_at = NOW(),
                last_error = NULL,
                updated_at = NOW()
            WHERE id = $1
            """,
            outbox_id,
            message_id,
        )
        return True
    except (EmailDeliveryError, asyncpg.PostgresError, OSError, TimeoutError, ValueError) as exc:
        attempt_count = int(row["attempt_count"])
        backoff_seconds = min(3600, (2 ** (attempt_count + 1)) * 30)
        backoff_interval = timedelta(seconds=backoff_seconds)
        sanitized_error = _sanitize_error_message(exc, cfg)
        logger.warning(
            "Outbox email delivery failed (outbox_id=%s, attempt=%d, error_type=%s)",
            outbox_id,
            attempt_count + 1,
            exc.__class__.__name__,
        )
        try:
            await conn.execute(
                """
                UPDATE email_outbox
                SET delivery_status = 'failed',
                    attempt_count = attempt_count + 1,
                    last_error = $2,
                    next_attempt_at = NOW() + $3::interval,
                    updated_at = NOW()
                WHERE id = $1
                """,
                outbox_id,
                sanitized_error,
                backoff_interval,
            )
        except (asyncpg.PostgresError, OSError, TimeoutError) as db_exc:
            logger.warning(
                "Failed to record outbox failure state (outbox_id=%s, error_type=%s)",
                outbox_id,
                db_exc.__class__.__name__,
            )
        return False


async def retry_pending_outbox_emails(
    conn: asyncpg.Connection,
    email_service: EmailService,
    cfg: Settings,
    limit: int = 10,
) -> int:
    """Retry due pending/failed email_outbox rows and return the number delivered."""
    rows = await conn.fetch(
        """
        SELECT id
        FROM email_outbox
        WHERE delivery_status IN ('pending', 'failed')
          AND next_attempt_at <= NOW()
          AND attempt_count < 5
        ORDER BY next_attempt_at ASC
        LIMIT $1
        """,
        limit,
    )
    delivered_count = 0
    for row in rows:
        if await deliver_outbox_entry(conn, row["id"], email_service, cfg):
            delivered_count += 1
    return delivered_count
