"""Google OpenID Connect and GitHub OAuth 2.0 provider client."""

import json
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from urllib.parse import urlencode

import httpx
import jwt
import jwt.algorithms

from app.config import Settings

logger = logging.getLogger(__name__)

OAuthProvider = Literal["google", "github"]
SUPPORTED_OAUTH_PROVIDERS: frozenset[str] = frozenset({"google", "github"})

_GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
_GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
_GOOGLE_ISSUERS = ["https://accounts.google.com", "accounts.google.com"]
_GOOGLE_JWKS_CACHE_TTL_SECONDS = 300.0

_GITHUB_AUTH_URL = "https://github.com/login/oauth/authorize"
_GITHUB_TOKEN_URL = "https://github.com/login/oauth/access_token"
_GITHUB_USER_URL = "https://api.github.com/user"
_GITHUB_USER_EMAILS_URL = "https://api.github.com/user/emails"
_GITHUB_API_VERSION = "2022-11-28"
_GITHUB_USER_AGENT = "WikiMe-Auth"
_GITHUB_NOREPLY_SUFFIX = "@users.noreply.github.com"

_HTTP_TIMEOUT_SECONDS = 10.0
_MAX_DISPLAY_NAME_LENGTH = 100


@dataclass(frozen=True)
class VerifiedOAuthIdentity:
    """Verified, normalized external identity resolved from an OAuth/OIDC provider."""

    provider: OAuthProvider
    provider_subject: str
    email: str
    display_name: str


