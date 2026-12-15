from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import asyncpg

from app.security import verify_otp_code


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
            u.share_testing_data,
            u.privacy_notice_acknowledged_at,
            u.preferred_model_profile,
            u.preferred_effort_everyday,
            u.preferred_effort_reasoning,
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
            u.share_testing_data,
            u.privacy_notice_acknowledged_at,
            u.preferred_model_profile,
            u.preferred_effort_everyday,
            u.preferred_effort_reasoning,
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
            u.share_testing_data,
            u.privacy_notice_acknowledged_at,
            u.preferred_model_profile,
            u.preferred_effort_everyday,
            u.preferred_effort_reasoning,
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


async def user_exists_by_email(conn: asyncpg.Connection, email: str) -> bool:
    """Return True if an account already exists with the normalized email."""
    return bool(
        await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM users WHERE LOWER(email) = LOWER($1))",
            email,
        )
    )


async def count_recent_signup_challenges_by_email(
    conn: asyncpg.Connection,
    email: str,
) -> int:
    """Count signup OTP challenges created for an email in the past 24 hours."""
    count = await conn.fetchval(
        """
        SELECT COUNT(*)
        FROM signup_challenges
        WHERE email = $1 AND created_at > NOW() - INTERVAL '24 hours'
        """,
        email,
    )
    return int(count or 0)


async def count_recent_signup_challenges_by_ip(
    conn: asyncpg.Connection,
    ip_address: str,
) -> int:
    """Count signup OTP challenges created from an IP address in the past 24 hours."""
    count = await conn.fetchval(
        """
        SELECT COUNT(*)
        FROM signup_challenges
        WHERE ip_address = $1 AND created_at > NOW() - INTERVAL '24 hours'
        """,
        ip_address,
    )
    return int(count or 0)


async def get_latest_unconsumed_signup_challenge(
    conn: asyncpg.Connection,
    email: str,
) -> asyncpg.Record | None:
    """Fetch the most recent unconsumed signup challenge for an email within 24h."""
    return await conn.fetchrow(
        """
        SELECT *
        FROM signup_challenges
        WHERE email = $1
          AND consumed_at IS NULL
          AND created_at > NOW() - INTERVAL '24 hours'
        ORDER BY created_at DESC
        LIMIT 1
        """,
        email,
    )


async def invalidate_active_signup_challenges(
    conn: asyncpg.Connection,
    email: str,
) -> None:
    """Invalidate all unconsumed active signup challenges for an email."""
    await conn.execute(
        """
        UPDATE signup_challenges
        SET invalidated_at = NOW(), updated_at = NOW()
        WHERE email = $1 AND consumed_at IS NULL AND invalidated_at IS NULL
        """,
        email,
    )


async def create_signup_challenge(
    conn: asyncpg.Connection,
    *,
    challenge_id: UUID,
    email: str,
    display_name: str,
    password_hash: str,
    otp_hash: str,
    expires_at: datetime,
    resend_available_at: datetime,
    max_attempts: int,
    ip_address: str | None,
    user_agent: str | None,
) -> bool:
    """Atomically invalidate prior active challenges and insert a new OTP challenge.

    Returns False if a user account with the email was concurrently created.
    """
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", email)
        if await user_exists_by_email(conn, email):
            return False

        await invalidate_active_signup_challenges(conn, email)
        await conn.execute(
            """
            INSERT INTO signup_challenges (
                id,
                email,
                display_name,
                password_hash,
                otp_hash,
                expires_at,
                resend_available_at,
                attempt_count,
                max_attempts,
                ip_address,
                user_agent
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, 0, $8, $9, $10)
            """,
            challenge_id,
            email,
            display_name,
            password_hash,
            otp_hash,
            expires_at,
            resend_available_at,
            max_attempts,
            ip_address,
            user_agent,
        )
        return True


