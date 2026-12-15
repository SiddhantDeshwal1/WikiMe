import hmac
import math
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, cast
from urllib.parse import urlencode

import asyncpg
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app import wake
from app.auth import repository
from app.auth.email import (
    EmailDeliveryError,
    EmailService,
    deliver_outbox_entry,
    get_email_service,
)
from app.auth.oauth import (
    SUPPORTED_OAUTH_PROVIDERS,
    OAuthFlowError,
    OAuthProvider,
    OAuthProviderClient,
    get_oauth_client,
)
from app.auth.schemas import (
    AuthCapabilitiesResponse,
    CapabilityFlag,
    ConnectedIdentityItem,
    IdentitiesResponse,
    LoginRequest,
    LogoutResponse,
    MeResponse,
    OAuthCapabilities,
    OAuthExchangeRequest,
    OAuthLinkStartResponse,
    SignupChallengeResponse,
    SignupResendRequest,
    SignupStartRequest,
    SignupVerifyRequest,
    TokenResponse,
    UpdatePreferencesRequest,
    UserSummary,
    WorkspaceSummary,
)
from app.cache import CacheDep, CacheService, build_cached_json_response
from app.config import Settings, get_settings
from app.db import get_conn
from app.security import (
    create_access_token,
    decode_access_token,
    generate_opaque_token,
    generate_otp_code,
    generate_pkce_pair,
    generate_refresh_token,
    hash_opaque_token,
    hash_otp_code,
    hash_password,
    hash_refresh_token,
    verify_dummy_password,
    verify_password,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

_bearer_scheme = HTTPBearer(auto_error=False)
_INVALID_CREDENTIALS_MSG = "Invalid email or password."

DbConnDep = Annotated[asyncpg.Connection, Depends(get_conn)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
BearerDep = Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)]
EmailServiceDep = Annotated[EmailService, Depends(get_email_service)]
OAuthClientDep = Annotated[OAuthProviderClient, Depends(get_oauth_client)]


def _set_refresh_cookie(response: Response, raw_token: str, cfg: Settings) -> None:
    response.set_cookie(
        key=cfg.REFRESH_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        secure=cfg.COOKIE_SECURE,
        samesite="lax",
        path=cfg.REFRESH_COOKIE_PATH,
        max_age=cfg.REFRESH_TOKEN_TTL_DAYS * 86400,
    )


def _clear_refresh_cookie(response: Response, cfg: Settings) -> None:
    response.delete_cookie(
        key=cfg.REFRESH_COOKIE_NAME,
        path=cfg.REFRESH_COOKIE_PATH,
        httponly=True,
        secure=cfg.COOKIE_SECURE,
        samesite="lax",
    )


def _set_oauth_state_cookie(response: Response, raw_binding: str, cfg: Settings) -> None:
    response.set_cookie(
        key=cfg.OAUTH_STATE_COOKIE_NAME,
        value=raw_binding,
        httponly=True,
        secure=cfg.COOKIE_SECURE,
        samesite="lax",
        path=cfg.REFRESH_COOKIE_PATH,
        max_age=cfg.OAUTH_STATE_TTL_SECONDS,
    )


def _clear_oauth_state_cookie(response: Response, cfg: Settings) -> None:
    response.delete_cookie(
        key=cfg.OAUTH_STATE_COOKIE_NAME,
        path=cfg.REFRESH_COOKIE_PATH,
        httponly=True,
        secure=cfg.COOKIE_SECURE,
        samesite="lax",
    )


def _unauthorized_with_cleared_cookie(detail: str, cfg: Settings) -> JSONResponse:
    error_response = JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content={"detail": detail},
    )
    _clear_refresh_cookie(error_response, cfg)
    return error_response


def _extract_client_ip(request: Request) -> str | None:
    forwarded_for = request.headers.get("x-forwarded-for")
    if forwarded_for:
        first_ip = forwarded_for.split(",")[0].strip()
        if first_ip:
            return first_ip[:64]
    if request.client and request.client.host:
        return request.client.host[:64]
    return None


def _extract_user_agent(request: Request) -> str | None:
    user_agent = request.headers.get("user-agent")
    if not user_agent:
        return None
    return user_agent[:512]


def _record_field(row: Mapping[str, Any], key: str, default: Any = None) -> Any:
    try:
        return row[key]
    except (KeyError, IndexError):
        return default


def _build_user_and_workspace(
    row: Mapping[str, Any],
) -> tuple[UserSummary, WorkspaceSummary | None]:
    privacy_ack_at = _record_field(row, "privacy_notice_acknowledged_at")
    share_testing_data = bool(_record_field(row, "share_testing_data", False))
    preferred_model_profile = str(
        _record_field(row, "preferred_model_profile", "everyday") or "everyday"
    )
    preferred_effort_everyday = str(
        _record_field(row, "preferred_effort_everyday", "low") or "low"
    )
    preferred_effort_reasoning = str(
        _record_field(row, "preferred_effort_reasoning", "high") or "high"
    )
    user = UserSummary(
        id=row["user_id"],
        email=row["email"],
        display_name=row["display_name"],
        is_active=row["is_active"],
        share_testing_data=share_testing_data,
        privacy_notice_acknowledged=privacy_ack_at is not None,
        privacy_notice_acknowledged_at=privacy_ack_at,
        preferred_model_profile=preferred_model_profile,  # type: ignore[arg-type]
        preferred_effort_everyday=preferred_effort_everyday,  # type: ignore[arg-type]
        preferred_effort_reasoning=preferred_effort_reasoning,  # type: ignore[arg-type]
    )
    workspace: WorkspaceSummary | None = None
    if row["workspace_id"] is not None:
        workspace = WorkspaceSummary(
            id=row["workspace_id"],
            org_id=row["org_id"],
            name=row["workspace_name"],
            role=row["workspace_role"],
        )
    return user, workspace


