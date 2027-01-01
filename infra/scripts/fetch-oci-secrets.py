#!/usr/bin/env python3
"""Fetch WikiMe runtime secrets from OCI Vault via Instance Principal.

Uses the host-installed OCI Python SDK (`python39-oci-sdk`) so no OCI CLI or
in-container OCI SDK dependencies are required. Never prints secret values.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import random
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

VALID_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
VALID_POSTGRES_PROVIDERS = frozenset({"local", "neon"})
VALID_QDRANT_PROVIDERS = frozenset({"local", "cloud"})
VALID_NEON_SSLMODES = frozenset({"require", "verify-ca", "verify-full"})
INSECURE_MARKERS = (
    "changeme",
    "change-me",
    "change_me",
    "dev-secret",
    "dev_secret",
    "insecure",
    "placeholder",
)


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse a dotenv file into an ordered dictionary without shell expansion."""
    values: dict[str, str] = {}
    with path.open("r", encoding="utf-8") as fh:
        for raw_line in fh:
            line = raw_line.rstrip("\r\n")
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            if not VALID_ENV_KEY_RE.fullmatch(key):
                continue
            if len(val) >= 2 and (
                (val.startswith('"') and val.endswith('"'))
                or (val.startswith("'") and val.endswith("'"))
            ):
                val = val[1:-1]
            values[key] = val
    return values


def get_postgres_provider(base_env: dict[str, str]) -> str:
    """Return normalized POSTGRES_PROVIDER ('local' or 'neon'), defaulting to 'local'."""
    raw = base_env.get("POSTGRES_PROVIDER")
    if raw is None or not raw.strip():
        return "local"
    normalized = raw.strip().lower()
    if normalized not in VALID_POSTGRES_PROVIDERS:
        raise ValueError(
            f"Invalid POSTGRES_PROVIDER '{raw}': must be 'local' or 'neon'."
        )
    return normalized


def get_qdrant_provider(base_env: dict[str, str]) -> str:
    """Return normalized QDRANT_PROVIDER ('local' or 'cloud'), defaulting to 'local'."""
    raw = base_env.get("QDRANT_PROVIDER")
    if raw is None or not raw.strip():
        return "local"
    normalized = raw.strip().lower()
    if normalized not in VALID_QDRANT_PROVIDERS:
        raise ValueError(
            f"Invalid QDRANT_PROVIDER '{raw}': must be 'local' or 'cloud'."
        )
    return normalized


def _eval_when_expr(expr: str, rule: str, base_env: dict[str, str]) -> bool:
    if "=" not in expr:
        raise ValueError(f"Invalid conditional rule: {rule}")
    key, expected = expr.split("=", 1)
    key_name = key.strip()
    expected_norm = expected.strip().lower()
    if key_name == "POSTGRES_PROVIDER":
        if expected_norm not in VALID_POSTGRES_PROVIDERS:
            raise ValueError(f"Invalid POSTGRES_PROVIDER in rule: {rule}")
        actual = get_postgres_provider(base_env)
    elif key_name == "QDRANT_PROVIDER":
        if expected_norm not in VALID_QDRANT_PROVIDERS:
            raise ValueError(f"Invalid QDRANT_PROVIDER in rule: {rule}")
        actual = get_qdrant_provider(base_env)
    else:
        actual = base_env.get(key_name, "").strip().lower()
    return actual == expected_norm


def evaluate_required(rule: str, base_env: dict[str, str]) -> bool:
    """Evaluate a secret mapping requiredness rule against base configuration."""
    normalized = (rule or "optional").strip()
    if normalized == "always":
        return True
    if normalized == "optional":
        return False
    if normalized.startswith("when:"):
        return _eval_when_expr(normalized[len("when:") :], rule, base_env)
    if normalized.startswith("when_any:"):
        raw_exprs = normalized[len("when_any:") :]
        exprs = [part.strip() for part in raw_exprs.split(",") if part.strip()]
        if not exprs:
            raise ValueError(f"Invalid conditional rule: {rule}")
        return any(_eval_when_expr(expr, rule, base_env) for expr in exprs)
    if normalized.startswith("when_nonempty:"):
        key = normalized[len("when_nonempty:") :].strip()
        return bool(base_env.get(key, "").strip())
    raise ValueError(f"Unsupported requiredness rule: {rule}")