class OAuthFlowError(Exception):
    """Structured error raised during OAuth/OIDC authorization or token exchange."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


class OAuthProviderClient(Protocol):
    """Protocol for building OAuth authorization URLs and verifying callbacks."""

    def build_authorization_url(
        self,
        provider: OAuthProvider,
        *,
        state: str,
        code_challenge: str,
        nonce: str | None,
        cfg: Settings,
    ) -> str: ...

    async def exchange_code_for_identity(
        self,
        provider: OAuthProvider,
        *,
        code: str,
        code_verifier: str,
        expected_nonce: str | None,
        cfg: Settings,
    ) -> VerifiedOAuthIdentity: ...


def _parse_rsa_public_key_from_jwk(jwk_dict: dict[str, Any]) -> Any:
    """Convert an RSA JWK dictionary into a PyJWT-compatible RSA public key."""
    key_obj = jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(jwk_dict))
    if hasattr(key_obj, "public_key") and callable(key_obj.public_key):
        return key_obj.public_key()
    return key_obj


def _parse_jwks_keys(raw_jwks: dict[str, Any]) -> dict[str, Any]:
    """Parse either a standard JWKS payload {'keys': [...]} or a {kid: key} map."""
    parsed: dict[str, Any] = {}
    keys_list = raw_jwks.get("keys")
    if isinstance(keys_list, list):
        for entry in keys_list:
            if not isinstance(entry, dict):
                continue
            kid = entry.get("kid")
            kty = entry.get("kty")
            if not isinstance(kid, str) or not kid.strip():
                continue
            if kty is not None and kty != "RSA":
                continue
            try:
                parsed[kid.strip()] = _parse_rsa_public_key_from_jwk(entry)
            except (jwt.PyJWTError, ValueError, TypeError):
                logger.debug("Skipping non-RSA or malformed JWKS entry")
                continue
        return parsed

    for kid, value in raw_jwks.items():
        if not isinstance(kid, str) or not kid.strip():
            continue
        if isinstance(value, dict):
            parsed[kid.strip()] = _parse_rsa_public_key_from_jwk(value)
        else:
            parsed[kid.strip()] = value
    return parsed


def _is_valid_email_shape(email: str) -> bool:
    """Return True if email contains non-empty local and domain parts separated by @."""
    local_part, sep, domain_part = email.partition("@")
    return bool(sep and local_part and domain_part and "@" not in domain_part)


class HttpOAuthProviderClient:
    """HTTPX-backed Google OIDC and GitHub OAuth 2.0 provider client."""

    def __init__(
        self,
        transport: httpx.AsyncBaseTransport | None = None,
        google_jwks_keys: dict[str, Any] | None = None,
    ) -> None:
        self._transport = transport
        self._static_google_keys: dict[str, Any] | None = (
            _parse_jwks_keys(google_jwks_keys)
            if google_jwks_keys is not None
            else None
        )
        self._cached_google_keys: dict[str, Any] = {}
        self._cached_google_keys_expires_at: float = 0.0

    def build_authorization_url(
        self,
        provider: OAuthProvider,
        *,
        state: str,
        code_challenge: str,
        nonce: str | None = None,
        cfg: Settings,
    ) -> str:
        """Construct the provider authorization redirect URL with PKCE S256."""
        if (
            not state
            or not state.strip()
            or not code_challenge
            or not code_challenge.strip()
        ):
            raise OAuthFlowError(
                "invalid_state",
                "OAuth state and PKCE code challenge are required.",
            )

        if provider == "google":
            if not cfg.is_google_configured:
                raise OAuthFlowError(
                    "provider_unavailable",
                    "Google sign-in is not configured.",
                )
            if not nonce or not nonce.strip():
                raise OAuthFlowError(
                    "invalid_state",
                    "OpenID Connect nonce is required for Google sign-in.",
                )
            params = {
                "client_id": cfg.GOOGLE_CLIENT_ID.strip(),
                "redirect_uri": cfg.GOOGLE_REDIRECT_URI.strip(),
                "response_type": "code",
                "scope": "openid email profile",
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
                "prompt": "select_account",
                "nonce": nonce,
            }
            return f"{_GOOGLE_AUTH_URL}?{urlencode(params)}"

        if provider == "github":
            if not cfg.is_github_configured:
                raise OAuthFlowError(
                    "provider_unavailable",
                    "GitHub sign-in is not configured.",
                )
            params = {
                "client_id": cfg.GITHUB_CLIENT_ID.strip(),
                "redirect_uri": cfg.GITHUB_REDIRECT_URI.strip(),
                "scope": "read:user user:email",
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
            return f"{_GITHUB_AUTH_URL}?{urlencode(params)}"

        raise OAuthFlowError(
            "provider_unavailable",
            f"Unsupported OAuth provider '{provider}'.",
        )

    async def exchange_code_for_identity(
        self,
        provider: OAuthProvider,
        *,
        code: str,
        code_verifier: str,
        expected_nonce: str | None = None,
        cfg: Settings,
    ) -> VerifiedOAuthIdentity:
        """Exchange an authorization code for a verified provider identity."""
        if provider == "google":
            return await self._exchange_google(
                code=code,
                code_verifier=code_verifier,
                expected_nonce=expected_nonce,
                cfg=cfg,
            )
        if provider == "github":
            return await self._exchange_github(
                code=code,
                code_verifier=code_verifier,
                cfg=cfg,
            )
        raise OAuthFlowError(
            "provider_unavailable",
            f"Unsupported OAuth provider '{provider}'.",
        )

    async def _fetch_google_jwks(
        self,
        client: httpx.AsyncClient,
    ) -> dict[str, Any]:
        """Fetch and parse Google's OIDC RSA signing keys."""
        try:
            resp = await client.get(_GOOGLE_JWKS_URL)
        except httpx.HTTPError as exc:
            raise OAuthFlowError(
                "oauth_exchange_failed",
                "Failed to fetch Google OIDC signing keys.",
            ) from exc

        if resp.status_code != 200:
            raise OAuthFlowError(
                "oauth_exchange_failed",
                "Failed to fetch Google OIDC signing keys.",
            )

        try:
            payload = resp.json()
        except ValueError as exc:
            raise OAuthFlowError(
                "oauth_exchange_failed",
                "Invalid Google OIDC signing keys response.",
            ) from exc

        if not isinstance(payload, dict) or not isinstance(payload.get("keys"), list):
            raise OAuthFlowError(
                "oauth_exchange_failed",
                "Invalid Google OIDC signing keys response.",
            )

        return _parse_jwks_keys(payload)

    async def _resolve_google_signing_key(
        self,
        client: httpx.AsyncClient,
        kid: str,
    ) -> Any:
        """Resolve the RSA public key matching `kid`, re-fetching once on cache miss."""
        if self._static_google_keys is not None:
            key = self._static_google_keys.get(kid)
            if key is None:
                raise OAuthFlowError(
                    "oauth_exchange_failed",
                    "Unable to find matching Google OIDC signing key.",
                )
            return key

        if self._transport is None:
            now = time.monotonic()
            if self._cached_google_keys and now < self._cached_google_keys_expires_at:
                cached_key = self._cached_google_keys.get(kid)
                if cached_key is not None:
                    return cached_key

            fresh_keys = await self._fetch_google_jwks(client)
            self._cached_google_keys = fresh_keys
            self._cached_google_keys_expires_at = (
                time.monotonic() + _GOOGLE_JWKS_CACHE_TTL_SECONDS
            )
            resolved = fresh_keys.get(kid)
            if resolved is None:
                raise OAuthFlowError(
                    "oauth_exchange_failed",
                    "Unable to find matching Google OIDC signing key.",
                )
            return resolved

        keys = await self._fetch_google_jwks(client)
        resolved = keys.get(kid)
        if resolved is None:
            refreshed = await self._fetch_google_jwks(client)
            resolved = refreshed.get(kid)
        if resolved is None:
            raise OAuthFlowError(
                "oauth_exchange_failed",
                "Unable to find matching Google OIDC signing key.",
            )
        return resolved

    async def _exchange_google(
        self,
        *,
        code: str,
        code_verifier: str,
        expected_nonce: str | None,
        cfg: Settings,
    ) -> VerifiedOAuthIdentity:
        """Exchange Google authorization code and verify OIDC ID token."""
        if not cfg.is_google_configured:
            raise OAuthFlowError(
                "provider_unavailable",
                "Google sign-in is not configured.",
            )
        if not code or not code.strip() or not code_verifier or not code_verifier.strip():
            raise OAuthFlowError(
                "oauth_exchange_failed",
                "Failed to exchange Google authorization code.",
            )

        async with httpx.AsyncClient(
            transport=self._transport,
            timeout=_HTTP_TIMEOUT_SECONDS,
        ) as client:
            try:
                token_resp = await client.post(
                    _GOOGLE_TOKEN_URL,
                    data={
                        "code": code,
                        "client_id": cfg.GOOGLE_CLIENT_ID.strip(),
                        "client_secret": cfg.GOOGLE_CLIENT_SECRET.strip(),
                        "redirect_uri": cfg.GOOGLE_REDIRECT_URI.strip(),
                        "grant_type": "authorization_code",
                        "code_verifier": code_verifier,
                    },
                )
            except httpx.HTTPError as exc:
                raise OAuthFlowError(
                    "oauth_exchange_failed",
                    "Failed to exchange Google authorization code.",
                ) from exc

            if token_resp.status_code != 200:
                raise OAuthFlowError(
                    "oauth_exchange_failed",
                    "Failed to exchange Google authorization code.",
                )

            try:
                token_data = token_resp.json()
            except ValueError as exc:
                raise OAuthFlowError(
                    "oauth_exchange_failed",
                    "Failed to exchange Google authorization code.",
                ) from exc

            if not isinstance(token_data, dict):
                raise OAuthFlowError(
                    "oauth_exchange_failed",
                    "Failed to exchange Google authorization code.",
                )

            id_token = token_data.get("id_token")
            del token_data
            if not isinstance(id_token, str) or not id_token.strip():
                raise OAuthFlowError(
                    "oauth_exchange_failed",
                    "Failed to exchange Google authorization code.",
                )

            try:
                header = jwt.get_unverified_header(id_token)
            except jwt.PyJWTError as exc:
                raise OAuthFlowError(
                    "oauth_exchange_failed",
                    "Invalid Google ID token header.",
                ) from exc

            kid = header.get("kid")
            if not isinstance(kid, str) or not kid.strip():
                raise OAuthFlowError(
                    "oauth_exchange_failed",
                    "Missing key identifier in Google ID token header.",
                )

            signing_key = await self._resolve_google_signing_key(client, kid.strip())

        try:
            claims: dict[str, Any] = jwt.decode(
                id_token,
                signing_key,
                algorithms=["RS256"],
                audience=cfg.GOOGLE_CLIENT_ID.strip(),
                issuer=_GOOGLE_ISSUERS,
                options={"require": ["sub", "iss", "aud", "exp", "iat"]},
            )
        except jwt.PyJWTError as exc:
            raise OAuthFlowError(
                "oauth_exchange_failed",
                "Failed to verify Google ID token.",
            ) from exc

        token_nonce = claims.get("nonce")
        if (
            not expected_nonce
            or not isinstance(token_nonce, str)
            or not token_nonce
            or not secrets.compare_digest(
                token_nonce.encode("utf-8"),
                expected_nonce.encode("utf-8"),
            )
        ):
            raise OAuthFlowError("invalid_state", "Invalid OpenID Connect nonce.")

        sub = str(claims.get("sub") or "").strip()
        if not sub:
            raise OAuthFlowError(
                "oauth_exchange_failed",
                "Missing Google subject identifier.",
            )

        email_verified_claim = claims.get("email_verified")
        is_email_verified = (
            email_verified_claim is True or email_verified_claim == "true"
        )
        raw_email = str(claims.get("email") or "").strip().lower()
        if not is_email_verified or not _is_valid_email_shape(raw_email):
            raise OAuthFlowError(
                "unverified_email",
                "Google account does not have a verified email address.",
            )

        display_name = (
            str(claims.get("name") or "").strip() or raw_email.split("@")[0]
        )
        return VerifiedOAuthIdentity(
            provider="google",
            provider_subject=sub,
            email=raw_email,
            display_name=display_name[:_MAX_DISPLAY_NAME_LENGTH],
        )

    async def _exchange_github(
        self,
        *,
        code: str,
        code_verifier: str,
        cfg: Settings,
    ) -> VerifiedOAuthIdentity:
        """Exchange GitHub authorization code and fetch verified user identity."""
        if not cfg.is_github_configured:
            raise OAuthFlowError(
                "provider_unavailable",
                "GitHub sign-in is not configured.",
            )
        if not code or not code.strip() or not code_verifier or not code_verifier.strip():
            raise OAuthFlowError(
                "oauth_exchange_failed",
                "Failed to exchange GitHub authorization code.",
            )

        async with httpx.AsyncClient(
            transport=self._transport,
            timeout=_HTTP_TIMEOUT_SECONDS,
        ) as client:
            try:
                token_resp = await client.post(
                    _GITHUB_TOKEN_URL,
                    headers={"Accept": "application/json"},
                    data={
                        "client_id": cfg.GITHUB_CLIENT_ID.strip(),
                        "client_secret": cfg.GITHUB_CLIENT_SECRET.strip(),
                        "code": code,
                        "redirect_uri": cfg.GITHUB_REDIRECT_URI.strip(),
                        "code_verifier": code_verifier,
                    },
                )
            except httpx.HTTPError as exc:
                raise OAuthFlowError(
                    "oauth_exchange_failed",
                    "Failed to exchange GitHub authorization code.",
                ) from exc

            if token_resp.status_code != 200:
                raise OAuthFlowError(
                    "oauth_exchange_failed",
                    "Failed to exchange GitHub authorization code.",
                )

            try:
                token_data = token_resp.json()
            except ValueError as exc:
                raise OAuthFlowError(
                    "oauth_exchange_failed",
                    "Failed to exchange GitHub authorization code.",
                ) from exc

            if not isinstance(token_data, dict) or token_data.get("error"):
                raise OAuthFlowError(
                    "oauth_exchange_failed",
                    "Failed to exchange GitHub authorization code.",
                )

            gh_access_token = token_data.get("access_token")
            del token_data
            if not isinstance(gh_access_token, str) or not gh_access_token.strip():
                raise OAuthFlowError(
                    "oauth_exchange_failed",
                    "Failed to exchange GitHub authorization code.",
                )

            gh_headers = {
                "Authorization": f"Bearer {gh_access_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": _GITHUB_API_VERSION,
                "User-Agent": _GITHUB_USER_AGENT,
            }
            del gh_access_token

            try:
                try:
                    user_resp = await client.get(_GITHUB_USER_URL, headers=gh_headers)
                except httpx.HTTPError as exc:
                    raise OAuthFlowError(
                        "oauth_exchange_failed",
                        "Failed to fetch GitHub user profile.",
                    ) from exc

                if user_resp.status_code != 200:
                    raise OAuthFlowError(
                        "oauth_exchange_failed",
                        "Failed to fetch GitHub user profile.",
                    )

                try:
                    user_json = user_resp.json()
                except ValueError as exc:
                    raise OAuthFlowError(
                        "oauth_exchange_failed",
                        "Invalid GitHub user profile response.",
                    ) from exc

                if not isinstance(user_json, dict):
                    raise OAuthFlowError(
                        "oauth_exchange_failed",
                        "Invalid GitHub user profile response.",
                    )

                raw_user_id = user_json.get("id")
                if (
                    raw_user_id is None
                    or isinstance(raw_user_id, bool)
                    or not isinstance(raw_user_id, (int, str))
                ):
                    raise OAuthFlowError(
                        "oauth_exchange_failed",
                        "Missing GitHub user identifier.",
                    )
                provider_subject = str(raw_user_id).strip()
                if not provider_subject:
                    raise OAuthFlowError(
                        "oauth_exchange_failed",
                        "Missing GitHub user identifier.",
                    )

                display_name = str(
                    user_json.get("name") or user_json.get("login") or ""
                ).strip()

                try:
                    emails_resp = await client.get(
                        _GITHUB_USER_EMAILS_URL,
                        headers=gh_headers,
                    )
                except httpx.HTTPError as exc:
                    raise OAuthFlowError(
                        "oauth_exchange_failed",
                        "Failed to fetch GitHub user emails.",
                    ) from exc
            finally:
                gh_headers.clear()

        if emails_resp.status_code != 200:
            raise OAuthFlowError(
                "oauth_exchange_failed",
                "Failed to fetch GitHub user emails.",
            )

        try:
            emails_json = emails_resp.json()
        except ValueError as exc:
            raise OAuthFlowError(
                "oauth_exchange_failed",
                "Invalid GitHub user emails response.",
            ) from exc

        if not isinstance(emails_json, list):
            raise OAuthFlowError(
                "oauth_exchange_failed",
                "Invalid GitHub user emails response.",
            )

        verified_candidates: list[tuple[tuple[bool, bool], str]] = []
        for entry in emails_json:
            if not isinstance(entry, dict):
                continue
            if entry.get("verified") is not True:
                continue
            raw_email = entry.get("email")
            if not isinstance(raw_email, str):
                continue
            normalized_email = raw_email.strip().lower()
            if not _is_valid_email_shape(normalized_email):
                continue
            priority = (
                not normalized_email.endswith(_GITHUB_NOREPLY_SUFFIX),
                entry.get("primary") is True,
            )
            verified_candidates.append((priority, normalized_email))

        if not verified_candidates:
            raise OAuthFlowError(
                "unverified_email",
                "GitHub account does not have a verified email address.",
            )

        verified_candidates.sort(key=lambda item: item[0], reverse=True)
        selected_email = verified_candidates[0][1]
        resolved_display_name = (
            display_name or selected_email.split("@")[0]
        )[:_MAX_DISPLAY_NAME_LENGTH]

        return VerifiedOAuthIdentity(
            provider="github",
            provider_subject=provider_subject,
            email=selected_email,
            display_name=resolved_display_name,
        )


_default_oauth_client = HttpOAuthProviderClient()


def get_oauth_client() -> OAuthProviderClient:
    """FastAPI dependency returning the default OAuth/OIDC provider client."""
    return _default_oauth_client


__all__ = [
    "SUPPORTED_OAUTH_PROVIDERS",
    "HttpOAuthProviderClient",
    "OAuthFlowError",
    "OAuthProvider",
    "OAuthProviderClient",
    "VerifiedOAuthIdentity",
    "get_oauth_client",
]