async def _issue_session_response(
    conn: asyncpg.Connection,
    user_record: Mapping[str, Any],
    request: Request,
    response: Response,
    cfg: Settings,
) -> TokenResponse:
    """Create a refresh session, set the HttpOnly cookie, and return TokenResponse."""
    now = datetime.now(UTC)
    raw_refresh = generate_refresh_token()
    token_hash = hash_refresh_token(raw_refresh)
    session_id = uuid.uuid4()
    family_id = uuid.uuid4()
    expires_at = now + timedelta(days=cfg.REFRESH_TOKEN_TTL_DAYS)

    await repository.create_refresh_session(
        conn,
        session_id=session_id,
        user_id=user_record["user_id"],
        family_id=family_id,
        token_hash=token_hash,
        expires_at=expires_at,
        user_agent=_extract_user_agent(request),
        ip_address=_extract_client_ip(request),
    )

    user, workspace = _build_user_and_workspace(user_record)
    access_token, expires_in = create_access_token(
        user_id=user.id,
        email=user.email,
        org_id=workspace.org_id if workspace else None,
        workspace_id=workspace.id if workspace else None,
        role=workspace.role if workspace else None,
        settings=cfg,
    )

    _set_refresh_cookie(response, raw_refresh, cfg)
    return TokenResponse(
        access_token=access_token,
        token_type="bearer",
        expires_in=expires_in,
        user=user,
        workspace=workspace,
    )


def _unauthorized_bearer_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing authentication credentials.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _decode_bearer_identity(
    credentials: HTTPAuthorizationCredentials | None,
    cfg: Settings,
) -> tuple[uuid.UUID, uuid.UUID | None]:
    """Decode Bearer JWT and return `(user_id, workspace_id)` or raise 401."""
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not credentials.credentials
    ):
        raise _unauthorized_bearer_error()

    try:
        claims = decode_access_token(credentials.credentials, cfg)
        user_id = uuid.UUID(str(claims["sub"]))
        raw_workspace_id = claims.get("workspace_id")
        workspace_id = uuid.UUID(str(raw_workspace_id)) if raw_workspace_id else None
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise _unauthorized_bearer_error() from exc

    return user_id, workspace_id


async def _require_authenticated_user(
    credentials: BearerDep,
    conn: DbConnDep,
    cfg: SettingsDep,
) -> Mapping[str, Any]:
    """Validate Bearer JWT credentials and load the active user and workspace."""
    user_id, workspace_id = _decode_bearer_identity(credentials, cfg)
    record = await repository.get_user_with_workspace_by_id(conn, user_id, workspace_id)
    if record is None or not record["is_active"]:
        raise _unauthorized_bearer_error()

    return record


def _validate_oauth_provider(provider: str) -> OAuthProvider:
    normalized = provider.strip().lower()
    if normalized not in SUPPORTED_OAUTH_PROVIDERS:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Unsupported authentication provider.",
        )
    return cast(OAuthProvider, normalized)


def _build_web_callback_redirect(
    cfg: Settings,
    *,
    code: str | None = None,
    error: str | None = None,
    provider: str | None = None,
    intent: str | None = None,
    clear_state_cookie: bool = False,
) -> RedirectResponse:
    params: dict[str, str] = {}
    if code is not None:
        params["code"] = code
    if error is not None:
        params["error"] = error
    if provider is not None:
        params["provider"] = provider
    if intent is not None:
        params["intent"] = intent

    base_url = f"{cfg.PUBLIC_WEB_URL.rstrip('/')}/auth/callback"
    url = f"{base_url}?{urlencode(params)}" if params else base_url
    redirect_resp = RedirectResponse(url=url, status_code=status.HTTP_302_FOUND)
    if clear_state_cookie:
        _clear_oauth_state_cookie(redirect_resp, cfg)
    return redirect_resp


def _build_identities_response(
    email: str,
    has_password: bool,
    rows: Sequence[Mapping[str, Any]],
    cfg: Settings,
) -> IdentitiesResponse:
    usable_count = (1 if has_password else 0) + len(rows)
    can_unlink = usable_count > 1
    enabled = [
        provider
        for provider, configured in (
            ("google", cfg.is_google_configured),
            ("github", cfg.is_github_configured),
        )
        if configured
    ]
    return IdentitiesResponse(
        email=email,
        has_password=has_password,
        enabled_providers=enabled,
        identities=[
            ConnectedIdentityItem(
                provider=row["provider"],
                provider_email=row["provider_email"],
                connected_at=row["created_at"],
                can_unlink=can_unlink,
            )
            for row in rows
        ],
    )