def decode_secret_bundle(bundle: Any, env_key: str, secret_name: str) -> str:
    """Strictly decode an OCI Base64 secret bundle payload without exposing values."""
    bundle_content = getattr(bundle, "secret_bundle_content", None)
    if bundle_content is None:
        raise ValueError(
            f"OCI secret '{secret_name}' (for {env_key}) returned empty bundle content."
        )

    content_type = getattr(bundle_content, "content_type", "BASE64")
    if content_type and str(content_type).upper() != "BASE64":
        raise ValueError(
            f"OCI secret '{secret_name}' (for {env_key}) has unsupported content_type '{content_type}'."
        )

    raw_b64 = getattr(bundle_content, "content", None)
    if not isinstance(raw_b64, str) or not raw_b64.strip():
        raise ValueError(
            f"OCI secret '{secret_name}' (for {env_key}) has empty Base64 payload."
        )

    try:
        decoded_bytes = base64.b64decode(raw_b64.strip(), validate=True)
        decoded_text = decoded_bytes.decode("utf-8")
    except Exception as exc:
        raise ValueError(
            f"Failed to Base64/UTF-8 decode OCI secret '{secret_name}' (for {env_key}): {exc.__class__.__name__}"
        ) from exc

    # Strip trailing line endings commonly added by terminal input, then reject embedded newlines.
    cleaned = decoded_text.rstrip("\r\n")
    if "\n" in cleaned or "\r" in cleaned:
        raise ValueError(
            f"OCI secret '{secret_name}' (for {env_key}) contains embedded newline characters."
        )
    if not cleaned.strip():
        raise ValueError(
            f"OCI secret '{secret_name}' (for {env_key}) decoded to an empty value."
        )
    return cleaned


def validate_secret_value(env_key: str, value: str, secret_name: str) -> None:
    """Validate format/strength invariants on critical secrets without printing values."""
    lowered = value.strip().lower()
    if any(marker in lowered for marker in INSECURE_MARKERS):
        raise ValueError(
            f"OCI secret '{secret_name}' (for {env_key}) contains an insecure placeholder marker."
        )
    if env_key == "JWT_SECRET" and len(value.strip()) < 32:
        raise ValueError(
            f"OCI secret '{secret_name}' (for JWT_SECRET) must be at least 32 characters."
        )
    if env_key == "OWNER_PASSWORD_HASH":
        stripped = value.strip()
        if not stripped.startswith("$argon2id$") or any(ch.isspace() for ch in stripped):
            raise ValueError(
                f"OCI secret '{secret_name}' (for OWNER_PASSWORD_HASH) must be a valid $argon2id$ hash."
            )


def build_oci_clients(
    oci_module: Any,
    region: str | None,
    timeout_s: float,
    max_attempts: int,
) -> Any:
    """Initialize Instance Principal signer and SecretsClient with bounded retries."""
    retry_strategy = oci_module.retry.RetryStrategyBuilder(
        max_attempts_check=True,
        max_attempts=max_attempts,
        total_elapsed_time_check=True,
        total_elapsed_time_seconds=max(15, int(timeout_s * max_attempts)),
        retry_max_wait_between_calls_seconds=5,
        retry_base_sleep_time_seconds=1,
        service_error_check=True,
        service_error_retry_on_any_5xx=True,
        service_error_retry_config={429: []},
    ).get_retry_strategy()

    last_exc: Exception | None = None
    signer = None
    for attempt in range(1, max_attempts + 1):
        try:
            signer = oci_module.auth.signers.InstancePrincipalsSecurityTokenSigner()
            break
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt >= max_attempts:
                break
            delay = min(4.0, (0.5 * (2 ** (attempt - 1))) + random.uniform(0.0, 0.3))
            time.sleep(delay)

    if signer is None:
        raise RuntimeError(
            f"Failed to initialize OCI Instance Principal signer after {max_attempts} attempt(s): "
            f"{last_exc.__class__.__name__ if last_exc else 'UnknownError'}"
        )

    config: dict[str, Any] = {}
    if region:
        config["region"] = region

    return oci_module.secrets.SecretsClient(
        config=config,
        signer=signer,
        timeout=(5.0, timeout_s),
        retry_strategy=retry_strategy,
    )


