from datetime import datetime
from uuid import UUID

import asyncpg


async def get_user_auth_by_email(
    conn: asyncpg.Connection,
    email: str,
) -> asyncpg.Record | None:
    """Fetch a user, their credentials, and primary workspace membership by email."""
    return await conn.fetchrow(
        """
        SELECT
            u.id AS user_id,
            u.email,
            u.display_name,
            u.is_active,
            uc.password_hash,
            uc.failed_attempts,
            uc.locked_until,
            w.id AS workspace_id,
            w.org_id AS org_id,
            w.name AS workspace_name,
            wm.role AS workspace_role
        FROM users u
        LEFT JOIN user_credentials uc ON uc.user_id = u.id
        LEFT JOIN LATERAL (
            SELECT wm_inner.workspace_id, wm_inner.role, wm_inner.created_at
            FROM workspace_members wm_inner
            WHERE wm_inner.user_id = u.id
            ORDER BY wm_inner.created_at ASC
            LIMIT 1
        ) wm ON TRUE
        LEFT JOIN workspaces w ON w.id = wm.workspace_id
        WHERE LOWER(u.email) = LOWER($1)
        LIMIT 1
        """,
        email,
    )


async def get_user_with_workspace_by_id(
    conn: asyncpg.Connection,
    user_id: UUID,
    preferred_workspace_id: UUID | None = None,
) -> asyncpg.Record | None:
    """Fetch an active user and their workspace membership by user ID."""
    return await conn.fetchrow(
        """
        SELECT
            u.id AS user_id,
            u.email,
            u.display_name,
            u.is_active,
            w.id AS workspace_id,
            w.org_id AS org_id,
            w.name AS workspace_name,
            wm.role AS workspace_role
        FROM users u
        LEFT JOIN LATERAL (
            SELECT wm_inner.workspace_id, wm_inner.role, wm_inner.created_at
            FROM workspace_members wm_inner
            WHERE wm_inner.user_id = u.id
            ORDER BY
                (wm_inner.workspace_id = $2::uuid) DESC NULLS LAST,
                wm_inner.created_at ASC
            LIMIT 1
        ) wm ON TRUE
        LEFT JOIN workspaces w ON w.id = wm.workspace_id
        WHERE u.id = $1
        LIMIT 1
        """,
        user_id,
        preferred_workspace_id,
    )


async def record_failed_login(
    conn: asyncpg.Connection,
    user_id: UUID,
    max_attempts: int,
    lockout_minutes: int,
) -> asyncpg.Record | None:
    """Atomically increment failed attempts and set locked_until at threshold."""
    return await conn.fetchrow(
        """
        UPDATE user_credentials
        SET
            failed_attempts = CASE
                WHEN locked_until IS NOT NULL AND locked_until <= NOW() THEN 1
                ELSE COALESCE(failed_attempts, 0) + 1
            END,
            locked_until = CASE
                WHEN (
                    CASE
                        WHEN locked_until IS NOT NULL AND locked_until <= NOW() THEN 1
                        ELSE COALESCE(failed_attempts, 0) + 1
                    END
                ) >= $2 THEN NOW() + ($3 * INTERVAL '1 minute')
                ELSE NULL
            END
        WHERE user_id = $1
        RETURNING failed_attempts, locked_until
        """,
        user_id,
        max_attempts,
        lockout_minutes,
    )


async def reset_failed_login(conn: asyncpg.Connection, user_id: UUID) -> None:
    """Clear failed login counters and lockout timestamp after valid login."""
    await conn.execute(
        """
        UPDATE user_credentials
        SET failed_attempts = 0, locked_until = NULL
        WHERE user_id = $1 AND (failed_attempts <> 0 OR locked_until IS NOT NULL)
        """,
        user_id,
    )