def _daily_send_limit_response() -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={
            "detail": "Too many verification emails requested. Please try again later.",
            "code": "DAILY_SEND_LIMIT_EXCEEDED",
            "retry_after": 3600,
        },
        headers={"Retry-After": "3600"},
    )


def _email_already_exists_response() -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={
            "detail": "An account with this email already exists. Please sign in instead.",
            "code": "EMAIL_ALREADY_EXISTS",
        },
    )


def _email_delivery_failed_response() -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={
            "detail": "Unable to send verification email right now. Please try again.",
            "code": "EMAIL_DELIVERY_FAILED",
        },
    )


class _ChallengeTransactionAbort(Exception):
    """Internal control-flow exception to roll back a signup challenge transaction."""

    def __init__(self, response: Response | SignupChallengeResponse) -> None:
        self.response = response
        super().__init__("Aborting signup challenge transaction")


async def _send_signup_otp_or_503(
    email_service: EmailService,
    *,
    to_email: str,
    display_name: str,
    otp_code: str,
    expires_minutes: int,
    idempotency_key: str,
) -> JSONResponse | None:
    try:
        await email_service.send_signup_otp(
            to_email=to_email,
            display_name=display_name,
            otp_code=otp_code,
            expires_minutes=expires_minutes,
            idempotency_key=idempotency_key,
        )
    except EmailDeliveryError:
        return _email_delivery_failed_response()
    except Exception:  # noqa: BLE001
        return _email_delivery_failed_response()
    return None


async def _persist_and_send_signup_challenge(
    conn: asyncpg.Connection,
    *,
    email_service: EmailService,
    cfg: Settings,
    request: Request,
    email: str,
    display_name: str,
    password_hash: str,
    client_ip: str | None,
    conflict_response: Response | SignupChallengeResponse,
    success_response: SignupChallengeResponse,
) -> Response | SignupChallengeResponse:
    """Persist a signup OTP challenge and send it atomically inside one DB transaction."""
    challenge_id = uuid.uuid4()
    otp_code = generate_otp_code()
    otp_hash = hash_otp_code(email, otp_code, cfg.JWT_SECRET)

    try:
        async with conn.transaction():
            now = datetime.now(UTC)
            created = await repository.create_signup_challenge(
                conn,
                challenge_id=challenge_id,
                email=email,
                display_name=display_name,
                password_hash=password_hash,
                otp_hash=otp_hash,
                expires_at=now + timedelta(seconds=cfg.SIGNUP_OTP_TTL_SECONDS),
                resend_available_at=now
                + timedelta(seconds=cfg.SIGNUP_RESEND_COOLDOWN_SECONDS),
                max_attempts=cfg.SIGNUP_MAX_VERIFY_ATTEMPTS,
                ip_address=client_ip,
                user_agent=_extract_user_agent(request),
            )
            if not created:
                raise _ChallengeTransactionAbort(conflict_response)

            delivery_error = await _send_signup_otp_or_503(
                email_service,
                to_email=email,
                display_name=display_name,
                otp_code=otp_code,
                expires_minutes=max(1, cfg.SIGNUP_OTP_TTL_SECONDS // 60),
                idempotency_key=f"signup-otp:{challenge_id}",
            )
            if delivery_error is not None:
                raise _ChallengeTransactionAbort(delivery_error)
    except _ChallengeTransactionAbort as abort:
        return abort.response

    return success_response


@router.get(
    "/capabilities",
    response_model=AuthCapabilitiesResponse,
    summary="Get Public Auth Capabilities",
)
async def get_auth_capabilities(
    response: Response,
    cfg: SettingsDep,
) -> AuthCapabilitiesResponse:
    """Return non-secret auth method availability without exposing provider secrets."""
    response.headers["Cache-Control"] = "no-store"
    return AuthCapabilitiesResponse(
        email_signup=CapabilityFlag(enabled=cfg.is_resend_configured),
        oauth=OAuthCapabilities(
            google=CapabilityFlag(enabled=cfg.is_google_configured),
            github=CapabilityFlag(enabled=cfg.is_github_configured),
        ),
    )


@router.post(
    "/signup/start",
    response_model=SignupChallengeResponse,
    summary="Start Email Signup",
)
async def signup_start(
    payload: SignupStartRequest,
    request: Request,
    conn: DbConnDep,
    cfg: SettingsDep,
    email_service: EmailServiceDep,
):
    """Validate signup details, persist the challenge, and send an email OTP atomically."""
    if not cfg.is_resend_configured:
        return _email_delivery_failed_response()
    display_name = payload.display_name.strip()
    if not display_name:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "detail": "Display name is required.",
                "code": "INVALID_DISPLAY_NAME",
            },
        )

    if len(payload.password) < 8 or payload.password.isspace():
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "detail": "Password must be at least 8 characters.",
                "code": "WEAK_PASSWORD",
            },
        )

    normalized_email = payload.email.strip().lower()
    password_hash = hash_password(payload.password)

    if await repository.user_exists_by_email(conn, normalized_email):
        return _email_already_exists_response()

    client_ip = _extract_client_ip(request)
    email_count = await repository.count_recent_signup_challenges_by_email(
        conn, normalized_email
    )
    ip_count = (
        await repository.count_recent_signup_challenges_by_ip(conn, client_ip)
        if client_ip is not None
        else 0
    )
    if email_count >= cfg.SIGNUP_DAILY_EMAIL_CAP or (
        client_ip is not None and ip_count >= cfg.SIGNUP_DAILY_IP_CAP
    ):
        return _daily_send_limit_response()

    return await _persist_and_send_signup_challenge(
        conn,
        email_service=email_service,
        cfg=cfg,
        request=request,
        email=normalized_email,
        display_name=display_name,
        password_hash=password_hash,
        client_ip=client_ip,
        conflict_response=_email_already_exists_response(),
        success_response=SignupChallengeResponse(
            status="verification_required",
            email=normalized_email,
            expires_in=cfg.SIGNUP_OTP_TTL_SECONDS,
            resend_cooldown_seconds=cfg.SIGNUP_RESEND_COOLDOWN_SECONDS,
        ),
    )


