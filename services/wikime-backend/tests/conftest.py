"""Pytest configuration and async fixtures for wikime-backend authentication tests."""

from __future__ import annotations

import base64
import os
import sys
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import asyncpg
import httpx
import jwt
import pytest
import pytest_asyncio
from asgi_lifespan import LifespanManager
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import ASGITransport, AsyncClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

WIKIME_DB_DIR = BACKEND_DIR.parent / "wikime-db"
if str(WIKIME_DB_DIR) not in sys.path:
    sys.path.insert(0, str(WIKIME_DB_DIR))

MIGRATIONS_DIR = WIKIME_DB_DIR / "migrations"

# Configure deterministic test environment before importing app.config / app.main
os.environ.setdefault("ENVIRONMENT", "production")
os.environ.setdefault(
    "JWT_SECRET",
    "wikime-pytest-jwt-signing-key-9f8e7d6c5b4a3210-fedcba9876543210",
)
os.environ.setdefault("JWT_ALGORITHM", "HS256")
os.environ.setdefault("ACCESS_TOKEN_TTL_MINUTES", "15")
os.environ.setdefault("REFRESH_TOKEN_TTL_DAYS", "14")
os.environ.setdefault("COOKIE_SECURE", "true")
os.environ.setdefault("CORS_ALLOWED_ORIGINS", "https://wikime.dev")
os.environ.setdefault("LOGIN_MAX_ATTEMPTS", "5")
os.environ.setdefault("LOGIN_LOCKOUT_MINUTES", "15")

from app.ai_client import AiServiceError, get_ai_client
from app.auth.email import EmailDeliveryError, get_email_service
from app.auth.oauth import HttpOAuthProviderClient, get_oauth_client
from app.config import Settings, get_settings
from app.db import get_db_pool, normalize_postgres_url, resolve_asyncpg_ssl
from app.knowledge.service import get_qdrant_store
from app.main import app
from app.security import create_access_token, hash_password


def _require_postgres_url() -> str:
    url = os.getenv("POSTGRES_URL", "").strip()
    if not url:
        if os.getenv("CI"):
            pytest.fail("POSTGRES_URL must be set in CI to run backend auth tests.")
        pytest.skip("POSTGRES_URL is not set; skipping PostgreSQL-backed backend tests.")
    return url


async def _ensure_schema_initialized(postgres_url: str) -> None:
    migration_paths = sorted(MIGRATIONS_DIR.glob("*.sql"))
    if not migration_paths:
        pytest.fail(f"No migration SQL files found in {MIGRATIONS_DIR}")

    normalized_url = normalize_postgres_url(postgres_url)
    ssl_arg = resolve_asyncpg_ssl(normalized_url)
    connect_kwargs: dict[str, Any] = {"timeout": 5.0}
    if ssl_arg is not None:
        connect_kwargs["ssl"] = ssl_arg
    try:
        conn = await asyncpg.connect(normalized_url, **connect_kwargs)
    except (OSError, asyncpg.PostgresError) as exc:
        if os.getenv("CI"):
            pytest.fail(f"Unable to connect to PostgreSQL in CI: {exc}")
        pytest.skip(f"PostgreSQL is not reachable at POSTGRES_URL: {exc}")

    try:
        for migration_path in migration_paths:
            sql_script = migration_path.read_text(encoding="utf-8")
            await conn.execute(sql_script)
    finally:
        await conn.close()


async def _truncate_auth_tables(conn: asyncpg.Connection) -> None:
    await conn.execute(
        """
        TRUNCATE TABLE
            daily_ai_token_usage,
            api_idempotency_keys,
            conversation_messages,
            conversations,
            conflicts,
            knowledge_jobs,
            memory_chunks,
            upload_sources,
            ingest_drafts,
            item_versions,
            items,
            audit_logs,
            email_webhook_inbox,
            email_outbox,
            auth_exchange_codes,
            oauth_states,
            oauth_identities,
            signup_challenges,
            refresh_sessions,
            workspace_members,
            user_credentials,
            users,
            workspaces,
            organizations
        RESTART IDENTITY CASCADE;
        """
    )