async def create_refresh_session(
    conn: asyncpg.Connection,
    *,
    session_id: UUID,
    user_id: UUID,
    family_id: UUID,
    token_hash: str,
    expires_at: datetime,
    user_agent: str | None,
    ip_address: str | None,
) -> None:
    """Persist a new hashed refresh session."""
    await conn.execute(
        """
        INSERT INTO refresh_sessions (
            id, user_id, family_id, token_hash, expires_at, user_agent, ip_address
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        """,
        session_id,
        user_id,
        family_id,
        token_hash,
        expires_at,
        user_agent,
        ip_address,
    )


async def get_refresh_session_by_hash(
    conn: asyncpg.Connection,
    token_hash: str,
) -> asyncpg.Record | None:
    """Look up a refresh session by token hash with user and primary workspace."""
    return await conn.fetchrow(
        """
        SELECT
            rs.id AS session_id,
            rs.user_id,
            rs.family_id,
            rs.token_hash,
            rs.expires_at,
            rs.revoked_at,
            rs.replaced_by_id,
            u.email,
            u.display_name,
            u.is_active,
            w.id AS workspace_id,
            w.org_id AS org_id,
            w.name AS workspace_name,
            wm.role AS workspace_role
        FROM refresh_sessions rs
        JOIN users u ON u.id = rs.user_id
        LEFT JOIN LATERAL (
            SELECT wm_inner.workspace_id, wm_inner.role, wm_inner.created_at
            FROM workspace_members wm_inner
            WHERE wm_inner.user_id = u.id
            ORDER BY wm_inner.created_at ASC
            LIMIT 1
        ) wm ON TRUE
        LEFT JOIN workspaces w ON w.id = wm.workspace_id
        WHERE rs.token_hash = $1
        LIMIT 1
        """,
        token_hash,
    )


async def revoke_refresh_family(conn: asyncpg.Connection, family_id: UUID) -> None:
    """Revoke all active refresh sessions belonging to a token family."""
    await conn.execute(
        """
        UPDATE refresh_sessions
        SET revoked_at = NOW()
        WHERE family_id = $1 AND revoked_at IS NULL
        """,
        family_id,
    )


async def revoke_refresh_session_by_id(
    conn: asyncpg.Connection,
    session_id: UUID,
) -> None:
    """Revoke a single refresh session by ID."""
    await conn.execute(
        """
        UPDATE refresh_sessions
        SET revoked_at = NOW()
        WHERE id = $1 AND revoked_at IS NULL
        """,
        session_id,
    )


async def revoke_refresh_session_by_hash(
    conn: asyncpg.Connection,
    token_hash: str,
) -> None:
    """Revoke a single refresh session by hashed token value."""
    await conn.execute(
        """
        UPDATE refresh_sessions
        SET revoked_at = NOW()
        WHERE token_hash = $1 AND revoked_at IS NULL
        """,
        token_hash,
    )


async def rotate_refresh_session(
    conn: asyncpg.Connection,
    *,
    old_session_id: UUID,
    new_session_id: UUID,
    user_id: UUID,
    family_id: UUID,
    new_token_hash: str,
    expires_at: datetime,
    user_agent: str | None,
    ip_address: str | None,
) -> bool:
    """Atomically revoke the old refresh token and insert its replacement."""
    async with conn.transaction():
        revoked_id = await conn.fetchval(
            """
            UPDATE refresh_sessions
            SET revoked_at = NOW()
            WHERE id = $1 AND revoked_at IS NULL
            RETURNING id
            """,
            old_session_id,
        )
        if revoked_id is None:
            # Concurrent rotation or reuse race detected: invalidate token family.
            await revoke_refresh_family(conn, family_id)
            return False

        await conn.execute(
            """
            INSERT INTO refresh_sessions (
                id, user_id, family_id, token_hash, expires_at, user_agent, ip_address
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            """,
            new_session_id,
            user_id,
            family_id,
            new_token_hash,
            expires_at,
            user_agent,
            ip_address,
        )
        await conn.execute(
            """
            UPDATE refresh_sessions
            SET replaced_by_id = $2
            WHERE id = $1
            """,
            old_session_id,
            new_session_id,
        )
        return True