@router.post(
    "/signup/resend",
    response_model=SignupChallengeResponse,
    summary="Resend Signup OTP",
)
async def signup_resend(
    payload: SignupResendRequest,
    request: Request,
    conn: DbConnDep,
    cfg: SettingsDep,
    email_service: EmailServiceDep,
):
    """Issue a fresh signup OTP code atomically when resend cooldown and rate caps allow."""
    if not cfg.is_resend_configured:
        return _email_delivery_failed_response()
    normalized_email = payload.email.strip().lower()
    client_ip = _extract_client_ip(request)
    if client_ip is not None:
        ip_count = await repository.count_recent_signup_challenges_by_ip(conn, client_ip)
        if ip_count >= cfg.SIGNUP_DAILY_IP_CAP:
            return _daily_send_limit_response()

    generic_response = SignupChallengeResponse(
        status="verification_required",
        email=normalized_email,
        expires_in=cfg.SIGNUP_OTP_TTL_SECONDS,
        resend_cooldown_seconds=cfg.SIGNUP_RESEND_COOLDOWN_SECONDS,
    )

    if await repository.user_exists_by_email(conn, normalized_email):
        return generic_response

    latest = await repository.get_latest_unconsumed_signup_challenge(
        conn, normalized_email
    )
    if latest is None:
        return generic_response

    now = datetime.now(UTC)
    if latest["invalidated_at"] is None and latest["resend_available_at"] > now:
        retry_after = max(
            1, math.ceil((latest["resend_available_at"] - now).total_seconds())
        )
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={
                "detail": "Please wait before requesting another verification code.",
                "code": "RESEND_COOLDOWN",
                "retry_after": retry_after,
            },
            headers={"Retry-After": str(retry_after)},
        )

    email_count = await repository.count_recent_signup_challenges_by_email(
        conn, normalized_email
    )
    if email_count >= cfg.SIGNUP_DAILY_EMAIL_CAP:
        return _daily_send_limit_response()

    return await _persist_and_send_signup_challenge(
        conn,
        email_service=email_service,
        cfg=cfg,
        request=request,
        email=normalized_email,
        display_name=latest["display_name"],
        password_hash=latest["password_hash"],
        client_ip=client_ip,
        conflict_response=generic_response,
        success_response=generic_response,
    )


@router.post(
    "/signup/verify",
    response_model=TokenResponse,
    summary="Verify Signup OTP",
)
async def signup_verify(
    payload: SignupVerifyRequest,
    request: Request,
    response: Response,
    conn: DbConnDep,
    cfg: SettingsDep,
    email_service: EmailServiceDep,
):
    """Verify a signup OTP code, provision the account, and issue a session."""
    normalized_email = payload.email.strip().lower()
    code = payload.code.strip()

    result = await repository.verify_and_consume_signup_challenge(
        conn,
        email=normalized_email,
        code=code,
        jwt_secret=cfg.JWT_SECRET,
    )
    result_status = result["status"]

    if result_status == "email_exists":
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": "An account with this email already exists. Please sign in instead.",
                "code": "EMAIL_ALREADY_EXISTS",
            },
        )
    if result_status == "max_attempts":
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={
                "detail": "Too many incorrect verification attempts. Please request a new code.",
                "code": "OTP_MAX_ATTEMPTS",
                "attempts_remaining": 0,
            },
        )
    if result_status == "expired":
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "detail": "This verification code has expired. Please request a new code.",
                "code": "OTP_EXPIRED",
            },
        )
    if result_status == "wrong_code":
        rem = int(result["attempts_remaining"])
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "detail": f"Incorrect verification code. {rem} {'attempt' if rem == 1 else 'attempts'} remaining.",
                "code": "OTP_INVALID",
                "attempts_remaining": rem,
            },
        )
    if result_status != "verified":
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "detail": "Invalid or expired verification code. Please request a new code.",
                "code": "OTP_INVALID",
            },
        )

    if result.get("outbox_id") is not None:
        await deliver_outbox_entry(conn, result["outbox_id"], email_service, cfg)
        await wake.publish_wake_signal(
            cfg.REDIS_URL,
            wake.WAKE_CHANNEL_OUTBOX,
            enabled=cfg.REDIS_ENABLED and cfg.REDIS_WAKE_ENABLED,
        )

    return await _issue_session_response(
        conn, result["user_record"], request, response, cfg
    )