def fetch_secret_by_name(
    secrets_client: Any,
    oci_module: Any,
    vault_id: str,
    secret_name: str,
    env_key: str,
    required: bool,
    version_number: int | None = None,
) -> tuple[str, int] | None:
    """Fetch and decode a single secret from OCI Vault by name."""
    try:
        kwargs = {"secret_name": secret_name, "vault_id": vault_id}
        if version_number is not None:
            kwargs["version_number"] = version_number
        response = secrets_client.get_secret_bundle_by_name(**kwargs)
    except oci_module.exceptions.ServiceError as exc:
        if exc.status == 404 and not required:
            return None
        raise RuntimeError(
            f"OCI Vault error fetching '{secret_name}' (for {env_key}): "
            f"status={exc.status} code={exc.code}"
        ) from exc
    except Exception as exc:
        raise RuntimeError(
            f"OCI Vault transport error fetching '{secret_name}' (for {env_key}): "
            f"{exc.__class__.__name__}"
        ) from exc

    value = decode_secret_bundle(response.data, env_key, secret_name)
    validate_secret_value(env_key, value, secret_name)
    actual_version = getattr(response.data, "version_number", None)
    if not isinstance(actual_version, int) or isinstance(actual_version, bool) or actual_version < 1:
        raise ValueError(f"OCI secret '{secret_name}' (for {env_key}) has no valid version number.")
    if version_number is not None and actual_version != version_number:
        raise ValueError(f"OCI secret '{secret_name}' (for {env_key}) returned a different version.")
    return value, actual_version


def load_pin_versions(path: Path) -> dict[str, dict[str, Any]]:
    """Read a complete, non-secret version record used to pin a deployment."""
    with path.open("r", encoding="utf-8") as fh:
        pins = json.load(fh)
    if not isinstance(pins, dict):
        raise ValueError("Pinned version record must be a JSON object.")
    for key, entry in pins.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("secret_name"), str):
            raise ValueError(f"Invalid pinned secret entry for {key}.")
        number = entry.get("version_number")
        if not isinstance(number, int) or isinstance(number, bool) or number < 1:
            raise ValueError(f"Invalid pinned version number for {key}.")
    return pins


