"""Shared authentication, workspace isolation, and feature-gate dependencies."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Annotated, Any

import asyncpg
import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import Settings, get_settings
from app.db import get_conn
from app.security import decode_access_token

_bearer_scheme = HTTPBearer(auto_error=False)


class ApiError(Exception):
    """Structured API error rendered as flat JSON `{code, detail, ...}`."""

    def __init__(
        self,
        status_code: int,
        code: str,
        detail: str,
        extra: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail
        self.extra = extra or {}
        self.headers = headers or {}


@dataclass(slots=True, frozen=True)
class AuthContext:
    """Verified user and tenant workspace context resolved from JWT + PostgreSQL."""

    user_id: uuid.UUID
    email: str
    display_name: str
    workspace_id: uuid.UUID
    org_id: uuid.UUID | None
    workspace_name: str
    role: str

    def has_role(self, *allowed_roles: str) -> bool:
        """Case-insensitive role membership check."""
        normalized = self.role.strip().lower()
        return normalized in {r.strip().lower() for r in allowed_roles}


def _unauthorized_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing authentication credentials.",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_auth_context(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
    conn: Annotated[asyncpg.Connection, Depends(get_conn)],
    cfg: Annotated[Settings, Depends(get_settings)],
) -> AuthContext:
    """Authenticate Bearer JWT and enforce PostgreSQL workspace_members isolation.

    Never trusts client-supplied `user_id` or `X-Org-Id`. Honors optional
    `X-Workspace-Id` strictly after verifying membership in `workspace_members`.
    """
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not credentials.credentials
    ):
        raise _unauthorized_error()

    try:
        claims = decode_access_token(credentials.credentials, cfg)
        user_id = uuid.UUID(str(claims["sub"]))
        raw_token_ws = claims.get("workspace_id")
        token_workspace_id = uuid.UUID(str(raw_token_ws)) if raw_token_ws else None
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise _unauthorized_error() from exc

    user_row = await conn.fetchrow(
        """
        SELECT id, email, display_name, is_active
        FROM users
        WHERE id = $1
        LIMIT 1;
        """,
        user_id,
    )
    if user_row is None or not user_row["is_active"]:
        raise _unauthorized_error()

    requested_ws_header = request.headers.get("x-workspace-id")
    if requested_ws_header is not None and requested_ws_header.strip():
        try:
            requested_ws_id = uuid.UUID(requested_ws_header.strip())
        except ValueError as exc:
            raise ApiError(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="INVALID_WORKSPACE_ID",
                detail="Invalid X-Workspace-Id header.",
            ) from exc

        member_row = await conn.fetchrow(
            """
            SELECT w.id AS workspace_id, w.org_id, w.name AS workspace_name, wm.role
            FROM workspace_members wm
            JOIN workspaces w ON w.id = wm.workspace_id
            WHERE wm.user_id = $1 AND wm.workspace_id = $2
            LIMIT 1;
            """,
            user_id,
            requested_ws_id,
        )
        if member_row is None:
            raise ApiError(
                status_code=status.HTTP_403_FORBIDDEN,
                code="WORKSPACE_ACCESS_DENIED",
                detail="You are not a member of the requested workspace.",
            )
    else:
        member_row = await conn.fetchrow(
            """
            SELECT w.id AS workspace_id, w.org_id, w.name AS workspace_name, wm.role
            FROM workspace_members wm
            JOIN workspaces w ON w.id = wm.workspace_id
            WHERE wm.user_id = $1
            ORDER BY
                (wm.workspace_id = $2::uuid) DESC NULLS LAST,
                wm.created_at ASC
            LIMIT 1;
            """,
            user_id,
            token_workspace_id,
        )
        if member_row is None:
            raise ApiError(
                status_code=status.HTTP_403_FORBIDDEN,
                code="WORKSPACE_MEMBERSHIP_REQUIRED",
                detail="No active workspace membership found for this account.",
            )

    normalized_role = str(member_row["role"] or "member").strip().lower()
    return AuthContext(
        user_id=user_row["id"],
        email=str(user_row["email"]),
        display_name=str(user_row["display_name"]),
        workspace_id=member_row["workspace_id"],
        org_id=member_row["org_id"],
        workspace_name=str(member_row["workspace_name"]),
        role=normalized_role,
    )


async def require_knowledge_auth(
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    cfg: Annotated[Settings, Depends(get_settings)],
) -> AuthContext:
    """Enforce KNOWLEDGE_RAG_ENABLED and KNOWLEDGE_RAG_ALLOWED_EMAILS per user."""
    if not cfg.is_knowledge_enabled_for_email(auth.email):
        raise ApiError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="KNOWLEDGE_FEATURE_DISABLED",
            detail="Knowledge ingestion and RAG recall are currently disabled for this account.",
        )
    return auth


AuthContextDep = Annotated[AuthContext, Depends(get_auth_context)]
KnowledgeAuthDep = Annotated[AuthContext, Depends(require_knowledge_auth)]