@router.get("/oauth/{provider}/start", summary="Start OAuth Sign-In")
async def oauth_start(
    provider: str,
    conn: DbConnDep,
    cfg: SettingsDep,
    oauth_client: OAuthClientDep,
):
    """Initiate an OAuth 2.0 / OIDC authorization redirect flow."""
    validated = _validate_oauth_provider(provider)
    raw_state = generate_opaque_token(32)
    raw_binding = generate_opaque_token(32)
    code_verifier, code_challenge = generate_pkce_pair()
    nonce = generate_opaque_token(24) if validated == "google" else None

    try:
        auth_url = oauth_client.build_authorization_url(
            validated,
            state=raw_state,
            code_challenge=code_challenge,
            nonce=nonce,
            cfg=cfg,
        )
    except OAuthFlowError as exc:
        return _build_web_callback_redirect(
            cfg,
            error=exc.code,
            provider=validated,
            intent="authenticate",
        )

    expires_at = datetime.now(UTC) + timedelta(seconds=cfg.OAUTH_STATE_TTL_SECONDS)
    await repository.create_oauth_state(
        conn,
        state_hash=hash_opaque_token(raw_state),
        provider=validated,
        intent="authenticate",
        user_id=None,
        browser_binding_hash=hash_opaque_token(raw_binding),
        nonce=nonce,
        code_verifier=code_verifier,
        expires_at=expires_at,
    )

    redirect_resp = RedirectResponse(url=auth_url, status_code=status.HTTP_302_FOUND)
    _set_oauth_state_cookie(redirect_resp, raw_binding, cfg)
    return redirect_resp


@router.post(
    "/oauth/{provider}/link/start",
    response_model=OAuthLinkStartResponse,
    summary="Start Authenticated OAuth Account Link",
)
async def oauth_link_start(
    provider: str,
    response: Response,
    credentials: BearerDep,
    conn: DbConnDep,
    cfg: SettingsDep,
    oauth_client: OAuthClientDep,
):
    """Generate an OAuth authorization URL to link a provider to the current user."""
    current_user = await _require_authenticated_user(credentials, conn, cfg)
    validated = _validate_oauth_provider(provider)

    if await repository.user_has_oauth_provider(conn, current_user["user_id"], validated):
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": f"{validated.capitalize()} is already connected to your account.",
                "code": "PROVIDER_ALREADY_LINKED",
            },
        )

    raw_state = generate_opaque_token(32)
    raw_binding = generate_opaque_token(32)
    code_verifier, code_challenge = generate_pkce_pair()
    nonce = generate_opaque_token(24) if validated == "google" else None

    try:
        auth_url = oauth_client.build_authorization_url(
            validated,
            state=raw_state,
            code_challenge=code_challenge,
            nonce=nonce,
            cfg=cfg,
        )
    except OAuthFlowError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=exc.message,
        ) from exc

    expires_at = datetime.now(UTC) + timedelta(seconds=cfg.OAUTH_STATE_TTL_SECONDS)
    await repository.create_oauth_state(
        conn,
        state_hash=hash_opaque_token(raw_state),
        provider=validated,
        intent="link",
        user_id=current_user["user_id"],
        browser_binding_hash=hash_opaque_token(raw_binding),
        nonce=nonce,
        code_verifier=code_verifier,
        expires_at=expires_at,
    )

    _set_oauth_state_cookie(response, raw_binding, cfg)
    return OAuthLinkStartResponse(authorization_url=auth_url)