async def verify_and_consume_signup_challenge(
    conn: asyncpg.Connection,
    *,
    email: str,
    code: str,
    jwt_secret: str,
) -> dict[str, Any]:
    """Atomically validate a signup OTP, increment attempts, or provision the account."""
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", email)
        now = datetime.now(UTC)

        challenge = await conn.fetchrow(
            """
            SELECT *
            FROM signup_challenges
            WHERE email = $1 AND consumed_at IS NULL AND invalidated_at IS NULL
            FOR UPDATE
            """,
            email,
        )

        if challenge is None:
            if await user_exists_by_email(conn, email):
                return {"status": "email_exists"}

            latest = await conn.fetchrow(
                """
                SELECT attempt_count, max_attempts
                FROM signup_challenges
                WHERE email = $1 AND consumed_at IS NULL
                ORDER BY created_at DESC
                LIMIT 1
                """,
                email,
            )
            if latest is not None and int(latest["attempt_count"]) >= int(
                latest["max_attempts"]
            ):
                return {"status": "max_attempts", "attempts_remaining": 0}

            return {"status": "no_active_challenge"}

        if await user_exists_by_email(conn, email):
            await conn.execute(
                """
                UPDATE signup_challenges
                SET invalidated_at = NOW(), updated_at = NOW()
                WHERE id = $1
                """,
                challenge["id"],
            )
            return {"status": "email_exists"}

        attempt_count = int(challenge["attempt_count"])
        max_attempts = int(challenge["max_attempts"])

        if attempt_count >= max_attempts:
            await conn.execute(
                """
                UPDATE signup_challenges
                SET invalidated_at = NOW(), updated_at = NOW()
                WHERE id = $1
                """,
                challenge["id"],
            )
            return {"status": "max_attempts", "attempts_remaining": 0}

        if challenge["expires_at"] <= now:
            return {"status": "expired"}

        otp_valid = verify_otp_code(email, code, challenge["otp_hash"], jwt_secret)
        if not otp_valid:
            new_attempts = attempt_count + 1
            reached_max = new_attempts >= max_attempts
            await conn.execute(
                """
                UPDATE signup_challenges
                SET
                    attempt_count = $2,
                    invalidated_at = CASE WHEN $3 THEN NOW() ELSE invalidated_at END,
                    updated_at = NOW()
                WHERE id = $1
                """,
                challenge["id"],
                new_attempts,
                reached_max,
            )
            if reached_max:
                return {"status": "max_attempts", "attempts_remaining": 0}
            return {
                "status": "wrong_code",
                "attempts_remaining": max_attempts - new_attempts,
            }

        try:
            async with conn.transaction():
                await conn.execute(
                    """
                    UPDATE signup_challenges
                    SET consumed_at = NOW(), updated_at = NOW()
                    WHERE id = $1
                    """,
                    challenge["id"],
                )
                user_row = await conn.fetchrow(
                    """
                    INSERT INTO users (email, display_name, is_active, email_verified_at)
                    VALUES ($1, $2, TRUE, NOW())
                    RETURNING id, email, display_name, is_active,
                              share_testing_data, privacy_notice_acknowledged_at,
                              preferred_model_profile, preferred_effort_everyday,
                              preferred_effort_reasoning
                    """,
                    email,
                    challenge["display_name"],
                )
                assert user_row is not None
                user_id: UUID = user_row["id"]

                await conn.execute(
                    """
                    INSERT INTO user_credentials (user_id, password_hash)
                    VALUES ($1, $2)
                    """,
                    user_id,
                    challenge["password_hash"],
                )
                org_id: UUID = await conn.fetchval(
                    """
                    INSERT INTO organizations (name)
                    VALUES ($1)
                    RETURNING id
                    """,
                    f"{challenge['display_name']}'s Organization",
                )
                workspace_id: UUID = await conn.fetchval(
                    """
                    INSERT INTO workspaces (org_id, name)
                    VALUES ($1, 'Personal')
                    RETURNING id
                    """,
                    org_id,
                )
                await conn.execute(
                    """
                    INSERT INTO workspace_members (workspace_id, user_id, role)
                    VALUES ($1, $2, 'owner')
                    """,
                    workspace_id,
                    user_id,
                )
                outbox_id: UUID | None = await conn.fetchval(
                    """
                    INSERT INTO email_outbox (
                        user_id, event_key, template_type, recipient_email, recipient_name
                    )
                    VALUES ($1, $2, 'welcome', $3, $4)
                    ON CONFLICT (event_key) DO NOTHING
                    RETURNING id
                    """,
                    user_id,
                    f"welcome:{user_id}",
                    email,
                    challenge["display_name"],
                )
        except asyncpg.UniqueViolationError:
            await conn.execute(
                """
                UPDATE signup_challenges
                SET invalidated_at = NOW(), updated_at = NOW()
                WHERE id = $1
                """,
                challenge["id"],
            )
            return {"status": "email_exists"}

        return {
            "status": "verified",
            "outbox_id": outbox_id,
            "user_record": {
                "user_id": user_id,
                "email": user_row["email"],
                "display_name": user_row["display_name"],
                "is_active": user_row["is_active"],
                "share_testing_data": bool(user_row["share_testing_data"]),
                "privacy_notice_acknowledged_at": user_row["privacy_notice_acknowledged_at"],
                "preferred_model_profile": user_row["preferred_model_profile"],
                "preferred_effort_everyday": user_row["preferred_effort_everyday"],
                "preferred_effort_reasoning": user_row["preferred_effort_reasoning"],
                "workspace_id": workspace_id,
                "org_id": org_id,
                "workspace_name": "Personal",
                "workspace_role": "owner",
            },
        }


