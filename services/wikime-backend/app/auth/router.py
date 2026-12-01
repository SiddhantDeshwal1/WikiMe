import math
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import asyncpg
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth import repository
from app.auth.schemas import (
    LoginRequest,
    LogoutResponse,
    MeResponse,
    TokenResponse,
    UserSummary,
    WorkspaceSummary,
)
from app.config import Settings, get_settings
from app.db import get_conn
from app.security import (
    create_access_token,
    decode_access_token,
    generate_refresh_token,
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


def _build_user_and_workspace(
    row: Mapping[str, Any],
) -> tuple[UserSummary, WorkspaceSummary | None]:
    user = UserSummary(
        id=row["user_id"],
        email=row["email"],
        display_name=row["display_name"],
        is_active=row["is_active"],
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

    raw_refresh = generate_refresh_token()
    token_hash = hash_refresh_token(raw_refresh)
    session_id = uuid.uuid4()
    family_id = uuid.uuid4()
    expires_at = now + timedelta(days=cfg.REFRESH_TOKEN_TTL_DAYS)

    await repository.create_refresh_session(
        conn,
        session_id=session_id,
        user_id=record["user_id"],
        family_id=family_id,
        token_hash=token_hash,
        expires_at=expires_at,
        user_agent=_extract_user_agent(request),
        ip_address=_extract_client_ip(request),
    )

    user, workspace = _build_user_and_workspace(record)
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
):
    """Revoke the current refresh session if present and clear the refresh cookie."""
    raw_token = request.cookies.get(cfg.REFRESH_COOKIE_NAME)
    if raw_token:
        token_hash = hash_refresh_token(raw_token)
        await repository.revoke_refresh_session_by_hash(conn, token_hash)

    _clear_refresh_cookie(response, cfg)
    return LogoutResponse(status="logged_out")


@router.get("/me", response_model=MeResponse, summary="Get Current User")
async def me(
    credentials: BearerDep,
    conn: DbConnDep,
    cfg: SettingsDep,
):
    """Validate the Bearer access token and return the active user and workspace."""
    auth_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing authentication credentials.",
        headers={"WWW-Authenticate": "Bearer"},
    )

    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not credentials.credentials
    ):
        raise auth_error

    try:
        claims = decode_access_token(credentials.credentials, cfg)
        user_id = uuid.UUID(str(claims["sub"]))
        raw_workspace_id = claims.get("workspace_id")
        workspace_id = uuid.UUID(str(raw_workspace_id)) if raw_workspace_id else None
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise auth_error from exc

    record = await repository.get_user_with_workspace_by_id(conn, user_id, workspace_id)
    if record is None or not record["is_active"]:
        raise auth_error

    user, workspace = _build_user_and_workspace(record)
    return MeResponse(user=user, workspace=workspace)