async def _handle_oauth_callback(
    *,
    provider: str,
    request: Request,
    conn: asyncpg.Connection,
    cfg: Settings,
    oauth_client: OAuthProviderClient,
    email_service: EmailService,
    cache: CacheService,
    code: str | None,
    state: str | None,
    error: str | None,
    expected_intent: str | None,
) -> RedirectResponse:
    validated = _validate_oauth_provider(provider)
    fallback_intent = expected_intent or "authenticate"

    if not state or not state.strip():
        return _build_web_callback_redirect(
            cfg,
            error="invalid_state",
            provider=validated,
            intent=fallback_intent,
            clear_state_cookie=True,
        )

    state_row = await repository.consume_oauth_state(
        conn,
        state_hash=hash_opaque_token(state.strip()),
        provider=validated,
    )
    if state_row is None or (
        expected_intent is not None and state_row["intent"] != expected_intent
    ):
        return _build_web_callback_redirect(
            cfg,
            error="invalid_state",
            provider=validated,
            intent=fallback_intent,
            clear_state_cookie=True,
        )

    intent = str(state_row["intent"])
    cookie_val = request.cookies.get(cfg.OAUTH_STATE_COOKIE_NAME)
    if not cookie_val or not hmac.compare_digest(
        hash_opaque_token(cookie_val),
        state_row["browser_binding_hash"],
    ):
        return _build_web_callback_redirect(
            cfg,
            error="invalid_state",
            provider=validated,
            intent=intent,
            clear_state_cookie=True,
        )

    if error or not code or not code.strip():
        return _build_web_callback_redirect(
            cfg,
            error="oauth_access_denied",
            provider=validated,
            intent=intent,
            clear_state_cookie=True,
        )

    try:
        identity = await oauth_client.exchange_code_for_identity(
            validated,
            code=code.strip(),
            code_verifier=state_row["code_verifier"],
            expected_nonce=state_row["nonce"],
            cfg=cfg,
        )
    except OAuthFlowError as exc:
        return _build_web_callback_redirect(
            cfg,
            error=exc.code,
            provider=validated,
            intent=intent,
            clear_state_cookie=True,
        )

    raw_exchange_code = generate_opaque_token(32)
    exchange_code_hash = hash_opaque_token(raw_exchange_code)
    exchange_expires_at = datetime.now(UTC) + timedelta(
        seconds=cfg.OAUTH_EXCHANGE_CODE_TTL_SECONDS
    )

    if intent == "link":
        if state_row["user_id"] is None:
            return _build_web_callback_redirect(
                cfg,
                error="invalid_state",
                provider=validated,
                intent="link",
                clear_state_cookie=True,
            )
        link_res = await repository.complete_oauth_link(
            conn,
            user_id=state_row["user_id"],
            provider=validated,
            provider_subject=identity.provider_subject,
            provider_email=identity.email,
            exchange_code_hash=exchange_code_hash,
            exchange_expires_at=exchange_expires_at,
        )
        if link_res["status"] != "ok":
            return _build_web_callback_redirect(
                cfg,
                error=link_res["error"],
                provider=validated,
                intent="link",
                clear_state_cookie=True,
            )
        await cache.invalidate_identities(state_row["user_id"])
        return _build_web_callback_redirect(
            cfg,
            code=raw_exchange_code,
            provider=validated,
            intent="link",
            clear_state_cookie=True,
        )

    auth_res = await repository.complete_oauth_authenticate(
        conn,
        provider=validated,
        provider_subject=identity.provider_subject,
        provider_email=identity.email,
        display_name=identity.display_name,
        exchange_code_hash=exchange_code_hash,
        exchange_expires_at=exchange_expires_at,
    )
    if auth_res["status"] != "ok":
        return _build_web_callback_redirect(
            cfg,
            error=auth_res["error"],
            provider=validated,
            intent="authenticate",
            clear_state_cookie=True,
        )

    if auth_res.get("outbox_id") is not None:
        await deliver_outbox_entry(conn, auth_res["outbox_id"], email_service, cfg)
        await wake.publish_wake_signal(
            cfg.REDIS_URL,
            wake.WAKE_CHANNEL_OUTBOX,
            enabled=cfg.REDIS_ENABLED and cfg.REDIS_WAKE_ENABLED,
        )

    return _build_web_callback_redirect(
        cfg,
        code=raw_exchange_code,
        provider=validated,
        intent="authenticate",
        clear_state_cookie=True,
    )


@router.get("/oauth/{provider}/callback", summary="Handle OAuth Callback")
async def oauth_callback(
    provider: str,
    request: Request,
    conn: DbConnDep,
    cfg: SettingsDep,
    oauth_client: OAuthClientDep,
    email_service: EmailServiceDep,
    cache: CacheDep,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
):
    """Handle OAuth/OIDC provider callback for sign-in or link flows."""
    return await _handle_oauth_callback(
        provider=provider,
        request=request,
        conn=conn,
        cfg=cfg,
        oauth_client=oauth_client,
        email_service=email_service,
        cache=cache,
        code=code,
        state=state,
        error=error,
        expected_intent=None,
    )


@router.get("/oauth/{provider}/link/callback", summary="Handle OAuth Link Callback")
async def oauth_link_callback(
    provider: str,
    request: Request,
    conn: DbConnDep,
    cfg: SettingsDep,
    oauth_client: OAuthClientDep,
    email_service: EmailServiceDep,
    cache: CacheDep,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
):
    """Handle OAuth/OIDC provider callback strictly for account link flows."""
    return await _handle_oauth_callback(
        provider=provider,
        request=request,
        conn=conn,
        cfg=cfg,
        oauth_client=oauth_client,
        email_service=email_service,
        cache=cache,
        code=code,
        state=state,
        error=error,
        expected_intent="link",
    )


@router.post(
    "/oauth/exchange",
    response_model=TokenResponse,
    summary="Exchange One-Time OAuth Code",
)
async def oauth_exchange(
    payload: OAuthExchangeRequest,
    request: Request,
    response: Response,
    conn: DbConnDep,
    cfg: SettingsDep,
):
    """Exchange a one-time callback code for an access JWT and refresh cookie."""
    exchange_row = await repository.consume_auth_exchange_code(
        conn, hash_opaque_token(payload.code.strip())
    )
    if exchange_row is None:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={
                "detail": "Invalid or expired authentication code.",
                "code": "INVALID_EXCHANGE_CODE",
            },
        )

    record = await repository.get_user_with_workspace_by_id(
        conn, exchange_row["user_id"]
    )
    if record is None or not record["is_active"]:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={
                "detail": "Account is unavailable.",
                "code": "INVALID_EXCHANGE_CODE",
            },
        )

    if existing_refresh := request.cookies.get(cfg.REFRESH_COOKIE_NAME):
        await repository.revoke_refresh_session_by_hash(
            conn, hash_refresh_token(existing_refresh)
        )

    return await _issue_session_response(conn, record, request, response, cfg)