async def create_oauth_state(
    conn: asyncpg.Connection,
    *,
    state_hash: str,
    provider: str,
    intent: str,
    user_id: UUID | None,
    browser_binding_hash: str,
    nonce: str | None,
    code_verifier: str,
    expires_at: datetime,
) -> None:
    """Persist an OAuth CSRF/PKCE state record."""
    await conn.execute(
        """
        INSERT INTO oauth_states (
            state_hash,
            provider,
            intent,
            user_id,
            browser_binding_hash,
            nonce,
            code_verifier,
            expires_at
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        """,
        state_hash,
        provider,
        intent,
        user_id,
        browser_binding_hash,
        nonce,
        code_verifier,
        expires_at,
    )


async def consume_oauth_state(
    conn: asyncpg.Connection,
    *,
    state_hash: str,
    provider: str,
) -> asyncpg.Record | None:
    """Atomically mark an unconsumed, non-expired OAuth state as consumed."""
    return await conn.fetchrow(
        """
        UPDATE oauth_states
        SET consumed_at = NOW()
        WHERE state_hash = $1
          AND provider = $2
          AND consumed_at IS NULL
          AND expires_at > NOW()
        RETURNING *
        """,
        state_hash,
        provider,
    )


async def user_has_oauth_provider(
    conn: asyncpg.Connection,
    user_id: UUID,
    provider: str,
) -> bool:
    """Return True if the user already has a linked identity for the provider."""
    return bool(
        await conn.fetchval(
            """
            SELECT EXISTS (
                SELECT 1
                FROM oauth_identities
                WHERE user_id = $1 AND provider = $2
            )
            """,
            user_id,
            provider,
        )
    )


async def complete_oauth_link(
    conn: asyncpg.Connection,
    *,
    user_id: UUID,
    provider: str,
    provider_subject: str,
    provider_email: str,
    exchange_code_hash: str,
    exchange_expires_at: datetime,
) -> dict[str, Any]:
    """Atomically link a verified OAuth identity to user_id and issue an exchange code."""
    async with conn.transaction():
        user_row = await conn.fetchrow(
            "SELECT id, is_active FROM users WHERE id = $1 FOR UPDATE",
            user_id,
        )
        if user_row is None or not user_row["is_active"]:
            return {"status": "error", "error": "account_inactive"}

        existing_identity = await conn.fetchrow(
            """
            SELECT id, user_id
            FROM oauth_identities
            WHERE provider = $1 AND provider_subject = $2
            FOR UPDATE
            """,
            provider,
            provider_subject,
        )
        if existing_identity is not None and existing_identity["user_id"] != user_id:
            return {"status": "error", "error": "identity_already_linked"}

        if existing_identity is not None and existing_identity["user_id"] == user_id:
            await conn.execute(
                """
                UPDATE oauth_identities
                SET provider_email = $2, updated_at = NOW()
                WHERE id = $1
                """,
                existing_identity["id"],
                provider_email,
            )
        else:
            same_provider_id = await conn.fetchval(
                """
                SELECT id
                FROM oauth_identities
                WHERE user_id = $1 AND provider = $2
                """,
                user_id,
                provider,
            )
            if same_provider_id is not None:
                return {"status": "error", "error": "provider_already_linked"}

            try:
                async with conn.transaction():
                    await conn.execute(
                        """
                        INSERT INTO oauth_identities (
                            user_id, provider, provider_subject, provider_email
                        )
                        VALUES ($1, $2, $3, $4)
                        """,
                        user_id,
                        provider,
                        provider_subject,
                        provider_email,
                    )
            except asyncpg.UniqueViolationError:
                return {"status": "error", "error": "identity_already_linked"}

        await conn.execute(
            """
            INSERT INTO auth_exchange_codes (
                code_hash, user_id, provider, intent, expires_at
            )
            VALUES ($1, $2, $3, 'link', $4)
            """,
            exchange_code_hash,
            user_id,
            provider,
            exchange_expires_at,
        )
        return {"status": "ok"}