@pytest_asyncio.fixture
async def client() -> AsyncIterator[AsyncClient]:
    """Provide an ASGI AsyncClient running app lifespan against a clean PostgreSQL schema."""
    postgres_url = _require_postgres_url()
    await _ensure_schema_initialized(postgres_url)

    os.environ["POSTGRES_URL"] = postgres_url
    get_settings.cache_clear()
    # Update the module-level settings instance imported by app.main
    from app import config as app_config

    app_config.settings.POSTGRES_URL = postgres_url

    async with LifespanManager(app) as manager:
        pool = get_db_pool()
        async with pool.acquire() as conn:
            await _truncate_auth_tables(conn)

        transport = ASGITransport(app=manager.app)
        async with AsyncClient(
            transport=transport,
            base_url="https://testserver",
        ) as async_client:
            try:
                yield async_client
            finally:
                app.dependency_overrides.clear()
                async with pool.acquire() as conn:
                    await _truncate_auth_tables(conn)


@pytest_asyncio.fixture
async def db_pool(client: AsyncClient) -> asyncpg.Pool:
    """Expose the active asyncpg pool initialized by the app lifespan."""
    return get_db_pool()


@pytest_asyncio.fixture
async def seeded_user(db_pool: asyncpg.Pool) -> dict[str, Any]:
    """Seed an active owner user with Argon2id credentials and Personal workspace."""
    email = "owner@wikime.dev"
    password = "CorrectHorseBatteryStaple!"
    display_name = "WikiMe Owner"
    password_hash = hash_password(password)

    async with db_pool.acquire() as conn, conn.transaction():
        org_id = await conn.fetchval(
            "INSERT INTO organizations (name) VALUES ($1) RETURNING id;",
            "WikiMe",
        )
        workspace_id = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, $2) RETURNING id;",
            org_id,
            "Personal",
        )
        user_id = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, is_active, email_verified_at)
            VALUES ($1, $2, TRUE, NOW())
            RETURNING id;
            """,
            email,
            display_name,
        )
        await conn.execute(
            """
            INSERT INTO user_credentials (user_id, password_hash)
            VALUES ($1, $2);
            """,
            user_id,
            password_hash,
        )
        await conn.execute(
            """
            INSERT INTO workspace_members (workspace_id, user_id, role)
            VALUES ($1, $2, 'owner');
            """,
            workspace_id,
            user_id,
        )

    return {
        "user_id": user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id)),
        "email": email,
        "password": password,
        "display_name": display_name,
        "org_id": org_id if isinstance(org_id, uuid.UUID) else uuid.UUID(str(org_id)),
        "workspace_id": (
            workspace_id
            if isinstance(workspace_id, uuid.UUID)
            else uuid.UUID(str(workspace_id))
        ),
        "workspace_name": "Personal",
        "role": "owner",
    }


def _int_to_base64url(value: int) -> str:
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def build_test_auth_settings(**overrides: Any) -> Settings:
    """Create a Settings instance with Resend, Google, and GitHub enabled for tests."""
    base = get_settings()
    defaults: dict[str, Any] = {
        "PUBLIC_WEB_URL": "https://wikime.dev",
        "RESEND_ENABLED": True,
        "RESEND_API_KEY": "re_test_valid_api_key_2026",
        "RESEND_FROM_EMAIL": "WikiMe <no-reply@wikime.dev>",
        "RESEND_WELCOME_FROM_EMAIL": "WikiMe <welcome-no-reply@wikime.dev>",
        "GOOGLE_OAUTH_ENABLED": True,
        "GOOGLE_CLIENT_ID": "test-google-client-id.apps.googleusercontent.com",
        "GOOGLE_CLIENT_SECRET": "test-google-client-secret-2026",
        "GOOGLE_REDIRECT_URI": "https://testserver/api/v1/auth/oauth/google/callback",
        "GITHUB_OAUTH_ENABLED": True,
        "GITHUB_CLIENT_ID": "test-github-client-id",
        "GITHUB_CLIENT_SECRET": "test-github-client-secret-2026",
        "GITHUB_REDIRECT_URI": "https://testserver/api/v1/auth/oauth/github/callback",
    }
    defaults.update(overrides)
    return base.model_copy(update=defaults)


class FakeEmailService:
    """In-memory EmailService fake recording OTP and welcome deliveries."""

    def __init__(self) -> None:
        self.otp_emails: list[dict[str, Any]] = []
        self.welcome_emails: list[dict[str, Any]] = []
        self.delivery_statuses: dict[str, str | None] = {}
        self.fail_otp: bool = False
        self.fail_welcome: bool = False
        self.fail_status_lookup: bool = False
        self._counter = 0

    async def send_signup_otp(
        self,
        *,
        to_email: str,
        display_name: str,
        otp_code: str,
        expires_minutes: int,
        idempotency_key: str,
    ) -> str:
        if self.fail_otp:
            raise EmailDeliveryError("Simulated Resend OTP delivery failure.")
        self._counter += 1
        message_id = f"re_otp_{self._counter}"
        self.otp_emails.append(
            {
                "to_email": to_email,
                "display_name": display_name,
                "otp_code": otp_code,
                "expires_minutes": expires_minutes,
                "idempotency_key": idempotency_key,
                "message_id": message_id,
            }
        )
        return message_id

    async def send_welcome_email(
        self,
        *,
        to_email: str,
        display_name: str,
        dashboard_url: str,
        idempotency_key: str,
    ) -> str:
        if self.fail_welcome:
            raise EmailDeliveryError("Simulated Resend welcome delivery failure.")
        self._counter += 1
        message_id = f"re_welcome_{self._counter}"
        self.welcome_emails.append(
            {
                "to_email": to_email,
                "display_name": display_name,
                "dashboard_url": dashboard_url,
                "idempotency_key": idempotency_key,
                "message_id": message_id,
            }
        )
        return message_id

    async def get_email_delivery_status(self, *, message_id: str) -> str | None:
        if self.fail_status_lookup:
            raise EmailDeliveryError("Simulated Resend status lookup failure.")
        return self.delivery_statuses.get(message_id)


class OAuthTestHarness:
    """MockTransport-backed Google RS256 OIDC + GitHub OAuth harness for HttpOAuthProviderClient."""

    def __init__(self, google_client_id: str) -> None:
        self.google_client_id = google_client_id
        self.kid = "wikime-test-rsa-key-1"
        self.private_key = rsa.generate_private_key(
            public_exponent=65537,
            key_size=2048,
        )
        pub_numbers = self.private_key.public_key().public_numbers()
        self.public_jwk: dict[str, Any] = {
            "kty": "RSA",
            "use": "sig",
            "alg": "RS256",
            "kid": self.kid,
            "n": _int_to_base64url(pub_numbers.n),
            "e": _int_to_base64url(pub_numbers.e),
        }

        self.google_sub = "google-sub-1001"
        self.google_email = "google.user@example.com"
        self.google_email_verified: bool | str = True
        self.google_name = "Google User"
        self.google_nonce = ""
        self.google_token_requests: list[dict[str, str]] = []

        self.github_id: int | str = 424242
        self.github_login = "octocat"
        self.github_name: str | None = "Octo Cat"
        self.github_emails: list[dict[str, Any]] = [
            {
                "email": "octocat@example.com",
                "primary": True,
                "verified": True,
                "visibility": "public",
            }
        ]
        self.github_token_requests: list[dict[str, str]] = []

        self.transport = httpx.MockTransport(self._handle_request)
        self.oauth_client = HttpOAuthProviderClient(transport=self.transport)

    def _sign_google_id_token(self) -> str:
        now = datetime.now(UTC)
        payload: dict[str, Any] = {
            "iss": "https://accounts.google.com",
            "aud": self.google_client_id,
            "sub": self.google_sub,
            "email": self.google_email,
            "email_verified": self.google_email_verified,
            "name": self.google_name,
            "nonce": self.google_nonce,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=5)).timestamp()),
        }
        return jwt.encode(
            payload,
            self.private_key,
            algorithm="RS256",
            headers={"kid": self.kid},
        )

    async def _handle_request(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "GET" and url == "https://www.googleapis.com/oauth2/v3/certs":
            return httpx.Response(200, json={"keys": [self.public_jwk]})

        if request.method == "POST" and url == "https://oauth2.googleapis.com/token":
            parsed = {
                key: values[0]
                for key, values in parse_qs(request.content.decode("utf-8")).items()
                if values
            }
            self.google_token_requests.append(parsed)
            return httpx.Response(
                200,
                json={
                    "id_token": self._sign_google_id_token(),
                    "access_token": "ya29.test-google-access-token",
                    "token_type": "Bearer",
                },
            )

        if request.method == "POST" and url == "https://github.com/login/oauth/access_token":
            parsed = {
                key: values[0]
                for key, values in parse_qs(request.content.decode("utf-8")).items()
                if values
            }
            self.github_token_requests.append(parsed)
            return httpx.Response(
                200,
                json={
                    "access_token": "gho_test_github_access_token",
                    "token_type": "bearer",
                    "scope": "read:user,user:email",
                },
            )

        if request.method == "GET" and url == "https://api.github.com/user":
            return httpx.Response(
                200,
                json={
                    "id": self.github_id,
                    "login": self.github_login,
                    "name": self.github_name,
                },
            )

        if request.method == "GET" and url == "https://api.github.com/user/emails":
            return httpx.Response(200, json=self.github_emails)

        return httpx.Response(404, json={"error": f"Unhandled mock URL: {url}"})


@pytest.fixture
def fake_email_service() -> FakeEmailService:
    """Provide and register a FakeEmailService override on the FastAPI app."""
    service = FakeEmailService()
    app.dependency_overrides[get_email_service] = lambda: service
    return service


@pytest.fixture
def oauth_harness() -> OAuthTestHarness:
    """Provide and register a MockTransport-backed HttpOAuthProviderClient override."""
    cfg = build_test_auth_settings()
    harness = OAuthTestHarness(google_client_id=cfg.GOOGLE_CLIENT_ID)
    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_oauth_client] = lambda: harness.oauth_client
    return harness


class FakeAiClient:
    """Configurable in-memory AiClientProtocol double for backend tests."""

    def __init__(self) -> None:
        self.recheck_calls: list[dict[str, Any]] = []
        self.merge_calls: list[dict[str, Any]] = []
        self.search_calls: list[dict[str, Any]] = []
        self.chat_calls: list[dict[str, Any]] = []
        self.recheck_conflicts: list[dict[str, Any]] = []
        self.merge_response: dict[str, Any] = {
            "title": "Merged Memory Title",
            "summary": "Merged summary combining existing and incoming knowledge.",
            "topics": ["MergedTopic"],
            "entities": ["MergedEntity"],
            "claims": ["Merged claim 1", "Merged claim 2"],
            "merged_text": "Merged full knowledge text combining both versions.",
        }
        self.semantic_hits: list[dict[str, Any]] = []
        self.chat_events: list[dict[str, Any]] = [
            {"event": "status", "data": {"message": "Retrieving saved knowledge..."}},
            {"event": "token", "data": {"token": "Hello "}},
            {"event": "token", "data": {"token": "world."}},
            {"event": "done", "data": {"finish_reason": "stop"}},
        ]
        self.chat_error: AiServiceError | None = None
        self.stream_delay_seconds: float = 0.0
        self.stream_closed: bool = False
        self.transcribe_calls: list[dict[str, Any]] = []
        self.transcribe_response: dict[str, Any] = {
            "text": "Hello WikiMe",
            "language": "en",
            "model": "whisper-large-v3",
            "duration_seconds": 1.25,
        }
        self.transcribe_error: AiServiceError | None = None

    async def recheck_ingest(
        self,
        *,
        workspace_id: str,
        user_id: str,
        ingest_id: str,
        title: str,
        summary: str,
        claims: Any,
        normalized_content_hash: str | None = None,
        analyzed_at: datetime | None = None,
        exclude_item_ids: Any = (),
        recent_items: Any = (),
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self.recheck_calls.append(
            {
                "workspace_id": workspace_id,
                "user_id": user_id,
                "ingest_id": ingest_id,
                "title": title,
                "summary": summary,
                "claims": list(claims),
                "normalized_content_hash": normalized_content_hash,
                "analyzed_at": analyzed_at,
                "exclude_item_ids": list(exclude_item_ids),
                "recent_items": list(recent_items),
            }
        )
        excluded = {str(x) for x in exclude_item_ids}
        filtered = [
            c
            for c in self.recheck_conflicts
            if str(c.get("existing_item_id")) not in excluded
        ]
        return {"conflicts": filtered}

    async def generate_merge_draft(
        self,
        *,
        workspace_id: str,
        user_id: str,
        ingest_id: str,
        existing_item_id: str,
        existing_version_id: str | None,
        existing_title: str,
        existing_summary: str,
        existing_text: str,
        existing_claims: Any,
        new_title: str,
        new_summary: str,
        new_text: str,
        new_claims: Any,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self.merge_calls.append(
            {
                "workspace_id": workspace_id,
                "user_id": user_id,
                "ingest_id": ingest_id,
                "existing_item_id": existing_item_id,
                "existing_title": existing_title,
                "new_title": new_title,
            }
        )
        return dict(self.merge_response)

    async def semantic_search(
        self,
        *,
        workspace_id: str,
        user_id: str,
        query: str,
        limit: int = 20,
        request_id: str | None = None,
    ) -> list[dict[str, Any]]:
        self.search_calls.append(
            {
                "workspace_id": workspace_id,
                "user_id": user_id,
                "query": query,
                "limit": limit,
            }
        )
        return list(self.semantic_hits)

    async def stream_rag_chat(
        self,
        *,
        workspace_id: str,
        user_id: str,
        conversation_id: str | None,
        query: str,
        history: Any = (),
        think_mode: bool = False,
        model_profile: str = "everyday",
        effort: str | None = None,
        request_id: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        import asyncio

        self.chat_calls.append(
            {
                "workspace_id": workspace_id,
                "user_id": user_id,
                "conversation_id": conversation_id,
                "query": query,
                "history": list(history),
                "think_mode": think_mode,
                "model_profile": model_profile,
                "effort": effort,
                "request_id": request_id,
            }
        )
        try:
            if self.chat_error is not None:
                raise self.chat_error
            for evt in self.chat_events:
                if self.stream_delay_seconds > 0:
                    await asyncio.sleep(self.stream_delay_seconds)
                yield evt
        finally:
            self.stream_closed = True

    async def transcribe_audio(
        self,
        *,
        audio_bytes: bytes,
        filename: str,
        content_type: str,
        language: str | None = None,
        prompt: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self.transcribe_calls.append(
            {
                "audio_bytes": audio_bytes,
                "filename": filename,
                "content_type": content_type,
                "language": language,
                "prompt": prompt,
                "request_id": request_id,
            }
        )
        if self.transcribe_error is not None:
            raise self.transcribe_error
        return dict(self.transcribe_response)


class FakeQdrantStore:
    """In-memory VectorIndex fake for backend delete/reconcile tests."""

    def __init__(self) -> None:
        self.collection_name = "wikime_memories_v1_2048"
        self.dimension = 2048
        self.deleted_items: list[dict[str, str]] = []

    async def ensure_collection(self) -> None:
        return None

    async def upsert_version_points(self, *, points: Any) -> list[uuid.UUID]:
        return []

    async def search(self, **kwargs: Any) -> list[Any]:
        return []

    async def swap_item_version(self, **kwargs: Any) -> list[uuid.UUID]:
        return []

    async def delete_item_vectors(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str | None = None,
    ) -> None:
        self.deleted_items.append(
            {
                "workspace_id": str(workspace_id),
                "user_id": str(user_id),
                "item_id": str(item_id),
            }
        )

    async def reconcile_item_vectors(self, **kwargs: Any) -> int:
        return 0


class KnowledgeTestHarness:
    """Bundle of fakes, temp upload root, and settings overrides for knowledge tests."""

    def __init__(
        self,
        *,
        ai_client: FakeAiClient,
        qdrant_store: FakeQdrantStore,
        upload_root: Path,
        cfg: Settings,
    ) -> None:
        self.ai_client = ai_client
        self.qdrant_store = qdrant_store
        self.upload_root = upload_root
        self.cfg = cfg

    def update_settings(self, **overrides: Any) -> Settings:
        self.cfg = self.cfg.model_copy(update=overrides)
        app.dependency_overrides[get_settings] = lambda: self.cfg
        return self.cfg

    def issue_token(
        self,
        *,
        user_id: uuid.UUID,
        email: str,
        org_id: uuid.UUID | None,
        workspace_id: uuid.UUID | None,
        role: str = "owner",
    ) -> str:
        token, _ = create_access_token(
            user_id=user_id,
            email=email,
            org_id=org_id,
            workspace_id=workspace_id,
            role=role,
            settings=self.cfg,
        )
        return token


@pytest.fixture
def knowledge_harness(tmp_path: Path) -> KnowledgeTestHarness:
    """Provide temp UPLOAD_STORAGE_ROOT, FakeAiClient, and FakeQdrantStore overrides."""
    upload_root = tmp_path / "uploads"
    upload_root.mkdir(parents=True, exist_ok=True)
    cfg = get_settings().model_copy(
        update={
            "UPLOAD_STORAGE_ROOT": str(upload_root),
            "KNOWLEDGE_RAG_ENABLED": True,
            "KNOWLEDGE_RAG_ALLOWED_EMAILS": "",
        }
    )
    ai_client = FakeAiClient()
    qdrant_store = FakeQdrantStore()

    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_ai_client] = lambda: ai_client
    app.dependency_overrides[get_qdrant_store] = lambda: qdrant_store

    return KnowledgeTestHarness(
        ai_client=ai_client,
        qdrant_store=qdrant_store,
        upload_root=upload_root,
        cfg=cfg,
    )


async def create_user_with_workspace(
    db_pool: asyncpg.Pool,
    *,
    email: str,
    display_name: str = "Test User",
    workspace_name: str = "Personal",
    role: str = "owner",
) -> dict[str, Any]:
    """Create a user, org, workspace, and membership in PostgreSQL."""
    password_hash = hash_password("CorrectHorseBatteryStaple!")
    async with db_pool.acquire() as conn, conn.transaction():
        org_id = await conn.fetchval(
            "INSERT INTO organizations (name) VALUES ($1) RETURNING id;",
            f"{display_name} Org",
        )
        workspace_id = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, $2) RETURNING id;",
            org_id,
            workspace_name,
        )
        user_id = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, is_active, email_verified_at)
            VALUES ($1, $2, TRUE, NOW())
            RETURNING id;
            """,
            email,
            display_name,
        )
        await conn.execute(
            "INSERT INTO user_credentials (user_id, password_hash) VALUES ($1, $2);",
            user_id,
            password_hash,
        )
        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, $3);",
            workspace_id,
            user_id,
            role,
        )
    return {
        "user_id": user_id,
        "email": email,
        "display_name": display_name,
        "org_id": org_id,
        "workspace_id": workspace_id,
        "role": role,
    }