@router.get(
    "/identities",
    response_model=IdentitiesResponse,
    summary="List Connected Identities",
)
async def get_identities(
    request: Request,
    credentials: BearerDep,
    conn: DbConnDep,
    cfg: SettingsDep,
    cache: CacheDep,
):
    """Return password status, enabled OAuth providers, and linked identities."""
    user_id, workspace_id = _decode_bearer_identity(credentials, cfg)
    cache_key = cache.identities_key(user_id)
    cached = await cache.get_json(cache_key)
    if isinstance(cached, dict):
        cached_payload = dict(cached)
        cached_payload["enabled_providers"] = [
            provider
            for provider, configured in (
                ("google", cfg.is_google_configured),
                ("github", cfg.is_github_configured),
            )
            if configured
        ]
        return build_cached_json_response(request, cached_payload)

    record = await repository.get_user_with_workspace_by_id(conn, user_id, workspace_id)
    if record is None or not record["is_active"]:
        raise _unauthorized_bearer_error()

    has_password, rows = await repository.get_user_identities_state(
        conn, record["user_id"]
    )
    ident_resp = _build_identities_response(record["email"], has_password, rows, cfg)
    payload = ident_resp.model_dump(mode="json")
    await cache.set_json(
        cache_key,
        payload,
        ttl_seconds=cfg.CACHE_IDENTITIES_TTL_SECONDS,
    )
    return build_cached_json_response(request, payload)


@router.delete(
    "/identities/{provider}",
    response_model=IdentitiesResponse,
    summary="Disconnect OAuth Identity",
)
async def delete_identity(
    provider: str,
    credentials: BearerDep,
    conn: DbConnDep,
    cfg: SettingsDep,
    cache: CacheDep,
):
    """Disconnect a linked OAuth provider if another sign-in method remains."""
    current_user = await _require_authenticated_user(credentials, conn, cfg)
    validated = _validate_oauth_provider(provider)

    res = await repository.unlink_oauth_identity(
        conn, user_id=current_user["user_id"], provider=validated
    )
    res_status = res["status"]

    if res_status == "user_inactive":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing authentication credentials.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if res_status == "not_found":
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={
                "detail": f"{validated.capitalize()} is not connected to your account.",
                "code": "IDENTITY_NOT_FOUND",
            },
        )
    if res_status == "last_method":
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "detail": "Cannot disconnect your last sign-in method. Connect another provider first.",
                "code": "LAST_SIGN_IN_METHOD",
            },
        )

    await cache.invalidate_identities(current_user["user_id"])
    return _build_identities_response(
        res["email"], res["has_password"], res["identities"], cfg
    )


@router.post("/login", response_model=TokenResponse, summary="Authenticate User")
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    conn: DbConnDep,
    cfg: SettingsDep,
):
    """Verify email/password credentials and issue an access JWT and refresh cookie."""
    normalized_email = payload.email.strip().lower()
    record = await repository.get_user_auth_by_email(conn, normalized_email)

    if record is None or not record["password_hash"]:
        verify_dummy_password(payload.password)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=_INVALID_CREDENTIALS_MSG,
        )

    now = datetime.now(UTC)
    locked_until = record["locked_until"]
    if locked_until is not None and locked_until > now:
        retry_after = max(1, math.ceil((locked_until - now).total_seconds()))
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={
                "detail": "Too many failed login attempts. Please try again later.",
                "retry_after": retry_after,
            },
            headers={"Retry-After": str(retry_after)},
        )

    password_valid = verify_password(payload.password, record["password_hash"])
    if not password_valid or not record["is_active"]:
        await repository.record_failed_login(
            conn,
            record["user_id"],
            cfg.LOGIN_MAX_ATTEMPTS,
            cfg.LOGIN_LOCKOUT_MINUTES,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=_INVALID_CREDENTIALS_MSG,
        )

    await repository.reset_failed_login(conn, record["user_id"])
    return await _issue_session_response(conn, record, request, response, cfg)


@router.post("/refresh", response_model=TokenResponse, summary="Rotate Refresh Token")
async def refresh_session(
    request: Request,
    response: Response,
    conn: DbConnDep,
    cfg: SettingsDep,
):
    """Rotate a valid HttpOnly refresh cookie and issue a fresh access JWT."""
    raw_token = request.cookies.get(cfg.REFRESH_COOKIE_NAME)
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token missing.",
        )

    token_hash = hash_refresh_token(raw_token)
    session = await repository.get_refresh_session_by_hash(conn, token_hash)
    if session is None:
        return _unauthorized_with_cleared_cookie("Invalid refresh token.", cfg)

    if session["revoked_at"] is not None:
        await repository.revoke_refresh_family(conn, session["family_id"])
        return _unauthorized_with_cleared_cookie(
            "Refresh token reuse detected. Session revoked.", cfg
        )

    now = datetime.now(UTC)
    if session["expires_at"] <= now or not session["is_active"]:
        await repository.revoke_refresh_session_by_id(conn, session["session_id"])
        return _unauthorized_with_cleared_cookie(
            "Refresh token expired or inactive.", cfg
        )

    new_raw_refresh = generate_refresh_token()
    new_token_hash = hash_refresh_token(new_raw_refresh)
    new_session_id = uuid.uuid4()
    new_expires_at = now + timedelta(days=cfg.REFRESH_TOKEN_TTL_DAYS)

    rotated = await repository.rotate_refresh_session(
        conn,
        old_session_id=session["session_id"],
        new_session_id=new_session_id,
        user_id=session["user_id"],
        family_id=session["family_id"],
        new_token_hash=new_token_hash,
        expires_at=new_expires_at,
        user_agent=_extract_user_agent(request),
        ip_address=_extract_client_ip(request),
    )
    if not rotated:
        return _unauthorized_with_cleared_cookie(
            "Refresh token reuse detected. Session revoked.", cfg
        )

    user, workspace = _build_user_and_workspace(session)
    access_token, expires_in = create_access_token(
        user_id=user.id,
        email=user.email,
        org_id=workspace.org_id if workspace else None,
        workspace_id=workspace.id if workspace else None,
        role=workspace.role if workspace else None,
        settings=cfg,
    )

    _set_refresh_cookie(response, new_raw_refresh, cfg)
    return TokenResponse(
        access_token=access_token,
        token_type="bearer",
        expires_in=expires_in,
        user=user,
        workspace=workspace,
    )