async def complete_oauth_authenticate(
    conn: asyncpg.Connection,
    *,
    provider: str,
    provider_subject: str,
    provider_email: str,
    display_name: str,
    exchange_code_hash: str,
    exchange_expires_at: datetime,
) -> dict[str, Any]:
    """Atomically sign in an existing OAuth identity, reject email collisions, or create an account."""
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", provider_email)

        known = await conn.fetchrow(
            """
            SELECT oi.id AS identity_id, u.id AS user_id, u.is_active
            FROM oauth_identities oi
            JOIN users u ON u.id = oi.user_id
            WHERE oi.provider = $1 AND oi.provider_subject = $2
            FOR UPDATE OF oi
            """,
            provider,
            provider_subject,
        )
        if known is not None:
            if not known["is_active"]:
                return {"status": "error", "error": "account_inactive"}

            await conn.execute(
                """
                UPDATE oauth_identities
                SET provider_email = $2, updated_at = NOW()
                WHERE id = $1
                """,
                known["identity_id"],
                provider_email,
            )
            await conn.execute(
                """
                INSERT INTO auth_exchange_codes (
                    code_hash, user_id, provider, intent, expires_at
                )
                VALUES ($1, $2, $3, 'authenticate', $4)
                """,
                exchange_code_hash,
                known["user_id"],
                provider,
                exchange_expires_at,
            )
            return {"status": "ok", "outbox_id": None}

        existing_user_id = await conn.fetchval(
            "SELECT id FROM users WHERE LOWER(email) = LOWER($1) LIMIT 1",
            provider_email,
        )
        if existing_user_id is not None:
            return {"status": "error", "error": "email_collision"}

        try:
            async with conn.transaction():
                await invalidate_active_signup_challenges(conn, provider_email)
                new_user_id: UUID = await conn.fetchval(
                    """
                    INSERT INTO users (email, display_name, is_active, email_verified_at)
                    VALUES ($1, $2, TRUE, NOW())
                    RETURNING id
                    """,
                    provider_email,
                    display_name,
                )
                org_id: UUID = await conn.fetchval(
                    """
                    INSERT INTO organizations (name)
                    VALUES ($1)
                    RETURNING id
                    """,
                    f"{display_name}'s Organization",
                )
                workspace_id: UUID = await conn.fetchval(
                    """
                    INSERT INTO workspaces (org_id, name)
                    VALUES ($1, 'Personal')
                    RETURNING id
                    """,
                    org_id,
                )
                await conn.execute(
                    """
                    INSERT INTO workspace_members (workspace_id, user_id, role)
                    VALUES ($1, $2, 'owner')
                    """,
                    workspace_id,
                    new_user_id,
                )
                await conn.execute(
                    """
                    INSERT INTO oauth_identities (
                        user_id, provider, provider_subject, provider_email
                    )
                    VALUES ($1, $2, $3, $4)
                    """,
                    new_user_id,
                    provider,
                    provider_subject,
                    provider_email,
                )
                outbox_id: UUID | None = await conn.fetchval(
                    """
                    INSERT INTO email_outbox (
                        user_id, event_key, template_type, recipient_email, recipient_name
                    )
                    VALUES ($1, $2, 'welcome', $3, $4)
                    ON CONFLICT (event_key) DO NOTHING
                    RETURNING id
                    """,
                    new_user_id,
                    f"welcome:{new_user_id}",
                    provider_email,
                    display_name,
                )
                await conn.execute(
                    """
                    INSERT INTO auth_exchange_codes (
                        code_hash, user_id, provider, intent, expires_at
                    )
                    VALUES ($1, $2, $3, 'authenticate', $4)
                    """,
                    exchange_code_hash,
                    new_user_id,
                    provider,
                    exchange_expires_at,
                )
        except asyncpg.UniqueViolationError:
            return {"status": "error", "error": "email_collision"}

        return {"status": "ok", "outbox_id": outbox_id}