def write_version_record(path: Path, versions: dict[str, dict[str, Any]]) -> None:
    """Atomically write metadata without storing secret values."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(path.name + f".{os.getpid()}.tmp")
    fd = os.open(str(temp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(versions, fh, sort_keys=True)
            fh.write("\n")
        os.replace(str(temp_path), str(path))
    finally:
        if temp_path.exists():
            temp_path.unlink()


def _resolve_neon_sslmode(base_env: dict[str, str], spec: dict[str, Any]) -> str:
    """Resolve and strictly enforce TLS sslmode when POSTGRES_PROVIDER=neon."""
    if "POSTGRES_SSLMODE" in base_env:
        raw_sslmode = base_env["POSTGRES_SSLMODE"].strip()
    else:
        raw_sslmode = str(spec.get("sslmode_default", "verify-full")).strip()
    normalized = raw_sslmode.lower()
    if normalized not in VALID_NEON_SSLMODES:
        raise ValueError(
            f"Insecure or empty POSTGRES_SSLMODE '{raw_sslmode}' is not allowed when "
            "POSTGRES_PROVIDER=neon (must be 'verify-full', 'verify-ca', or 'require')."
        )
    return normalized


def build_derived_values(
    mapping: dict[str, Any],
    base_env: dict[str, str],
    fetched_secrets: dict[str, str],
    target: str | None = None,
) -> dict[str, dict[str, str]]:
    """Build derived runtime values per target from base config + fetched secrets."""
    provider = get_postgres_provider(base_env)
    derived_out: dict[str, dict[str, str]] = {}
    for env_key, spec in (mapping.get("derived") or {}).items():
        if spec.get("type") != "postgres_url":
            continue

        all_targets = list(spec.get("targets") or [])
        active_targets = [t for t in all_targets if target is None or t == target]
        if not active_targets:
            continue

        app_user = base_env.get("POSTGRES_USER", "wikime").strip() or "wikime"
        pg_db = base_env.get("POSTGRES_DB", "wikime").strip() or "wikime"
        pg_port = base_env.get("POSTGRES_PORT", "").strip() or str(spec.get("port_default", 5432))

        if provider == "local":
            pw_key = str(spec.get("password_key") or "POSTGRES_PASSWORD")
            pg_password = fetched_secrets.get(pw_key)
            if not pg_password:
                raise RuntimeError(
                    f"Cannot derive {env_key}: {pw_key} was not fetched."
                )
            host_default = str(spec.get("host_default", "wikime-postgres"))
            pg_host = base_env.get("POSTGRES_HOST", host_default).strip() or host_default
            raw_sslmode = base_env.get("POSTGRES_SSLMODE", "").strip()
            ssl_query = (
                f"?sslmode={quote_plus(raw_sslmode)}"
                if raw_sslmode and raw_sslmode.lower() != "disable"
                else ""
            )
            dsn = (
                f"postgresql://{quote_plus(app_user)}:{quote_plus(pg_password)}"
                f"@{pg_host}:{pg_port}/{pg_db}{ssl_query}"
            )
            derived_out[env_key] = {t: dsn for t in active_targets}
        else:
            pg_host = base_env.get("POSTGRES_HOST", "").strip()
            if not pg_host:
                raise RuntimeError(
                    f"Cannot derive {env_key} for POSTGRES_PROVIDER=neon: POSTGRES_HOST is required."
                )
            sslmode = _resolve_neon_sslmode(base_env, spec)
            app_pw_key = str(spec.get("app_password_key") or "NEON_APP_PASSWORD")
            migrate_pw_key = str(spec.get("migrate_password_key") or "NEON_MIGRATE_PASSWORD")
            migrate_user = base_env.get("POSTGRES_MIGRATE_USER", "").strip() or app_user

            per_target: dict[str, str] = {}
            for t in active_targets:
                if t == "migrate":
                    t_user = migrate_user
                    t_pw_key = migrate_pw_key
                else:
                    t_user = app_user
                    t_pw_key = app_pw_key
                t_pw = fetched_secrets.get(t_pw_key)
                if not t_pw:
                    raise RuntimeError(
                        f"Cannot derive {env_key} for target '{t}': {t_pw_key} was not fetched."
                    )
                per_target[t] = (
                    f"postgresql://{quote_plus(t_user)}:{quote_plus(t_pw)}"
                    f"@{pg_host}:{pg_port}/{pg_db}?sslmode={quote_plus(sslmode)}"
                )
            derived_out[env_key] = per_target

    return derived_out


def write_secure_env_file(path: Path, env_map: dict[str, str]) -> None:
    """Write an env file with mode 0600 from creation without printing values."""
    lines = [f"{key}={val}" for key, val in env_map.items()]
    content = "\n".join(lines) + "\n"
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def build_target_envs(
    mapping: dict[str, Any],
    base_env: dict[str, str],
    fetched_secrets: dict[str, str],
    derived_values: dict[str, Any],
) -> dict[str, dict[str, str]]:
    """Construct least-privilege environment dictionaries per container target."""
    provider = get_postgres_provider(base_env)
    qdrant_provider = get_qdrant_provider(base_env)
    secret_keys = set(mapping.get("secret_keys") or [])
    secret_specs = mapping.get("secrets") or {}
    secret_keys.update(secret_specs.keys())
    secret_keys.update((mapping.get("derived") or {}).keys())

    non_secret_base = {
        k: v for k, v in base_env.items() if k not in secret_keys
    }

    web_allowed = set(mapping.get("web_allowed_keys") or ["PORT", "NODE_ENV", "PUBLIC_WEB_URL"])
    web_env = {k: v for k, v in non_secret_base.items() if k in web_allowed}

    migrate_allowed = {
        "POSTGRES_DB",
        "POSTGRES_USER",
        "POSTGRES_MIGRATE_USER",
        "POSTGRES_HOST",
        "POSTGRES_PORT",
        "POSTGRES_SSLMODE",
        "POSTGRES_PROVIDER",
        "OWNER_EMAIL",
        "OWNER_DISPLAY_NAME",
        "DEFAULT_ORG_NAME",
        "DEFAULT_WORKSPACE_NAME",
        "MAX_RETRIES",
        "RETRY_DELAY_SECONDS",
        "QDRANT_URL",
        "QDRANT_COLLECTION_NAME",
        "EMBEDDING_DIMENSION",
        "QDRANT_ENABLED",
        "QDRANT_PROVIDER",
    }
    migrate_env = {k: v for k, v in non_secret_base.items() if k in migrate_allowed}

    postgres_allowed = {"POSTGRES_DB", "POSTGRES_USER"}
    postgres_env = {k: v for k, v in non_secret_base.items() if k in postgres_allowed}

    qdrant_env: dict[str, str] = {}

    # The email outbox worker never serves OAuth flows or AI/RAG pipelines; omit
    # OAuth and AI/Qdrant settings so worker.env stays strictly least-privilege.
    worker_excluded = {
        "GOOGLE_OAUTH_ENABLED",
        "GOOGLE_CLIENT_ID",
        "GOOGLE_REDIRECT_URI",
        "GITHUB_OAUTH_ENABLED",
        "GITHUB_CLIENT_ID",
        "GITHUB_REDIRECT_URI",
        "AI_ENABLED",
        "QDRANT_ENABLED",
        "QDRANT_PROVIDER",
        "KNOWLEDGE_RAG_ENABLED",
        "AI_HOST_PORT",
        "AI_SERVICE_URL",
        "QDRANT_URL",
        "QDRANT_COLLECTION_NAME",
        "EMBEDDING_DIMENSION",
        "UPLOADS_DIR",
        "UPLOAD_STORAGE_ROOT",
        "RESEND_WEBHOOK_ENABLED",
        "NVIDIA_BASE_URL",
        "NVIDIA_API_BASE_URL",
        "NVIDIA_RERANK_URL",
        "NVIDIA_ASR_URL",
        "STRUCTURE_MODEL",
        "CONFLICT_MODEL",
        "ANSWER_MODEL",
        "EVERYDAY_MODEL",
        "REASONING_MODEL",
        "INTENT_CLASSIFIER_MODEL",
        "KNOWLEDGE_WORKER_IDLE_POLL_SECONDS",
        "EMBEDDING_PROVIDER",
        "RERANK_PROVIDER",
        "EMBEDDING_MODEL",
        "RERANK_MODEL",
        "RERANK_RELEVANCE_THRESHOLD",
        "RERANK_SCORE_FORMAT",
        "EMBEDDING_API_BASE_URL",
        "EMBEDDING_MODEL_VERSION",
        "EMBEDDING_QUERY_INSTRUCTION",
        "EMBEDDING_REQUEST_TIMEOUT_SECONDS",
        "EMBEDDING_MAX_BATCH_SIZE",
        "RERANK_API_BASE_URL",
        "RERANK_MODEL_VERSION",
        "RERANK_QUERY_INSTRUCTION",
        "RERANK_REQUEST_TIMEOUT_SECONDS",
        "RERANK_SCORING_METHOD",
        "RERANK_THRESHOLD_VERSION",
        "RERANK_PREWARM_ENABLED",
        "RERANK_PREWARM_TIMEOUT_SECONDS",
        "MAX_RERANK_CANDIDATES",
        "AI_REQUEST_TIMEOUT_SECONDS",
        "AI_STREAM_TIMEOUT_SECONDS",
        "CLOUDFLARE_API_BASE_URL",
        "CLOUDFLARE_ACCOUNT_ID",
        "ASR_MODEL",
    }
    worker_env = {k: v for k, v in non_secret_base.items() if k not in worker_excluded}

    # AI & knowledge worker never serve OAuth, Resend email, or auth outbox flows.
    ai_excluded = {
        "GOOGLE_OAUTH_ENABLED",
        "GOOGLE_CLIENT_ID",
        "GOOGLE_REDIRECT_URI",
        "GITHUB_OAUTH_ENABLED",
        "GITHUB_CLIENT_ID",
        "GITHUB_REDIRECT_URI",
        "RESEND_ENABLED",
        "RESEND_WEBHOOK_ENABLED",
        "RESEND_FROM_EMAIL",
        "RESEND_WELCOME_FROM_EMAIL",
        "OUTBOX_WORKER_POLL_SECONDS",
        "OUTBOX_WORKER_BATCH_SIZE",
        "OUTBOX_WORKER_LEASE_SECONDS",
        "OUTBOX_MAX_ATTEMPTS",
        "OWNER_EMAIL",
        "COOKIE_SECURE",
        "CORS_ALLOWED_ORIGINS",
    }
    ai_base = {k: v for k, v in non_secret_base.items() if k not in ai_excluded}

    target_envs: dict[str, dict[str, str]] = {
        "backend": dict(non_secret_base),
        "worker": worker_env,
        "migrate": migrate_env,
        "web": web_env,
        "ai": dict(ai_base),
        "knowledge_worker": dict(ai_base),
    }
    if provider == "local":
        target_envs["postgres"] = postgres_env
    if qdrant_provider == "local":
        target_envs["qdrant"] = qdrant_env

    for env_key, val in fetched_secrets.items():
        for target in secret_specs.get(env_key, {}).get("targets", []):
            if target in target_envs:
                target_envs[target][env_key] = val
                if target == "qdrant" and env_key == "QDRANT_API_KEY":
                    target_envs[target]["QDRANT__SERVICE__API_KEY"] = val

    for env_key, derived_entry in derived_values.items():
        if isinstance(derived_entry, dict):
            for target, val in derived_entry.items():
                if target in target_envs:
                    target_envs[target][env_key] = val
        else:
            val, targets = derived_entry
            for target in targets:
                if target in target_envs:
                    target_envs[target][env_key] = val

    return target_envs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fetch WikiMe secrets from OCI Vault via Instance Principal."
    )
    parser.add_argument("--base-env", required=True, type=Path, help="Non-secret prod.env path")
    parser.add_argument("--map", required=True, type=Path, help="OCI secret mapping JSON path")
    parser.add_argument("--vault-env", type=Path, default=None, help="Optional oci-vault.env path")
    parser.add_argument("--write-dir", type=Path, default=None, help="Directory for scoped 0600 env files")
    parser.add_argument("--check-only", action="store_true", help="Verify vault secrets without writing files")
    parser.add_argument("--target", choices=("backend", "worker", "migrate", "web", "postgres", "ai", "knowledge_worker", "qdrant"),
                        help="Fetch only secrets needed by this container target")
    parser.add_argument("--versions-file", type=Path,
                        help="Write a non-secret JSON record of fetched OCI versions")
    parser.add_argument("--pin-versions", type=Path,
                        help="Fetch exactly the versions in this JSON record")
    parser.add_argument("--allow-unpinned-new", action="store_true",
                        help="Allow newly enabled conditional secrets missing from --pin-versions")
    parser.add_argument("--timeout", type=float, default=10.0, help="OCI SDK HTTP read timeout (seconds)")
    parser.add_argument("--max-attempts", type=int, default=3, help="Bounded OCI API retry attempts")
    args = parser.parse_args(argv)

    if not args.check_only and args.write_dir is None:
        parser.error("Either --write-dir or --check-only must be specified.")

    try:
        pinned_versions = load_pin_versions(args.pin_versions) if args.pin_versions else None
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"ERROR: Invalid pinned version record: {exc.__class__.__name__}", file=sys.stderr)
        return 1

    if not args.base_env.is_file():
        print(f"ERROR: Base env file not found: {args.base_env}", file=sys.stderr)
        return 1
    if not args.map.is_file():
        print(f"ERROR: Mapping file not found: {args.map}", file=sys.stderr)
        return 1

    base_env = parse_env_file(args.base_env)
    try:
        postgres_provider = get_postgres_provider(base_env)
        qdrant_provider = get_qdrant_provider(base_env)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if postgres_provider == "neon" and args.target == "postgres":
        print(
            "ERROR: --target postgres is not supported when POSTGRES_PROVIDER=neon.",
            file=sys.stderr,
        )
        return 1
    if qdrant_provider == "cloud" and args.target == "qdrant":
        print(
            "ERROR: --target qdrant is not supported when QDRANT_PROVIDER=cloud.",
            file=sys.stderr,
        )
        return 1

    with args.map.open("r", encoding="utf-8") as fh:
        mapping = json.load(fh)

    vault_cfg: dict[str, str] = {}
    if args.vault_env is not None and args.vault_env.is_file():
        vault_cfg = parse_env_file(args.vault_env)

    vault_id_env = mapping.get("vault_id_env", "OCI_VAULT_OCID")
    region_env = mapping.get("region_env", "OCI_REGION")
    vault_id = os.environ.get(vault_id_env) or vault_cfg.get(vault_id_env, "")
    region = os.environ.get(region_env) or vault_cfg.get(region_env, "")

    if not vault_id.strip():
        print(f"ERROR: Missing required {vault_id_env}.", file=sys.stderr)
        return 1

    try:
        import oci  # type: ignore[import-not-found]
    except ImportError as exc:
        print(
            f"ERROR: OCI Python SDK ('oci') is not installed on host: {exc}",
            file=sys.stderr,
        )
        return 1

    try:
        secrets_client = build_oci_clients(
            oci,
            region=region.strip() or None,
            timeout_s=args.timeout,
            max_attempts=args.max_attempts,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    fetched_secrets: dict[str, str] = {}
    fetched_versions: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    needed_for_derived: set[str] = set()
    if args.target:
        for d_spec in (mapping.get("derived") or {}).values():
            if (
                isinstance(d_spec, dict)
                and d_spec.get("type") == "postgres_url"
                and args.target in (d_spec.get("targets") or [])
            ):
                if postgres_provider == "neon":
                    if args.target == "migrate":
                        needed_for_derived.add(
                            str(d_spec.get("migrate_password_key") or "NEON_MIGRATE_PASSWORD")
                        )
                    else:
                        needed_for_derived.add(
                            str(d_spec.get("app_password_key") or "NEON_APP_PASSWORD")
                        )
                else:
                    needed_for_derived.add(
                        str(d_spec.get("password_key") or "POSTGRES_PASSWORD")
                    )

    for env_key, spec in (mapping.get("secrets") or {}).items():
        if (
            args.target
            and args.target not in (spec.get("targets") or [])
            and env_key not in needed_for_derived
        ):
            continue
        secret_name = str(spec.get("secret_name") or "").strip()
        if not secret_name:
            errors.append(f"Mapping entry for {env_key} is missing secret_name")
            continue

        required_rule = str(spec.get("required", "optional")).strip()
        try:
            is_required = evaluate_required(required_rule, base_env)
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))
            continue

        if not is_required:
            if args.check_only:
                print(f"SKIPPED {env_key} <- {secret_name} (not required by current flags)")
            continue

        pinned_number = None
        if pinned_versions is not None:
            entry = pinned_versions.get(env_key)
            if entry is not None:
                if entry["secret_name"] != secret_name:
                    errors.append(f"Missing or mismatched pinned version for {env_key}.")
                    continue
                pinned_number = entry["version_number"]
            elif not (
                args.allow_unpinned_new
                and (required_rule.startswith("when:") or required_rule.startswith("when_nonempty:"))
            ):
                errors.append(f"Missing or mismatched pinned version for {env_key}.")
                continue

        try:
            result = fetch_secret_by_name(
                secrets_client,
                oci,
                vault_id=vault_id.strip(),
                secret_name=secret_name,
                env_key=env_key,
                required=True,
                version_number=pinned_number,
            )
            if result is None:
                errors.append(f"MISSING {env_key} <- {secret_name}")
            else:
                val, version = result
                fetched_secrets[env_key] = val
                fetched_versions[env_key] = {"secret_name": secret_name, "version_number": version}
                if args.check_only:
                    print(f"OK {env_key} <- {secret_name}")
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))
            if args.check_only:
                print(f"FAIL {env_key} <- {secret_name}: {exc}")

    if errors:
        for msg in errors:
            print(f"ERROR: {msg}", file=sys.stderr)
        return 1

    try:
        derived_values = (
            {}
            if args.target in ("postgres", "web", "qdrant")
            else build_derived_values(mapping, base_env, fetched_secrets, target=args.target)
        )
        target_envs = build_target_envs(mapping, base_env, fetched_secrets, derived_values)
        if args.target:
            target_envs = {args.target: target_envs[args.target]}
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.check_only:
        if args.versions_file:
            write_version_record(args.versions_file, fetched_versions)
        print(
            f"VERIFIED {len(fetched_secrets)} mandatory secret(s) and "
            f"{len(derived_values)} derived variable(s) from OCI Vault."
        )
        return 0

    assert args.write_dir is not None
    args.write_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(str(args.write_dir), 0o700)

    for target_name, env_map in target_envs.items():
        write_secure_env_file(args.write_dir / f"{target_name}.env", env_map)

    if args.versions_file:
        write_version_record(args.versions_file, fetched_versions)

    print(
        f"Fetched {len(fetched_secrets)} secret(s) from OCI Vault and wrote "
        f"{len(target_envs)} scoped env file(s)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