@router.post("/logout", response_model=LogoutResponse, summary="Revoke Refresh Session")
async def logout(
    request: Request,
    response: Response,
    conn: DbConnDep,
    cfg: SettingsDep,
    cache: CacheDep,
):
    """Revoke the current refresh session if present and clear the refresh cookie."""
    user_id_to_invalidate: uuid.UUID | None = None
    auth_header = request.headers.get("authorization")
    if auth_header and auth_header.lower().startswith("bearer "):
        bearer_token = auth_header[7:].strip()
        if bearer_token:
            try:
                claims = decode_access_token(bearer_token, cfg)
                user_id_to_invalidate = uuid.UUID(str(claims["sub"]))
            except (jwt.PyJWTError, ValueError, KeyError):
                user_id_to_invalidate = None

    raw_token = request.cookies.get(cfg.REFRESH_COOKIE_NAME)
    if raw_token:
        token_hash = hash_refresh_token(raw_token)
        if user_id_to_invalidate is None:
            session_row = await repository.get_refresh_session_by_hash(conn, token_hash)
            if session_row is not None:
                user_id_to_invalidate = session_row["user_id"]
        await repository.revoke_refresh_session_by_hash(conn, token_hash)

    if user_id_to_invalidate is not None:
        await cache.invalidate_auth_context(user_id_to_invalidate)
        await cache.invalidate_me(user_id_to_invalidate)

    _clear_refresh_cookie(response, cfg)
    return LogoutResponse(status="logged_out")


@router.get("/me", response_model=MeResponse, summary="Get Current User")
async def me(
    credentials: BearerDep,
    conn: DbConnDep,
    cfg: SettingsDep,
    cache: CacheDep,
):
    """Validate the Bearer access token and return the active user and workspace."""
    user_id, workspace_id = _decode_bearer_identity(credentials, cfg)
    cache_key = cache.me_key(user_id, workspace_id)
    cached = await cache.get_json(cache_key)
    if cached is not None:
        try:
            return MeResponse.model_validate(cached)
        except ValueError:
            pass

    record = await repository.get_user_with_workspace_by_id(conn, user_id, workspace_id)
    if record is None or not record["is_active"]:
        raise _unauthorized_bearer_error()

    user, workspace = _build_user_and_workspace(record)
    me_resp = MeResponse(user=user, workspace=workspace)
    await cache.set_json(
        cache_key,
        me_resp.model_dump(mode="json"),
        ttl_seconds=cfg.CACHE_AUTH_CONTEXT_TTL_SECONDS,
    )
    return me_resp


@router.patch(
    "/preferences",
    response_model=MeResponse,
    summary="Update User Preferences",
)
async def update_preferences(
    payload: UpdatePreferencesRequest,
    credentials: BearerDep,
    conn: DbConnDep,
    cfg: SettingsDep,
    cache: CacheDep,
):
    """Update authenticated user's display name, data-sharing opt-in, and privacy acknowledgement."""
    record = await _require_authenticated_user(credentials, conn, cfg)

    cleaned_display_name: str | None = None
    if payload.display_name is not None:
        cleaned_display_name = payload.display_name.strip()
        if not cleaned_display_name:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Display name must not be blank.",
            )

    pref_kwargs: dict[str, Any] = {
        "user_id": record["user_id"],
        "display_name": cleaned_display_name,
        "share_testing_data": payload.share_testing_data,
        "acknowledge_privacy_notice": payload.acknowledge_privacy_notice,
    }
    if payload.preferred_model_profile is not None:
        pref_kwargs["preferred_model_profile"] = payload.preferred_model_profile
    if payload.preferred_effort_everyday is not None:
        pref_kwargs["preferred_effort_everyday"] = payload.preferred_effort_everyday
    if payload.preferred_effort_reasoning is not None:
        pref_kwargs["preferred_effort_reasoning"] = payload.preferred_effort_reasoning

    await repository.update_user_preferences(conn, **pref_kwargs)
    await cache.invalidate_auth_context(record["user_id"])
    await cache.invalidate_me(record["user_id"])

    updated = await repository.get_user_with_workspace_by_id(
        conn, record["user_id"], record["workspace_id"]
    )
    if updated is None or not updated["is_active"]:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing authentication credentials.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user, workspace = _build_user_and_workspace(updated)
    return MeResponse(user=user, workspace=workspace)