async def consume_auth_exchange_code(
    conn: asyncpg.Connection,
    code_hash: str,
) -> asyncpg.Record | None:
    """Atomically mark a one-time OAuth callback exchange code as consumed."""
    return await conn.fetchrow(
        """
        UPDATE auth_exchange_codes
        SET consumed_at = NOW()
        WHERE code_hash = $1
          AND consumed_at IS NULL
          AND expires_at > NOW()
        RETURNING *
        """,
        code_hash,
    )


async def get_user_identities_state(
    conn: asyncpg.Connection,
    user_id: UUID,
) -> tuple[bool, list[asyncpg.Record]]:
    """Fetch password availability and all linked OAuth identities for a user."""
    has_password = bool(
        await conn.fetchval(
            """
            SELECT EXISTS (
                SELECT 1
                FROM user_credentials
                WHERE user_id = $1
                  AND password_hash IS NOT NULL
                  AND password_hash <> ''
            )
            """,
            user_id,
        )
    )
    rows = await conn.fetch(
        """
        SELECT provider, provider_email, created_at
        FROM oauth_identities
        WHERE user_id = $1
        ORDER BY created_at ASC, provider ASC
        """,
        user_id,
    )
    return has_password, rows


async def unlink_oauth_identity(
    conn: asyncpg.Connection,
    *,
    user_id: UUID,
    provider: str,
) -> dict[str, Any]:
    """Atomically disconnect an OAuth provider while preventing last-method lockout."""
    async with conn.transaction():
        user_row = await conn.fetchrow(
            "SELECT id, email, is_active FROM users WHERE id = $1 FOR UPDATE",
            user_id,
        )
        if user_row is None or not user_row["is_active"]:
            return {"status": "user_inactive"}

        exists = await conn.fetchval(
            "SELECT 1 FROM oauth_identities WHERE user_id = $1 AND provider = $2",
            user_id,
            provider,
        )
        if not exists:
            return {"status": "not_found"}

        has_password = bool(
            await conn.fetchval(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM user_credentials
                    WHERE user_id = $1
                      AND password_hash IS NOT NULL
                      AND password_hash <> ''
                )
                """,
                user_id,
            )
        )
        other_count = int(
            await conn.fetchval(
                """
                SELECT COUNT(*)
                FROM oauth_identities
                WHERE user_id = $1 AND provider <> $2
                """,
                user_id,
                provider,
            )
            or 0
        )

        if (1 if has_password else 0) + other_count < 1:
            return {"status": "last_method"}

        await conn.execute(
            "DELETE FROM oauth_identities WHERE user_id = $1 AND provider = $2",
            user_id,
            provider,
        )
        remaining = await conn.fetch(
            """
            SELECT provider, provider_email, created_at
            FROM oauth_identities
            WHERE user_id = $1
            ORDER BY created_at ASC, provider ASC
            """,
            user_id,
        )
        return {
            "status": "ok",
            "email": user_row["email"],
            "has_password": has_password,
            "identities": remaining,
        }


async def update_user_preferences(
    conn: asyncpg.Connection,
    *,
    user_id: UUID,
    display_name: str | None = None,
    share_testing_data: bool | None = None,
    acknowledge_privacy_notice: bool = False,
    preferred_model_profile: str | None = None,
    preferred_effort_everyday: str | None = None,
    preferred_effort_reasoning: str | None = None,
) -> None:
    """Update user profile display_name, testing data opt-in, privacy acknowledgement, and model preferences."""
    if (
        display_name is None
        and share_testing_data is None
        and not acknowledge_privacy_notice
        and preferred_model_profile is None
        and preferred_effort_everyday is None
        and preferred_effort_reasoning is None
    ):
        return

    await conn.execute(
        """
        UPDATE users
        SET
            display_name = COALESCE($2, display_name),
            share_testing_data = COALESCE($3, share_testing_data),
            privacy_notice_acknowledged_at = CASE
                WHEN $4 THEN COALESCE(privacy_notice_acknowledged_at, NOW())
                ELSE privacy_notice_acknowledged_at
            END,
            preferred_model_profile = COALESCE($5, preferred_model_profile),
            preferred_effort_everyday = COALESCE($6, preferred_effort_everyday),
            preferred_effort_reasoning = COALESCE($7, preferred_effort_reasoning),
            updated_at = NOW()
        WHERE id = $1
        """,
        user_id,
        display_name,
        share_testing_data,
        acknowledge_privacy_notice,
        preferred_model_profile,
        preferred_effort_everyday,
        preferred_effort_reasoning,
    )
