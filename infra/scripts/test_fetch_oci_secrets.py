#!/usr/bin/env python3
"""Unit tests for infra/scripts/fetch-oci-secrets.py (stdlib unittest, Python 3.9+)."""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import os
import stat
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPT_PATH = Path(__file__).resolve().parent / "fetch-oci-secrets.py"
MAP_PATH = Path(__file__).resolve().parent.parent / "config" / "oci-secrets.json"

spec = importlib.util.spec_from_file_location("fetch_oci_secrets", SCRIPT_PATH)
assert spec is not None and spec.loader is not None
fetcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fetcher)


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


class FakeServiceError(Exception):
    def __init__(self, status: int, code: str, message: str = "err") -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _make_fake_oci(secret_map: dict[str, str], *, signer_failures: int = 0):
    calls = {"signer": 0, "gets": []}

    class FakeRetryBuilder:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def get_retry_strategy(self):
            return {"retry": self.kwargs}

    class FakeSigner:
        def __init__(self):
            calls["signer"] += 1
            if calls["signer"] <= signer_failures:
                raise RuntimeError("transient IMDS failure")

    class FakeBundleContent:
        def __init__(self, b64_val: str, content_type: str = "BASE64"):
            self.content = b64_val
            self.content_type = content_type

    class FakeBundle:
        def __init__(self, b64_val: str, content_type: str = "BASE64", version_number: int = 1):
            self.secret_bundle_content = FakeBundleContent(b64_val, content_type)
            self.version_number = version_number

    class FakeResponse:
        def __init__(self, data):
            self.data = data
            self.status = 200

    class FakeSecretsClient:
        def __init__(self, config, signer, timeout=None, retry_strategy=None):
            self.timeout = timeout
            self.retry_strategy = retry_strategy

        def get_secret_bundle_by_name(self, secret_name: str, vault_id: str, version_number=None):
            calls["gets"].append((secret_name, vault_id))
            if secret_name not in secret_map:
                raise FakeServiceError(404, "NotAuthorizedOrNotFound")
            if version_number is not None and version_number != 1:
                raise FakeServiceError(404, "NotAuthorizedOrNotFound")
            return FakeResponse(FakeBundle(secret_map[secret_name]))

    fake_oci = types.SimpleNamespace(
        retry=types.SimpleNamespace(RetryStrategyBuilder=FakeRetryBuilder),
        auth=types.SimpleNamespace(
            signers=types.SimpleNamespace(InstancePrincipalsSecurityTokenSigner=FakeSigner)
        ),
        secrets=types.SimpleNamespace(SecretsClient=FakeSecretsClient),
        exceptions=types.SimpleNamespace(ServiceError=FakeServiceError),
    )
    return fake_oci, calls


class FetchOciSecretsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp_dir.name)
        self.base_env = self.root / "prod.env"
        self.vault_env = self.root / "oci-vault.env"
        self.out_dir = self.root / "out"

        self.base_env.write_text(
            "\n".join(
                [
                    "POSTGRES_DB=wikime",
                    "POSTGRES_USER=wikime",
                    "PUBLIC_WEB_URL=https://wikime.dev",
                    "RESEND_ENABLED=true",
                    "RESEND_FROM_EMAIL=WikiMe <no-reply@wikime.dev>",
                    "GOOGLE_OAUTH_ENABLED=false",
                    "GITHUB_OAUTH_ENABLED=false",
                    "OWNER_EMAIL=owner@wikime.dev",
                    "DOMAIN=wikime.dev",
                    "WEB_HOST_PORT=3001",
                    "BACKEND_HOST_PORT=8100",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        self.vault_env.write_text(
            "OCI_VAULT_ENABLED=true\n"
            "OCI_VAULT_OCID=ocid1.vault.oc1.ap-mumbai-1.testvault\n"
            "OCI_REGION=ap-mumbai-1\n",
            encoding="utf-8",
        )

        self.valid_secrets = {
            "alpha-home-01-wikime-postgres-password": _b64("p@ss/w:ord+123\n"),
            "alpha-home-01-wikime-jwt-secret": _b64("a" * 48),
            "alpha-home-01-wikime-owner-password-hash": _b64(
                "$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$aGFzaA"
            ),
            "alpha-home-01-wikime-resend-api-key": _b64("re_test_key_value_999"),
        }

    def _write_local_map(self, *, include_ai: bool = False) -> Path:
        secrets_cfg: dict[str, object] = {
            "POSTGRES_PASSWORD": {
                "secret_name": "alpha-home-01-wikime-postgres-password",
                "required": "always",
                "targets": ["migrate", "backend", "worker", "postgres"],
            },
            "JWT_SECRET": {
                "secret_name": "alpha-home-01-wikime-jwt-secret",
                "required": "always",
                "targets": ["backend", "worker"],
            },
            "OWNER_PASSWORD_HASH": {
                "secret_name": "alpha-home-01-wikime-owner-password-hash",
                "required": "when_nonempty:OWNER_EMAIL",
                "targets": ["migrate"],
            },
            "RESEND_API_KEY": {
                "secret_name": "alpha-home-01-wikime-resend-api-key",
                "required": "when:RESEND_ENABLED=true",
                "targets": ["backend", "worker"],
            },
            "GOOGLE_CLIENT_SECRET": {
                "secret_name": "alpha-home-01-wikime-google-client-secret",
                "required": "when:GOOGLE_OAUTH_ENABLED=true",
                "targets": ["backend"],
            },
        }
        secret_keys = [
            "POSTGRES_PASSWORD",
            "POSTGRES_URL",
            "JWT_SECRET",
            "OWNER_PASSWORD_HASH",
            "RESEND_API_KEY",
            "GOOGLE_CLIENT_SECRET",
        ]
        if include_ai:
            secrets_cfg["NVIDIA_API_KEY"] = {
                "secret_name": "alpha-home-01-wikime-nvidia-api-key",
                "required": "when:AI_ENABLED=true",
                "targets": ["ai", "knowledge_worker"],
            }
            secrets_cfg["AI_INTERNAL_TOKEN"] = {
                "secret_name": "alpha-home-01-wikime-ai-internal-token",
                "required": "when:AI_ENABLED=true",
                "targets": ["backend", "ai"],
            }
            secrets_cfg["QDRANT_API_KEY"] = {
                "secret_name": "alpha-home-01-wikime-qdrant-api-key",
                "required": "when:QDRANT_ENABLED=true",
                "targets": ["qdrant", "ai", "knowledge_worker", "migrate"],
            }
            secret_keys.extend(["NVIDIA_API_KEY", "AI_INTERNAL_TOKEN", "QDRANT_API_KEY"])

        local_map = {
            "schema_version": 1,
            "vault_id_env": "OCI_VAULT_OCID",
            "region_env": "OCI_REGION",
            "secrets": secrets_cfg,
            "derived": {
                "POSTGRES_URL": {
                    "type": "postgres_url",
                    "host_default": "wikime-postgres",
                    "port_default": 5432,
                    "targets": ["migrate", "backend", "worker", "ai", "knowledge_worker"],
                }
            },
            "secret_keys": secret_keys,
            "web_allowed_keys": [
                "PORT",
                "NODE_ENV",
                "PUBLIC_WEB_URL",
                "BACKEND_INTERNAL_URL",
                "DOMAIN",
                "WEB_HOST_PORT",
            ],
        }
        map_file = self.root / ("oci-secrets-local-ai.json" if include_ai else "oci-secrets-local.json")
        map_file.write_text(json.dumps(local_map), encoding="utf-8")
        return map_file

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_write_scoped_envs_and_zero_secret_leakage(self) -> None:
        local_map = self._write_local_map()
        fake_oci, calls = _make_fake_oci(self.valid_secrets, signer_failures=1)
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()

        with mock.patch.dict(sys.modules, {"oci": fake_oci}), mock.patch.object(
            fetcher.time, "sleep", return_value=None
        ):
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                rc = fetcher.main(
                    [
                        "--base-env",
                        str(self.base_env),
                        "--map",
                        str(local_map),
                        "--vault-env",
                        str(self.vault_env),
                        "--write-dir",
                        str(self.out_dir),
                    ]
                )

        self.assertEqual(rc, 0, stderr_buf.getvalue())
        self.assertEqual(calls["signer"], 2)  # retried once after transient failure

        out_text = stdout_buf.getvalue() + stderr_buf.getvalue()
        for sensitive in ("p@ss/w:ord+123", "a" * 48, "re_test_key_value_999", "$argon2id$"):
            self.assertNotIn(sensitive, out_text)

        backend_env = fetcher.parse_env_file(self.out_dir / "backend.env")
        worker_env = fetcher.parse_env_file(self.out_dir / "worker.env")
        migrate_env = fetcher.parse_env_file(self.out_dir / "migrate.env")
        web_env = fetcher.parse_env_file(self.out_dir / "web.env")

        # Verify file permissions are 0600
        for name in ("backend.env", "worker.env", "migrate.env", "web.env"):
            mode = stat.S_IMODE(os.stat(self.out_dir / name).st_mode)
            self.assertEqual(mode, 0o600, name)

        # Verify URL-encoded password inside derived POSTGRES_URL and trailing newline stripped
        expected_dsn = "postgresql://wikime:p%40ss%2Fw%3Aord%2B123@wikime-postgres:5432/wikime"
        self.assertEqual(backend_env["POSTGRES_URL"], expected_dsn)
        self.assertEqual(worker_env["POSTGRES_URL"], expected_dsn)
        self.assertEqual(migrate_env["POSTGRES_URL"], expected_dsn)
        self.assertEqual(backend_env["JWT_SECRET"], "a" * 48)
        self.assertEqual(backend_env["RESEND_API_KEY"], "re_test_key_value_999")
        self.assertEqual(worker_env["RESEND_API_KEY"], "re_test_key_value_999")
        self.assertNotIn("OWNER_PASSWORD_HASH", backend_env)
        self.assertNotIn("OWNER_PASSWORD_HASH", worker_env)

        # Migrate gets DB + owner seed only
        self.assertIn("OWNER_PASSWORD_HASH", migrate_env)
        self.assertNotIn("JWT_SECRET", migrate_env)
        self.assertNotIn("RESEND_API_KEY", migrate_env)

        # Web receives ZERO secrets
        self.assertEqual(web_env["PUBLIC_WEB_URL"], "https://wikime.dev")
        for forbidden in (
            "POSTGRES_URL",
            "POSTGRES_PASSWORD",
            "JWT_SECRET",
            "RESEND_API_KEY",
            "OWNER_PASSWORD_HASH",
        ):
            self.assertNotIn(forbidden, web_env)

    def test_missing_mandatory_secret_fails_before_writing_files(self) -> None:
        local_map = self._write_local_map()
        incomplete = dict(self.valid_secrets)
        incomplete.pop("alpha-home-01-wikime-resend-api-key")
        fake_oci, _ = _make_fake_oci(incomplete)
        stderr_buf = io.StringIO()

        with mock.patch.dict(sys.modules, {"oci": fake_oci}):
            with redirect_stderr(stderr_buf):
                rc = fetcher.main(
                    [
                        "--base-env",
                        str(self.base_env),
                        "--map",
                        str(local_map),
                        "--vault-env",
                        str(self.vault_env),
                        "--write-dir",
                        str(self.out_dir),
                    ]
                )

        self.assertEqual(rc, 1)
        self.assertIn("alpha-home-01-wikime-resend-api-key", stderr_buf.getvalue())
        self.assertFalse(self.out_dir.exists())

    def test_rejects_short_jwt_and_invalid_base64(self) -> None:
        local_map = self._write_local_map()
        bad = dict(self.valid_secrets)
        bad["alpha-home-01-wikime-jwt-secret"] = _b64("too-short")
        bad["alpha-home-01-wikime-postgres-password"] = "not!valid!b64"
        fake_oci, _ = _make_fake_oci(bad)
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()

        with mock.patch.dict(sys.modules, {"oci": fake_oci}):
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                rc = fetcher.main(
                    [
                        "--base-env",
                        str(self.base_env),
                        "--map",
                        str(local_map),
                        "--vault-env",
                        str(self.vault_env),
                        "--check-only",
                    ]
                )

        self.assertEqual(rc, 1)
        combined = stdout_buf.getvalue() + stderr_buf.getvalue()
        self.assertNotIn("too-short", combined)
        self.assertIn("at least 32 characters", combined)
        self.assertIn("Failed to Base64/UTF-8 decode", combined)

    def test_rejects_embedded_newline_in_secret(self) -> None:
        local_map = self._write_local_map()
        bad = dict(self.valid_secrets)
        bad["alpha-home-01-wikime-resend-api-key"] = _b64("line1\nJWT_SECRET=hijack")
        fake_oci, _ = _make_fake_oci(bad)
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()

        with mock.patch.dict(sys.modules, {"oci": fake_oci}):
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                rc = fetcher.main(
                    [
                        "--base-env",
                        str(self.base_env),
                        "--map",
                        str(local_map),
                        "--vault-env",
                        str(self.vault_env),
                        "--check-only",
                    ]
                )

        self.assertEqual(rc, 1)
        combined = stdout_buf.getvalue() + stderr_buf.getvalue()
        self.assertNotIn("hijack", combined)
        self.assertIn("embedded newline", combined)

    def test_version_record_can_pin_a_snapshot(self) -> None:
        local_map = self._write_local_map()
        fake_oci, calls = _make_fake_oci(self.valid_secrets)
        record = self.root / "versions.json"
        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stdout(io.StringIO()):
            rc = fetcher.main([
                "--base-env", str(self.base_env), "--map", str(local_map),
                "--vault-env", str(self.vault_env), "--check-only",
                "--versions-file", str(record),
            ])
            self.assertEqual(rc, 0)
            versions = json.loads(record.read_text(encoding="utf-8"))
            self.assertEqual(versions["POSTGRES_PASSWORD"], {
                "secret_name": "alpha-home-01-wikime-postgres-password",
                "version_number": 1,
            })
            self.assertNotIn("p@ss/w:ord+123", record.read_text(encoding="utf-8"))
            rc = fetcher.main([
                "--base-env", str(self.base_env), "--map", str(local_map),
                "--vault-env", str(self.vault_env), "--write-dir", str(self.out_dir),
                "--pin-versions", str(record),
            ])
            self.assertEqual(rc, 0)
        self.assertEqual(len(calls["gets"]), 8)

    def test_postgres_target_does_not_read_unrelated_secrets(self) -> None:
        local_map = self._write_local_map()
        only_postgres = {"alpha-home-01-wikime-postgres-password": self.valid_secrets[
            "alpha-home-01-wikime-postgres-password"]}
        fake_oci, calls = _make_fake_oci(only_postgres)
        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stdout(io.StringIO()):
            rc = fetcher.main([
                "--base-env", str(self.base_env), "--map", str(local_map),
                "--vault-env", str(self.vault_env), "--write-dir", str(self.out_dir),
                "--target", "postgres",
            ])
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls["gets"]), 1)
        self.assertEqual(sorted(p.name for p in self.out_dir.iterdir()), ["postgres.env"])
        self.assertEqual(fetcher.parse_env_file(self.out_dir / "postgres.env")["POSTGRES_PASSWORD"],
                         "p@ss/w:ord+123")

    def test_rejects_missing_pinned_version_before_writing(self) -> None:
        local_map = self._write_local_map()
        record = self.root / "versions.json"
        record.write_text("{}", encoding="utf-8")
        fake_oci, _ = _make_fake_oci(self.valid_secrets)
        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stderr(io.StringIO()):
            rc = fetcher.main([
                "--base-env", str(self.base_env), "--map", str(local_map),
                "--vault-env", str(self.vault_env), "--write-dir", str(self.out_dir),
                "--pin-versions", str(record),
            ])
        self.assertEqual(rc, 1)
        self.assertFalse(self.out_dir.exists())

    def _write_google_oauth_base_env(self) -> Path:
        google_env = self.root / "prod-google.env"
        google_env.write_text(
            self.base_env.read_text(encoding="utf-8").replace(
                "GOOGLE_OAUTH_ENABLED=false",
                "GOOGLE_OAUTH_ENABLED=true\n"
                "GOOGLE_CLIENT_ID=1234567890-test.apps.googleusercontent.com\n"
                "GOOGLE_REDIRECT_URI=https://wikime.dev/api/v1/auth/oauth/google/callback",
            ),
            encoding="utf-8",
        )
        return google_env

    def _write_google_oauth_map(self) -> Path:
        return self._write_local_map()

    def _assert_google_oauth_enabled_scoped_to_backend(
        self,
        map_path: Path,
        out_dir: Path,
        *,
        base_env_path: Path | None = None,
        extra_secrets: dict[str, str] | None = None,
        non_backend_targets: tuple[str, ...] = ("worker.env", "migrate.env", "postgres.env", "web.env"),
    ) -> None:
        google_env = base_env_path or self._write_google_oauth_base_env()
        synthetic_google_secret = "GOCSPX-synthetic-unit-test-secret-01"
        secrets = dict(self.valid_secrets)
        if extra_secrets:
            secrets.update(extra_secrets)
        secrets["alpha-home-01-wikime-google-client-secret"] = _b64(synthetic_google_secret)
        fake_oci, calls = _make_fake_oci(secrets)
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()

        with mock.patch.dict(sys.modules, {"oci": fake_oci}):
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                rc = fetcher.main(
                    [
                        "--base-env",
                        str(google_env),
                        "--map",
                        str(map_path),
                        "--vault-env",
                        str(self.vault_env),
                        "--write-dir",
                        str(out_dir),
                    ]
                )

        self.assertEqual(rc, 0, stderr_buf.getvalue())
        self.assertIn(
            ("alpha-home-01-wikime-google-client-secret", "ocid1.vault.oc1.ap-mumbai-1.testvault"),
            calls["gets"],
        )
        self.assertNotIn(synthetic_google_secret, stdout_buf.getvalue() + stderr_buf.getvalue())

        backend_env = fetcher.parse_env_file(out_dir / "backend.env")
        self.assertEqual(backend_env.get("GOOGLE_CLIENT_SECRET"), synthetic_google_secret)

        for non_backend in non_backend_targets:
            env_path = out_dir / non_backend
            parsed = fetcher.parse_env_file(env_path)
            self.assertNotIn("GOOGLE_CLIENT_SECRET", parsed, non_backend)
            for oauth_key in (
                "GOOGLE_OAUTH_ENABLED",
                "GOOGLE_CLIENT_ID",
                "GOOGLE_REDIRECT_URI",
                "GITHUB_OAUTH_ENABLED",
                "GITHUB_CLIENT_ID",
                "GITHUB_REDIRECT_URI",
            ):
                self.assertNotIn(oauth_key, parsed, non_backend)
            self.assertNotIn(
                synthetic_google_secret, env_path.read_text(encoding="utf-8"), non_backend
            )

    def _assert_google_oauth_enabled_missing_secret_fails_closed(
        self,
        map_path: Path,
        out_dir: Path,
        *,
        base_env_path: Path | None = None,
        extra_secrets: dict[str, str] | None = None,
    ) -> None:
        google_env = base_env_path or self._write_google_oauth_base_env()
        secrets = dict(self.valid_secrets)
        if extra_secrets:
            secrets.update(extra_secrets)
        fake_oci, _ = _make_fake_oci(secrets)
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()

        with mock.patch.dict(sys.modules, {"oci": fake_oci}):
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                rc = fetcher.main(
                    [
                        "--base-env",
                        str(google_env),
                        "--map",
                        str(map_path),
                        "--vault-env",
                        str(self.vault_env),
                        "--write-dir",
                        str(out_dir),
                    ]
                )

        self.assertNotEqual(rc, 0)
        self.assertIn("alpha-home-01-wikime-google-client-secret", stderr_buf.getvalue())
        self.assertFalse(out_dir.exists())

    def test_google_oauth_enabled_injects_client_secret_only_into_backend(self) -> None:
        self._assert_google_oauth_enabled_scoped_to_backend(
            self._write_google_oauth_map(), self.out_dir
        )

    def test_google_oauth_enabled_missing_client_secret_fails_closed(self) -> None:
        self._assert_google_oauth_enabled_missing_secret_fails_closed(
            self._write_google_oauth_map(), self.out_dir
        )

    def test_live_map_google_oauth_enabled_when_configured(self) -> None:
        live_map = json.loads(MAP_PATH.read_text(encoding="utf-8"))
        live_secrets = live_map.get("secrets") or {}
        if "GOOGLE_CLIENT_SECRET" not in live_secrets:
            self.skipTest("live oci-secrets.json does not yet declare GOOGLE_CLIENT_SECRET")
        if "NEON_APP_PASSWORD" in live_secrets:
            base_env_path = self._write_neon_base_env(
                [
                    "GOOGLE_OAUTH_ENABLED=true",
                    "GOOGLE_CLIENT_ID=1234567890-test.apps.googleusercontent.com",
                    "GOOGLE_REDIRECT_URI=https://wikime.dev/api/v1/auth/oauth/google/callback",
                ]
            )
            extra = {
                "alpha-home-01-wikime-neon-app-password": _b64("app-pass"),
                "alpha-home-01-wikime-neon-migrate-password": _b64("mig-pass"),
            }
            non_backend = ("worker.env", "migrate.env", "web.env")
        else:
            base_env_path = None
            extra = None
            non_backend = ("worker.env", "migrate.env", "postgres.env", "web.env")
        self._assert_google_oauth_enabled_scoped_to_backend(
            MAP_PATH,
            self.root / "live-out",
            base_env_path=base_env_path,
            extra_secrets=extra,
            non_backend_targets=non_backend,
        )
        self._assert_google_oauth_enabled_missing_secret_fails_closed(
            MAP_PATH,
            self.root / "live-missing-out",
            base_env_path=base_env_path,
            extra_secrets=extra,
        )

    def test_allow_unpinned_new_permits_newly_enabled_conditional_secret_only(self) -> None:
        old_pins = self.root / "old-pins.json"
        old_pins.write_text(
            json.dumps(
                {
                    "POSTGRES_PASSWORD": {
                        "secret_name": "alpha-home-01-wikime-postgres-password",
                        "version_number": 1,
                    },
                    "JWT_SECRET": {
                        "secret_name": "alpha-home-01-wikime-jwt-secret",
                        "version_number": 1,
                    },
                    "OWNER_PASSWORD_HASH": {
                        "secret_name": "alpha-home-01-wikime-owner-password-hash",
                        "version_number": 1,
                    },
                    "RESEND_API_KEY": {
                        "secret_name": "alpha-home-01-wikime-resend-api-key",
                        "version_number": 1,
                    },
                }
            ),
            encoding="utf-8",
        )
        google_env = self._write_google_oauth_base_env()
        map_file = self._write_google_oauth_map()
        secrets = dict(self.valid_secrets)
        secrets["alpha-home-01-wikime-google-client-secret"] = _b64(
            "GOCSPX-synthetic-unit-test-secret-01"
        )
        fake_oci, _ = _make_fake_oci(secrets)

        # Strict --pin-versions fails without --allow-unpinned-new
        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stderr(io.StringIO()):
            rc_strict = fetcher.main(
                [
                    "--base-env", str(google_env),
                    "--map", str(map_file),
                    "--vault-env", str(self.vault_env),
                    "--pin-versions", str(old_pins),
                    "--write-dir", str(self.root / "strict-out"),
                ]
            )
        self.assertEqual(rc_strict, 1)

        # With --allow-unpinned-new, conditional GOOGLE_CLIENT_SECRET resolves cleanly
        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stdout(io.StringIO()):
            rc_allow = fetcher.main(
                [
                    "--base-env", str(google_env),
                    "--map", str(map_file),
                    "--vault-env", str(self.vault_env),
                    "--pin-versions", str(old_pins),
                    "--allow-unpinned-new",
                    "--write-dir", str(self.root / "allow-out"),
                ]
            )
        self.assertEqual(rc_allow, 0)
        self.assertEqual(
            fetcher.parse_env_file(self.root / "allow-out" / "backend.env").get(
                "GOOGLE_CLIENT_SECRET"
            ),
            "GOCSPX-synthetic-unit-test-secret-01",
        )

        # Always-required keys still fail closed even with --allow-unpinned-new
        missing_pg_pins = self.root / "missing-pg-pins.json"
        pins_dict = json.loads(old_pins.read_text(encoding="utf-8"))
        pins_dict.pop("POSTGRES_PASSWORD")
        missing_pg_pins.write_text(json.dumps(pins_dict), encoding="utf-8")
        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stderr(io.StringIO()):
            rc_missing_always = fetcher.main(
                [
                    "--base-env", str(google_env),
                    "--map", str(map_file),
                    "--vault-env", str(self.vault_env),
                    "--pin-versions", str(missing_pg_pins),
                    "--allow-unpinned-new",
                    "--write-dir", str(self.root / "missing-pg-out"),
                ]
            )
        self.assertEqual(rc_missing_always, 1)

    def _write_ai_qdrant_base_env(self) -> Path:
        ai_env = self.root / "prod-ai.env"
        ai_env.write_text(
            self.base_env.read_text(encoding="utf-8")
            + "\n".join(
                [
                    "AI_ENABLED=true",
                    "QDRANT_ENABLED=true",
                    "KNOWLEDGE_RAG_ENABLED=false",
                    "AI_HOST_PORT=8080",
                    "AI_SERVICE_URL=http://wikime-ai:8080",
                    "QDRANT_URL=http://wikime-qdrant:6333",
                    "QDRANT_COLLECTION_NAME=wikime_memories_v1_2048",
                    "EMBEDDING_DIMENSION=2048",
                    "UPLOADS_DIR=/var/lib/wikime/uploads",
                    "NVIDIA_BASE_URL=https://integrate.api.nvidia.com/v1",
                    "STRUCTURE_MODEL=nvidia/llama-3.3-nemotron-super-49b-v1.5",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        return ai_env

    def test_ai_and_qdrant_secrets_scoped_least_privilege(self) -> None:
        ai_base_env = self._write_ai_qdrant_base_env()
        ai_map = self._write_local_map(include_ai=True)
        secrets = dict(self.valid_secrets)
        secrets.update(
            {
                "alpha-home-01-wikime-nvidia-api-key": _b64("nvapi-test-secret-key-0001"),
                "alpha-home-01-wikime-ai-internal-token": _b64("internal-ai-token-xyz-999"),
                "alpha-home-01-wikime-qdrant-api-key": _b64("qdrant-api-key-abc-777"),
            }
        )
        fake_oci, _ = _make_fake_oci(secrets)
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()

        with mock.patch.dict(sys.modules, {"oci": fake_oci}):
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                rc = fetcher.main(
                    [
                        "--base-env", str(ai_base_env),
                        "--map", str(ai_map),
                        "--vault-env", str(self.vault_env),
                        "--write-dir", str(self.out_dir),
                    ]
                )

        self.assertEqual(rc, 0, stderr_buf.getvalue())
        combined_log = stdout_buf.getvalue() + stderr_buf.getvalue()
        for sensitive in ("nvapi-test-secret-key-0001", "internal-ai-token-xyz-999", "qdrant-api-key-abc-777"):
            self.assertNotIn(sensitive, combined_log)

        expected_dsn = "postgresql://wikime:p%40ss%2Fw%3Aord%2B123@wikime-postgres:5432/wikime"
        backend_env = fetcher.parse_env_file(self.out_dir / "backend.env")
        worker_env = fetcher.parse_env_file(self.out_dir / "worker.env")
        migrate_env = fetcher.parse_env_file(self.out_dir / "migrate.env")
        web_env = fetcher.parse_env_file(self.out_dir / "web.env")
        ai_env = fetcher.parse_env_file(self.out_dir / "ai.env")
        kw_env = fetcher.parse_env_file(self.out_dir / "knowledge_worker.env")
        qdrant_env = fetcher.parse_env_file(self.out_dir / "qdrant.env")

        # ai.env gets POSTGRES_URL, NVIDIA_API_KEY, AI_INTERNAL_TOKEN, QDRANT_API_KEY, but no auth/db password
        self.assertEqual(ai_env["POSTGRES_URL"], expected_dsn)
        self.assertEqual(ai_env["NVIDIA_API_KEY"], "nvapi-test-secret-key-0001")
        self.assertEqual(ai_env["AI_INTERNAL_TOKEN"], "internal-ai-token-xyz-999")
        self.assertEqual(ai_env["QDRANT_API_KEY"], "qdrant-api-key-abc-777")
        for forbidden in ("POSTGRES_PASSWORD", "JWT_SECRET", "OWNER_PASSWORD_HASH", "RESEND_API_KEY"):
            self.assertNotIn(forbidden, ai_env)

        # knowledge_worker.env gets POSTGRES_URL, NVIDIA_API_KEY, QDRANT_API_KEY, but NOT AI_INTERNAL_TOKEN
        self.assertEqual(kw_env["POSTGRES_URL"], expected_dsn)
        self.assertEqual(kw_env["NVIDIA_API_KEY"], "nvapi-test-secret-key-0001")
        self.assertEqual(kw_env["QDRANT_API_KEY"], "qdrant-api-key-abc-777")
        for forbidden in ("AI_INTERNAL_TOKEN", "POSTGRES_PASSWORD", "JWT_SECRET", "OWNER_PASSWORD_HASH", "RESEND_API_KEY"):
            self.assertNotIn(forbidden, kw_env)

        # qdrant.env gets QDRANT__SERVICE__API_KEY / QDRANT_API_KEY and nothing else
        self.assertEqual(qdrant_env["QDRANT__SERVICE__API_KEY"], "qdrant-api-key-abc-777")
        self.assertEqual(qdrant_env["QDRANT_API_KEY"], "qdrant-api-key-abc-777")
        for forbidden in ("POSTGRES_URL", "POSTGRES_PASSWORD", "JWT_SECRET", "NVIDIA_API_KEY", "AI_INTERNAL_TOKEN"):
            self.assertNotIn(forbidden, qdrant_env)

        # backend.env gets AI_INTERNAL_TOKEN, NOT NVIDIA_API_KEY or QDRANT_API_KEY
        self.assertEqual(backend_env["AI_INTERNAL_TOKEN"], "internal-ai-token-xyz-999")
        self.assertNotIn("NVIDIA_API_KEY", backend_env)
        self.assertNotIn("QDRANT_API_KEY", backend_env)

        # migrate.env gets QDRANT_API_KEY & QDRANT_URL for ensure-qdrant
        self.assertEqual(migrate_env["QDRANT_API_KEY"], "qdrant-api-key-abc-777")
        self.assertEqual(migrate_env["QDRANT_URL"], "http://wikime-qdrant:6333")

        # email outbox worker.env stays OAuth-free and AI-free
        for forbidden in (
            "NVIDIA_API_KEY",
            "AI_INTERNAL_TOKEN",
            "QDRANT_API_KEY",
            "AI_SERVICE_URL",
            "QDRANT_URL",
            "NVIDIA_BASE_URL",
            "STRUCTURE_MODEL",
            "GOOGLE_OAUTH_ENABLED",
        ):
            self.assertNotIn(forbidden, worker_env)

        # web.env receives ZERO secrets
        for forbidden in (
            "NVIDIA_API_KEY",
            "AI_INTERNAL_TOKEN",
            "QDRANT_API_KEY",
            "POSTGRES_URL",
            "JWT_SECRET",
        ):
            self.assertNotIn(forbidden, web_env)

    def test_qdrant_and_ai_targets_fetch_only_required_secrets(self) -> None:
        ai_base_env = self._write_ai_qdrant_base_env()
        ai_map = self._write_local_map(include_ai=True)
        only_qdrant = {"alpha-home-01-wikime-qdrant-api-key": _b64("qdrant-only-key")}
        fake_oci, calls = _make_fake_oci(only_qdrant)
        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stdout(io.StringIO()):
            rc = fetcher.main(
                [
                    "--base-env", str(ai_base_env),
                    "--map", str(ai_map),
                    "--vault-env", str(self.vault_env),
                    "--write-dir", str(self.out_dir),
                    "--target", "qdrant",
                ]
            )
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls["gets"]), 1)
        self.assertEqual(sorted(p.name for p in self.out_dir.iterdir()), ["qdrant.env"])
        q_env = fetcher.parse_env_file(self.out_dir / "qdrant.env")
        self.assertEqual(q_env["QDRANT__SERVICE__API_KEY"], "qdrant-only-key")

        # --target ai fetches AI secrets + POSTGRES_PASSWORD (for derived POSTGRES_URL) only
        ai_out = self.root / "ai-target-out"
        ai_secrets = {
            "alpha-home-01-wikime-postgres-password": self.valid_secrets["alpha-home-01-wikime-postgres-password"],
            "alpha-home-01-wikime-nvidia-api-key": _b64("nvapi-target-key"),
            "alpha-home-01-wikime-ai-internal-token": _b64("ai-token-target"),
            "alpha-home-01-wikime-qdrant-api-key": _b64("qdrant-target-key"),
        }
        fake_oci_ai, calls_ai = _make_fake_oci(ai_secrets)
        with mock.patch.dict(sys.modules, {"oci": fake_oci_ai}), redirect_stdout(io.StringIO()):
            rc_ai = fetcher.main(
                [
                    "--base-env", str(ai_base_env),
                    "--map", str(ai_map),
                    "--vault-env", str(self.vault_env),
                    "--write-dir", str(ai_out),
                    "--target", "ai",
                ]
            )
        self.assertEqual(rc_ai, 0)
        self.assertEqual(len(calls_ai["gets"]), 4)
        self.assertEqual(sorted(p.name for p in ai_out.iterdir()), ["ai.env"])
        parsed_ai = fetcher.parse_env_file(ai_out / "ai.env")
        self.assertIn("POSTGRES_URL", parsed_ai)
        self.assertNotIn("POSTGRES_PASSWORD", parsed_ai)
        self.assertEqual(parsed_ai["NVIDIA_API_KEY"], "nvapi-target-key")

    def _write_neon_map(self, *, cutover: bool = False, include_ai: bool = False) -> Path:
        required_rule = "when:POSTGRES_PROVIDER=neon" if cutover else "always"
        secrets_cfg: dict[str, object] = {
            "NEON_APP_PASSWORD": {
                "secret_name": "alpha-home-01-wikime-neon-app-password",
                "required": required_rule,
                "targets": ["backend", "worker"],
            },
            "NEON_MIGRATE_PASSWORD": {
                "secret_name": "alpha-home-01-wikime-neon-migrate-password",
                "required": required_rule,
                "targets": ["migrate"],
            },
            "JWT_SECRET": {
                "secret_name": "alpha-home-01-wikime-jwt-secret",
                "required": "always",
                "targets": ["backend", "worker"],
            },
            "OWNER_PASSWORD_HASH": {
                "secret_name": "alpha-home-01-wikime-owner-password-hash",
                "required": "when_nonempty:OWNER_EMAIL",
                "targets": ["migrate"],
            },
            "RESEND_API_KEY": {
                "secret_name": "alpha-home-01-wikime-resend-api-key",
                "required": "when:RESEND_ENABLED=true",
                "targets": ["backend", "worker"],
            },
        }
        secret_keys = [
            "NEON_APP_PASSWORD",
            "NEON_MIGRATE_PASSWORD",
            "POSTGRES_URL",
            "JWT_SECRET",
            "OWNER_PASSWORD_HASH",
            "RESEND_API_KEY",
        ]
        if cutover:
            secrets_cfg["POSTGRES_PASSWORD"] = {
                "secret_name": "alpha-home-01-wikime-postgres-password",
                "required": "when:POSTGRES_PROVIDER=local",
                "targets": ["migrate", "backend", "worker", "postgres"],
            }
            secret_keys.append("POSTGRES_PASSWORD")

        derived_targets = ["migrate", "backend", "worker"]
        if include_ai:
            derived_targets.extend(["ai", "knowledge_worker"])
            secrets_cfg["NVIDIA_API_KEY"] = {
                "secret_name": "alpha-home-01-wikime-nvidia-api-key",
                "required": "when:AI_ENABLED=true",
                "targets": ["ai", "knowledge_worker"],
            }
            secrets_cfg["AI_INTERNAL_TOKEN"] = {
                "secret_name": "alpha-home-01-wikime-ai-internal-token",
                "required": "when:AI_ENABLED=true",
                "targets": ["backend", "ai"],
            }
            secrets_cfg["QDRANT_API_KEY"] = {
                "secret_name": "alpha-home-01-wikime-qdrant-api-key",
                "required": "when:QDRANT_ENABLED=true",
                "targets": ["qdrant", "ai", "knowledge_worker", "migrate"],
            }
            secret_keys.extend(["NVIDIA_API_KEY", "AI_INTERNAL_TOKEN", "QDRANT_API_KEY"])

        neon_map = {
            "schema_version": 1,
            "vault_id_env": "OCI_VAULT_OCID",
            "region_env": "OCI_REGION",
            "secrets": secrets_cfg,
            "derived": {
                "POSTGRES_URL": {
                    "type": "postgres_url",
                    "host_default": "wikime-postgres",
                    "port_default": 5432,
                    "app_password_key": "NEON_APP_PASSWORD",
                    "migrate_password_key": "NEON_MIGRATE_PASSWORD",
                    "sslmode_default": "verify-full",
                    "targets": derived_targets,
                }
            },
            "secret_keys": secret_keys,
            "web_allowed_keys": [
                "PORT",
                "NODE_ENV",
                "PUBLIC_WEB_URL",
                "BACKEND_INTERNAL_URL",
                "DOMAIN",
                "WEB_HOST_PORT",
            ],
        }
        map_file = self.root / "oci-secrets-neon.json"
        map_file.write_text(json.dumps(neon_map), encoding="utf-8")
        return map_file

    def _write_neon_base_env(self, extra_lines: list[str] | None = None) -> Path:
        lines = [
            "POSTGRES_PROVIDER=neon",
            "POSTGRES_DB=wikime",
            "POSTGRES_USER=wikime_app",
            "POSTGRES_MIGRATE_USER=wikime_migrate",
            "POSTGRES_HOST=ep-cool-rain-123456.ap-southeast-1.aws.neon.tech",
            "POSTGRES_PORT=5432",
            "PUBLIC_WEB_URL=https://wikime.dev",
            "RESEND_ENABLED=true",
            "RESEND_FROM_EMAIL=WikiMe <no-reply@wikime.dev>",
            "GOOGLE_OAUTH_ENABLED=false",
            "GITHUB_OAUTH_ENABLED=false",
            "OWNER_EMAIL=owner@wikime.dev",
            "MAX_RETRIES=5",
            "RETRY_DELAY_SECONDS=3",
            "DOMAIN=wikime.dev",
            "WEB_HOST_PORT=3001",
            "BACKEND_HOST_PORT=8100",
        ]
        if extra_lines:
            lines.extend(extra_lines)
        neon_env = self.root / "prod-neon.env"
        neon_env.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return neon_env

    def _neon_vault_secrets(self) -> dict[str, str]:
        secrets = dict(self.valid_secrets)
        secrets["alpha-home-01-wikime-neon-app-password"] = _b64("app/p@ss:1+2\n")
        secrets["alpha-home-01-wikime-neon-migrate-password"] = _b64("mig/p@ss:3+4\n")
        return secrets

    def test_neon_provider_derives_role_scoped_urls_and_prevents_leakage(self) -> None:
        neon_env = self._write_neon_base_env()
        neon_map = self._write_neon_map(cutover=True)
        fake_oci, calls = _make_fake_oci(self._neon_vault_secrets())
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()

        with mock.patch.dict(sys.modules, {"oci": fake_oci}):
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                rc = fetcher.main(
                    [
                        "--base-env", str(neon_env),
                        "--map", str(neon_map),
                        "--vault-env", str(self.vault_env),
                        "--write-dir", str(self.out_dir),
                    ]
                )

        self.assertEqual(rc, 0, stderr_buf.getvalue())
        fetched_names = [name for name, _ in calls["gets"]]
        self.assertIn("alpha-home-01-wikime-neon-app-password", fetched_names)
        self.assertIn("alpha-home-01-wikime-neon-migrate-password", fetched_names)
        self.assertNotIn("alpha-home-01-wikime-postgres-password", fetched_names)

        out_text = stdout_buf.getvalue() + stderr_buf.getvalue()
        for sensitive in ("app/p@ss:1+2", "mig/p@ss:3+4", "a" * 48, "re_test_key_value_999"):
            self.assertNotIn(sensitive, out_text)

        self.assertFalse((self.out_dir / "postgres.env").exists())
        backend_env = fetcher.parse_env_file(self.out_dir / "backend.env")
        worker_env = fetcher.parse_env_file(self.out_dir / "worker.env")
        migrate_env = fetcher.parse_env_file(self.out_dir / "migrate.env")
        web_env = fetcher.parse_env_file(self.out_dir / "web.env")

        expected_app_dsn = (
            "postgresql://wikime_app:app%2Fp%40ss%3A1%2B2"
            "@ep-cool-rain-123456.ap-southeast-1.aws.neon.tech:5432/wikime?sslmode=verify-full"
        )
        expected_migrate_dsn = (
            "postgresql://wikime_migrate:mig%2Fp%40ss%3A3%2B4"
            "@ep-cool-rain-123456.ap-southeast-1.aws.neon.tech:5432/wikime?sslmode=verify-full"
        )

        self.assertEqual(backend_env["POSTGRES_URL"], expected_app_dsn)
        self.assertEqual(worker_env["POSTGRES_URL"], expected_app_dsn)
        self.assertEqual(migrate_env["POSTGRES_URL"], expected_migrate_dsn)

        self.assertEqual(backend_env["NEON_APP_PASSWORD"], "app/p@ss:1+2")
        self.assertEqual(worker_env["NEON_APP_PASSWORD"], "app/p@ss:1+2")
        self.assertNotIn("NEON_MIGRATE_PASSWORD", backend_env)
        self.assertNotIn("NEON_MIGRATE_PASSWORD", worker_env)
        self.assertNotIn("mig/p@ss:3+4", (self.out_dir / "backend.env").read_text(encoding="utf-8"))
        self.assertNotIn("mig/p@ss:3+4", (self.out_dir / "worker.env").read_text(encoding="utf-8"))

        self.assertEqual(migrate_env["NEON_MIGRATE_PASSWORD"], "mig/p@ss:3+4")
        self.assertNotIn("NEON_APP_PASSWORD", migrate_env)
        self.assertNotIn("app/p@ss:1+2", (self.out_dir / "migrate.env").read_text(encoding="utf-8"))
        self.assertEqual(migrate_env["POSTGRES_MIGRATE_USER"], "wikime_migrate")
        self.assertEqual(migrate_env["POSTGRES_HOST"], "ep-cool-rain-123456.ap-southeast-1.aws.neon.tech")
        self.assertEqual(migrate_env["POSTGRES_PORT"], "5432")
        self.assertEqual(migrate_env["POSTGRES_PROVIDER"], "neon")

        web_raw = (self.out_dir / "web.env").read_text(encoding="utf-8")
        for forbidden in (
            "POSTGRES_URL",
            "NEON_APP_PASSWORD",
            "NEON_MIGRATE_PASSWORD",
            "JWT_SECRET",
            "RESEND_API_KEY",
            "OWNER_PASSWORD_HASH",
        ):
            self.assertNotIn(forbidden, web_env)
        for secret_val in ("app/p@ss:1+2", "mig/p@ss:3+4", "a" * 48, "re_test_key_value_999"):
            self.assertNotIn(secret_val, web_raw)

    def test_neon_ai_and_knowledge_worker_receive_app_url_and_dynamic_needed_for_derived(self) -> None:
        neon_env = self._write_neon_base_env(
            [
                "AI_ENABLED=true",
                "QDRANT_ENABLED=true",
                "KNOWLEDGE_RAG_ENABLED=false",
                "AI_HOST_PORT=8080",
                "AI_SERVICE_URL=http://wikime-ai:8080",
                "QDRANT_URL=http://wikime-qdrant:6333",
                "QDRANT_COLLECTION_NAME=wikime_memories_v1_2048",
                "EMBEDDING_DIMENSION=2048",
                "UPLOADS_DIR=/var/lib/wikime/uploads",
                "NVIDIA_BASE_URL=https://integrate.api.nvidia.com/v1",
                "STRUCTURE_MODEL=nvidia/llama-3.3-nemotron-super-49b-v1.5",
            ]
        )
        neon_map = self._write_neon_map(cutover=True, include_ai=True)
        secrets = self._neon_vault_secrets()
        secrets.update(
            {
                "alpha-home-01-wikime-nvidia-api-key": _b64("nvapi-neon-key-01"),
                "alpha-home-01-wikime-ai-internal-token": _b64("ai-internal-neon-01"),
                "alpha-home-01-wikime-qdrant-api-key": _b64("qdrant-neon-key-01"),
            }
        )
        fake_oci, _ = _make_fake_oci(secrets)

        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stdout(io.StringIO()):
            rc = fetcher.main(
                [
                    "--base-env", str(neon_env),
                    "--map", str(neon_map),
                    "--vault-env", str(self.vault_env),
                    "--write-dir", str(self.out_dir),
                ]
            )
        self.assertEqual(rc, 0)

        expected_app_dsn = (
            "postgresql://wikime_app:app%2Fp%40ss%3A1%2B2"
            "@ep-cool-rain-123456.ap-southeast-1.aws.neon.tech:5432/wikime?sslmode=verify-full"
        )
        ai_env = fetcher.parse_env_file(self.out_dir / "ai.env")
        kw_env = fetcher.parse_env_file(self.out_dir / "knowledge_worker.env")
        qdrant_env = fetcher.parse_env_file(self.out_dir / "qdrant.env")

        self.assertEqual(ai_env["POSTGRES_URL"], expected_app_dsn)
        self.assertEqual(kw_env["POSTGRES_URL"], expected_app_dsn)
        self.assertNotIn("NEON_MIGRATE_PASSWORD", ai_env)
        self.assertNotIn("NEON_MIGRATE_PASSWORD", kw_env)
        self.assertNotIn("mig/p@ss:3+4", (self.out_dir / "ai.env").read_text(encoding="utf-8"))
        self.assertNotIn("mig/p@ss:3+4", (self.out_dir / "knowledge_worker.env").read_text(encoding="utf-8"))
        self.assertEqual(qdrant_env["QDRANT__SERVICE__API_KEY"], "qdrant-neon-key-01")
        self.assertNotIn("POSTGRES_URL", qdrant_env)

        # --target ai dynamically resolves NEON_APP_PASSWORD via needed_for_derived
        ai_only_secrets = {
            "alpha-home-01-wikime-neon-app-password": _b64("app/p@ss:1+2\n"),
            "alpha-home-01-wikime-nvidia-api-key": _b64("nvapi-neon-key-01"),
            "alpha-home-01-wikime-ai-internal-token": _b64("ai-internal-neon-01"),
            "alpha-home-01-wikime-qdrant-api-key": _b64("qdrant-neon-key-01"),
        }
        ai_out = self.root / "neon-ai-out"
        fake_oci_ai, calls_ai = _make_fake_oci(ai_only_secrets)
        with mock.patch.dict(sys.modules, {"oci": fake_oci_ai}), redirect_stdout(io.StringIO()):
            rc_ai = fetcher.main(
                [
                    "--base-env", str(neon_env),
                    "--map", str(neon_map),
                    "--vault-env", str(self.vault_env),
                    "--target", "ai",
                    "--write-dir", str(ai_out),
                ]
            )
        self.assertEqual(rc_ai, 0)
        ai_fetched = [name for name, _ in calls_ai["gets"]]
        self.assertIn("alpha-home-01-wikime-neon-app-password", ai_fetched)
        self.assertNotIn("alpha-home-01-wikime-neon-migrate-password", ai_fetched)
        self.assertNotIn("alpha-home-01-wikime-postgres-password", ai_fetched)
        self.assertEqual(
            fetcher.parse_env_file(ai_out / "ai.env")["POSTGRES_URL"], expected_app_dsn
        )

        # --target knowledge_worker dynamically resolves NEON_APP_PASSWORD via needed_for_derived
        kw_only_secrets = {
            "alpha-home-01-wikime-neon-app-password": _b64("app/p@ss:1+2\n"),
            "alpha-home-01-wikime-nvidia-api-key": _b64("nvapi-neon-key-01"),
            "alpha-home-01-wikime-qdrant-api-key": _b64("qdrant-neon-key-01"),
        }
        kw_out = self.root / "neon-kw-out"
        fake_oci_kw, calls_kw = _make_fake_oci(kw_only_secrets)
        with mock.patch.dict(sys.modules, {"oci": fake_oci_kw}), redirect_stdout(io.StringIO()):
            rc_kw = fetcher.main(
                [
                    "--base-env", str(neon_env),
                    "--map", str(neon_map),
                    "--vault-env", str(self.vault_env),
                    "--target", "knowledge_worker",
                    "--write-dir", str(kw_out),
                ]
            )
        self.assertEqual(rc_kw, 0)
        kw_fetched = [name for name, _ in calls_kw["gets"]]
        self.assertIn("alpha-home-01-wikime-neon-app-password", kw_fetched)
        self.assertNotIn("alpha-home-01-wikime-neon-migrate-password", kw_fetched)
        self.assertEqual(
            fetcher.parse_env_file(kw_out / "knowledge_worker.env")["POSTGRES_URL"],
            expected_app_dsn,
        )

        # --target qdrant in neon mode fetches only QDRANT_API_KEY
        qdrant_out = self.root / "neon-qdrant-out"
        fake_oci_q, calls_q = _make_fake_oci(
            {"alpha-home-01-wikime-qdrant-api-key": _b64("qdrant-neon-key-01")}
        )
        with mock.patch.dict(sys.modules, {"oci": fake_oci_q}), redirect_stdout(io.StringIO()):
            rc_q = fetcher.main(
                [
                    "--base-env", str(neon_env),
                    "--map", str(neon_map),
                    "--vault-env", str(self.vault_env),
                    "--target", "qdrant",
                    "--write-dir", str(qdrant_out),
                ]
            )
        self.assertEqual(rc_q, 0)
        self.assertEqual(
            [name for name, _ in calls_q["gets"]],
            ["alpha-home-01-wikime-qdrant-api-key"],
        )

    def test_neon_target_scoping_and_migrate_user_fallback(self) -> None:
        neon_env = self.root / "prod-neon-nomiguser.env"
        neon_env.write_text(
            "\n".join(
                [
                    "POSTGRES_PROVIDER=neon",
                    "POSTGRES_DB=wikime",
                    "POSTGRES_USER=wikime_app",
                    "POSTGRES_HOST=ep-test.aws.neon.tech",
                    "POSTGRES_SSLMODE=require",
                    "PUBLIC_WEB_URL=https://wikime.dev",
                    "RESEND_ENABLED=false",
                    "OWNER_EMAIL=owner@wikime.dev",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        neon_map = self._write_neon_map(cutover=False)
        only_migrate_secrets = {
            "alpha-home-01-wikime-neon-migrate-password": _b64("mig_only_pw"),
            "alpha-home-01-wikime-owner-password-hash": self.valid_secrets[
                "alpha-home-01-wikime-owner-password-hash"
            ],
        }
        fake_oci, calls = _make_fake_oci(only_migrate_secrets)

        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stdout(io.StringIO()):
            rc = fetcher.main(
                [
                    "--base-env", str(neon_env),
                    "--map", str(neon_map),
                    "--vault-env", str(self.vault_env),
                    "--target", "migrate",
                    "--write-dir", str(self.out_dir),
                ]
            )

        self.assertEqual(rc, 0)
        self.assertEqual(
            [name for name, _ in calls["gets"]],
            [
                "alpha-home-01-wikime-neon-migrate-password",
                "alpha-home-01-wikime-owner-password-hash",
            ],
        )
        self.assertEqual(sorted(p.name for p in self.out_dir.iterdir()), ["migrate.env"])
        migrate_env = fetcher.parse_env_file(self.out_dir / "migrate.env")
        self.assertEqual(
            migrate_env["POSTGRES_URL"],
            "postgresql://wikime_app:mig_only_pw@ep-test.aws.neon.tech:5432/wikime?sslmode=require",
        )
        self.assertEqual(migrate_env["POSTGRES_SSLMODE"], "require")

    def test_neon_rejects_postgres_target_and_insecure_sslmodes_and_invalid_provider(self) -> None:
        neon_map = self._write_neon_map(cutover=False)
        fake_oci, calls = _make_fake_oci(self._neon_vault_secrets())

        # --target postgres rejected when POSTGRES_PROVIDER=neon
        neon_env = self._write_neon_base_env()
        stderr_buf = io.StringIO()
        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stderr(stderr_buf):
            rc = fetcher.main(
                [
                    "--base-env", str(neon_env),
                    "--map", str(neon_map),
                    "--vault-env", str(self.vault_env),
                    "--target", "postgres",
                    "--write-dir", str(self.out_dir),
                ]
            )
        self.assertEqual(rc, 1)
        self.assertIn("postgres", stderr_buf.getvalue())
        self.assertEqual(calls["gets"], [])
        self.assertFalse(self.out_dir.exists())

        # Insecure or empty POSTGRES_SSLMODE rejected when POSTGRES_PROVIDER=neon
        for bad_sslmode in ("disable", "allow", "prefer", ""):
            with self.subTest(sslmode=bad_sslmode):
                bad_env = self._write_neon_base_env([f"POSTGRES_SSLMODE={bad_sslmode}"])
                err = io.StringIO()
                with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stderr(err):
                    rc_bad = fetcher.main(
                        [
                            "--base-env", str(bad_env),
                            "--map", str(neon_map),
                            "--vault-env", str(self.vault_env),
                            "--write-dir", str(self.root / f"bad-{bad_sslmode or 'empty'}"),
                        ]
                    )
                self.assertEqual(rc_bad, 1)
                self.assertIn("POSTGRES_SSLMODE", err.getvalue())

        # Invalid POSTGRES_PROVIDER rejected
        invalid_prov_env = self.root / "bad-provider.env"
        invalid_prov_env.write_text("POSTGRES_PROVIDER=rds\n", encoding="utf-8")
        err_prov = io.StringIO()
        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stderr(err_prov):
            rc_prov = fetcher.main(
                [
                    "--base-env", str(invalid_prov_env),
                    "--map", str(neon_map),
                    "--vault-env", str(self.vault_env),
                    "--check-only",
                ]
            )
        self.assertEqual(rc_prov, 1)
        self.assertIn("POSTGRES_PROVIDER", err_prov.getvalue())

    def test_neon_check_only_and_pin_versions(self) -> None:
        neon_env = self._write_neon_base_env()
        neon_map = self._write_neon_map(cutover=True)
        fake_oci, calls = _make_fake_oci(self._neon_vault_secrets())
        versions_file = self.root / "neon-versions.json"

        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with mock.patch.dict(sys.modules, {"oci": fake_oci}):
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                rc_check = fetcher.main(
                    [
                        "--base-env", str(neon_env),
                        "--map", str(neon_map),
                        "--vault-env", str(self.vault_env),
                        "--check-only",
                        "--versions-file", str(versions_file),
                    ]
                )

        self.assertEqual(rc_check, 0, stderr_buf.getvalue())
        self.assertIn("VERIFIED 5 mandatory secret(s) and 1 derived variable(s)", stdout_buf.getvalue())
        self.assertIn("SKIPPED POSTGRES_PASSWORD", stdout_buf.getvalue())

        versions_data = json.loads(versions_file.read_text(encoding="utf-8"))
        self.assertIn("NEON_APP_PASSWORD", versions_data)
        self.assertIn("NEON_MIGRATE_PASSWORD", versions_data)
        self.assertNotIn("POSTGRES_PASSWORD", versions_data)
        versions_text = versions_file.read_text(encoding="utf-8")
        self.assertNotIn("app/p@ss:1+2", versions_text)
        self.assertNotIn("mig/p@ss:3+4", versions_text)

        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stdout(io.StringIO()):
            rc_pin = fetcher.main(
                [
                    "--base-env", str(neon_env),
                    "--map", str(neon_map),
                    "--vault-env", str(self.vault_env),
                    "--pin-versions", str(versions_file),
                    "--write-dir", str(self.out_dir),
                ]
            )
        self.assertEqual(rc_pin, 0)
        self.assertEqual(len(calls["gets"]), 10)

    def test_local_provider_supports_optional_sslmode_and_port(self) -> None:
        local_map = self._write_local_map()
        local_env = self.root / "prod-local-ssl.env"
        local_env.write_text(
            self.base_env.read_text(encoding="utf-8")
            + "POSTGRES_PORT=5433\nPOSTGRES_SSLMODE=require\n",
            encoding="utf-8",
        )
        fake_oci, _ = _make_fake_oci(self.valid_secrets)
        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stdout(io.StringIO()):
            rc = fetcher.main(
                [
                    "--base-env", str(local_env),
                    "--map", str(local_map),
                    "--vault-env", str(self.vault_env),
                    "--write-dir", str(self.out_dir),
                ]
            )
        self.assertEqual(rc, 0)
        self.assertEqual(
            fetcher.parse_env_file(self.out_dir / "backend.env")["POSTGRES_URL"],
            "postgresql://wikime:p%40ss%2Fw%3Aord%2B123@wikime-postgres:5433/wikime?sslmode=require",
        )

    def test_qdrant_cloud_provider_isolates_targets_and_rejects_qdrant_target(self) -> None:
        self.assertEqual(fetcher.get_qdrant_provider({}), "local")
        self.assertEqual(fetcher.get_qdrant_provider({"QDRANT_PROVIDER": "CLOUD"}), "cloud")
        with self.assertRaises(ValueError):
            fetcher.get_qdrant_provider({"QDRANT_PROVIDER": "selfhosted"})

        qdrant_cloud_url = "https://80f72bc9-d7d3-4801-a148-8d0f9b1136fa.ap-northeast-2-0.aws.cloud.qdrant.io"
        cloud_env = self._write_neon_base_env(
            [
                "QDRANT_ENABLED=true",
                "QDRANT_PROVIDER=cloud",
                f"QDRANT_URL={qdrant_cloud_url}",
                "QDRANT_COLLECTION_NAME=wikime_memories_v1_2048",
                "EMBEDDING_DIMENSION=2048",
                "GOOGLE_OAUTH_ENABLED=true",
                "GOOGLE_CLIENT_ID=1234567890-test.apps.googleusercontent.com",
                "GOOGLE_REDIRECT_URI=https://wikime.dev/api/v1/auth/oauth/google/callback",
            ]
        )

        synthetic_qdrant_key = "qdrant-cloud-secret-value-001"
        secrets = self._neon_vault_secrets()
        secrets.update(
            {
                "alpha-home-01-wikime-google-client-secret": _b64("GOCSPX-cloud-test-secret"),
                "alpha-home-01-wikime-qdrant-01": _b64(synthetic_qdrant_key),
            }
        )
        fake_oci, calls = _make_fake_oci(secrets)
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()

        neon_cloud_map = self.root / "neon-cloud-map.json"
        neon_cloud_map.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "vault_id_env": "OCI_VAULT_OCID",
                    "region_env": "OCI_REGION",
                    "secrets": {
                        "NEON_APP_PASSWORD": {
                            "secret_name": "alpha-home-01-wikime-neon-app-password",
                            "required": "when:POSTGRES_PROVIDER=neon",
                            "targets": ["backend", "worker"],
                        },
                        "NEON_MIGRATE_PASSWORD": {
                            "secret_name": "alpha-home-01-wikime-neon-migrate-password",
                            "required": "when:POSTGRES_PROVIDER=neon",
                            "targets": ["migrate"],
                        },
                        "JWT_SECRET": {
                            "secret_name": "alpha-home-01-wikime-jwt-secret",
                            "required": "always",
                            "targets": ["backend", "worker"],
                        },
                        "OWNER_PASSWORD_HASH": {
                            "secret_name": "alpha-home-01-wikime-owner-password-hash",
                            "required": "when_nonempty:OWNER_EMAIL",
                            "targets": ["migrate"],
                        },
                        "RESEND_API_KEY": {
                            "secret_name": "alpha-home-01-wikime-resend-api-key",
                            "required": "when:RESEND_ENABLED=true",
                            "targets": ["backend", "worker"],
                        },
                        "GOOGLE_CLIENT_SECRET": {
                            "secret_name": "alpha-home-01-wikime-google-client-secret",
                            "required": "when:GOOGLE_OAUTH_ENABLED=true",
                            "targets": ["backend"],
                        },
                        "QDRANT_API_KEY": {
                            "secret_name": "alpha-home-01-wikime-qdrant-01",
                            "required": "when:QDRANT_ENABLED=true",
                            "targets": ["migrate", "backend", "ai", "knowledge_worker"],
                        },
                        "NVIDIA_API_KEY": {
                            "secret_name": "alpha-home-01-wikime-nvidia-api-key",
                            "required": "when:AI_ENABLED=true",
                            "targets": ["ai", "knowledge_worker"],
                        },
                        "AI_INTERNAL_TOKEN": {
                            "secret_name": "alpha-home-01-wikime-ai-internal-token",
                            "required": "when:AI_ENABLED=true",
                            "targets": ["backend", "ai"],
                        },
                    },
                    "derived": {
                        "POSTGRES_URL": {
                            "type": "postgres_url",
                            "port_default": 5432,
                            "app_password_key": "NEON_APP_PASSWORD",
                            "migrate_password_key": "NEON_MIGRATE_PASSWORD",
                            "sslmode_default": "verify-full",
                            "targets": ["migrate", "backend", "worker", "ai", "knowledge_worker"],
                        }
                    },
                    "secret_keys": [
                        "NEON_APP_PASSWORD",
                        "NEON_MIGRATE_PASSWORD",
                        "POSTGRES_URL",
                        "JWT_SECRET",
                        "OWNER_PASSWORD_HASH",
                        "RESEND_API_KEY",
                        "GOOGLE_CLIENT_SECRET",
                        "QDRANT_API_KEY",
                        "NVIDIA_API_KEY",
                        "AI_INTERNAL_TOKEN",
                    ],
                    "web_allowed_keys": ["PORT", "NODE_ENV", "PUBLIC_WEB_URL"],
                }
            ),
            encoding="utf-8",
        )

        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
            rc = fetcher.main(
                [
                    "--base-env", str(cloud_env),
                    "--map", str(neon_cloud_map),
                    "--vault-env", str(self.vault_env),
                    "--write-dir", str(self.out_dir),
                ]
            )

        self.assertEqual(rc, 0, stderr_buf.getvalue())
        self.assertIn(
            ("alpha-home-01-wikime-qdrant-01", "ocid1.vault.oc1.ap-mumbai-1.testvault"),
            calls["gets"],
        )
        self.assertNotIn(synthetic_qdrant_key, stdout_buf.getvalue() + stderr_buf.getvalue())

        # Local container target env files must NOT be emitted in neon + cloud mode
        self.assertFalse((self.out_dir / "postgres.env").exists())
        self.assertFalse((self.out_dir / "qdrant.env").exists())

        for target_name in ("migrate.env", "backend.env", "ai.env", "knowledge_worker.env"):
            env_map = fetcher.parse_env_file(self.out_dir / target_name)
            self.assertEqual(env_map.get("QDRANT_API_KEY"), synthetic_qdrant_key, target_name)
            self.assertEqual(env_map.get("QDRANT_PROVIDER"), "cloud", target_name)
            self.assertEqual(env_map.get("QDRANT_URL"), qdrant_cloud_url, target_name)

        for excluded_name in ("worker.env", "web.env"):
            env_path = self.out_dir / excluded_name
            env_map = fetcher.parse_env_file(env_path)
            self.assertNotIn("QDRANT_API_KEY", env_map, excluded_name)
            self.assertNotIn("QDRANT_PROVIDER", env_map, excluded_name)
            self.assertNotIn("QDRANT_URL", env_map, excluded_name)
            self.assertNotIn(synthetic_qdrant_key, env_path.read_text(encoding="utf-8"), excluded_name)

        # --target qdrant is rejected cleanly in cloud mode without calling OCI
        q_out = self.root / "cloud-qdrant-target-out"
        fake_oci_q, calls_q = _make_fake_oci(secrets)
        err_q = io.StringIO()
        with mock.patch.dict(sys.modules, {"oci": fake_oci_q}), redirect_stderr(err_q):
            rc_q = fetcher.main(
                [
                    "--base-env", str(cloud_env),
                    "--map", str(neon_cloud_map),
                    "--vault-env", str(self.vault_env),
                    "--target", "qdrant",
                    "--write-dir", str(q_out),
                ]
            )
        self.assertEqual(rc_q, 1)
        self.assertIn("QDRANT_PROVIDER=cloud", err_q.getvalue())
        self.assertEqual(calls_q["gets"], [])
        self.assertFalse(q_out.exists())

        # Invalid QDRANT_PROVIDER fails closed
        bad_q_env = self.root / "bad-qdrant-provider.env"
        bad_q_env.write_text("QDRANT_PROVIDER=managed\n", encoding="utf-8")
        err_bad = io.StringIO()
        with mock.patch.dict(sys.modules, {"oci": fake_oci_q}), redirect_stderr(err_bad):
            rc_bad = fetcher.main(
                [
                    "--base-env", str(bad_q_env),
                    "--map", str(neon_cloud_map),
                    "--vault-env", str(self.vault_env),
                    "--check-only",
                ]
            )
        self.assertEqual(rc_bad, 1)
        self.assertIn("QDRANT_PROVIDER", err_bad.getvalue())

    def test_redis_and_resend_webhook_env_scoping(self) -> None:
        base_env = self._write_neon_base_env(
            [
                "REDIS_ENABLED=true",
                "REDIS_URL=redis://wikime-redis:6379/0",
                "RESEND_WEBHOOK_ENABLED=false",
            ]
        )
        neon_map = self._write_neon_map(cutover=True, include_ai=True)
        secrets = self._neon_vault_secrets()
        secrets.update(
            {
                "alpha-home-01-wikime-nvidia-api-key": _b64("nvapi-test-key-01"),
                "alpha-home-01-wikime-ai-internal-token": _b64("ai-internal-tok-01"),
                "alpha-home-01-wikime-qdrant-api-key": _b64("qdrant-key-01"),
            }
        )
        fake_oci, _ = _make_fake_oci(secrets)

        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stdout(io.StringIO()):
            rc = fetcher.main(
                [
                    "--base-env", str(base_env),
                    "--map", str(neon_map),
                    "--vault-env", str(self.vault_env),
                    "--write-dir", str(self.out_dir),
                ]
            )
        self.assertEqual(rc, 0)

        backend_env = fetcher.parse_env_file(self.out_dir / "backend.env")
        worker_env = fetcher.parse_env_file(self.out_dir / "worker.env")
        kw_env = fetcher.parse_env_file(self.out_dir / "knowledge_worker.env")
        ai_env = fetcher.parse_env_file(self.out_dir / "ai.env")
        migrate_env = fetcher.parse_env_file(self.out_dir / "migrate.env")
        web_env = fetcher.parse_env_file(self.out_dir / "web.env")

        for target_env in (backend_env, worker_env, kw_env, ai_env):
            self.assertEqual(target_env.get("REDIS_ENABLED"), "true")
            self.assertEqual(target_env.get("REDIS_URL"), "redis://wikime-redis:6379/0")

        for non_redis_env in (migrate_env, web_env):
            self.assertNotIn("REDIS_ENABLED", non_redis_env)
            self.assertNotIn("REDIS_URL", non_redis_env)

        self.assertEqual(backend_env.get("RESEND_WEBHOOK_ENABLED"), "false")
        for non_webhook_env in (worker_env, kw_env, ai_env, migrate_env, web_env):
            self.assertNotIn("RESEND_WEBHOOK_ENABLED", non_webhook_env)

    def test_when_any_cloudflare_token_required_for_rerank_only_and_worker_excludes_models(self) -> None:
        rule = "when_any:EMBEDDING_PROVIDER=cloudflare,RERANK_PROVIDER=cloudflare"
        self.assertTrue(
            fetcher.evaluate_required(
                rule,
                {"EMBEDDING_PROVIDER": "nvidia-nim", "RERANK_PROVIDER": "cloudflare"},
            )
        )
        self.assertTrue(
            fetcher.evaluate_required(
                rule,
                {"EMBEDDING_PROVIDER": "cloudflare", "RERANK_PROVIDER": "nvidia-nim"},
            )
        )
        self.assertFalse(
            fetcher.evaluate_required(
                rule,
                {"EMBEDDING_PROVIDER": "nvidia-nim", "RERANK_PROVIDER": "nvidia-nim"},
            )
        )

        base_env = self._write_neon_base_env(
            [
                "QDRANT_ENABLED=true",
                "QDRANT_PROVIDER=cloud",
                "QDRANT_URL=https://qdrant.example.invalid",
                "AI_ENABLED=true",
                "KNOWLEDGE_RAG_ENABLED=true",
                "EMBEDDING_PROVIDER=nvidia-nim",
                "RERANK_PROVIDER=cloudflare",
                "EVERYDAY_MODEL=nvidia/nemotron-3.5-lightning-30b-a3b",
                "REASONING_MODEL=nvidia/nemotron-3.5-super-vl-120b-a12b",
                "INTENT_CLASSIFIER_MODEL=nvidia/nemotron-3.5-lightning-30b-a3b",
                "KNOWLEDGE_WORKER_IDLE_POLL_SECONDS=360",
                "RERANK_SCORE_FORMAT=probability",
            ]
        )
        neon_map = self._write_neon_map(cutover=True, include_ai=True)
        data = json.loads(neon_map.read_text(encoding="utf-8"))
        data["secrets"]["CLOUDFLARE_API_TOKEN"] = {
            "secret_name": "alpha-home-01-wikime-cloudflare-api-token",
            "required": rule,
            "targets": ["ai", "knowledge_worker"],
        }
        data["secret_keys"].append("CLOUDFLARE_API_TOKEN")
        neon_map.write_text(json.dumps(data), encoding="utf-8")

        secrets = self._neon_vault_secrets()
        secrets.update(
            {
                "alpha-home-01-wikime-nvidia-api-key": _b64("nvapi-test-key-01"),
                "alpha-home-01-wikime-ai-internal-token": _b64("ai-internal-tok-01"),
                "alpha-home-01-wikime-qdrant-api-key": _b64("qdrant-key-01"),
                "alpha-home-01-wikime-cloudflare-api-token": _b64("cf-tok-01"),
            }
        )
        fake_oci, _ = _make_fake_oci(secrets)

        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stdout(io.StringIO()):
            rc = fetcher.main(
                [
                    "--base-env", str(base_env),
                    "--map", str(neon_map),
                    "--vault-env", str(self.vault_env),
                    "--write-dir", str(self.out_dir),
                ]
            )
        self.assertEqual(rc, 0)
        worker_env = fetcher.parse_env_file(self.out_dir / "worker.env")
        ai_env = fetcher.parse_env_file(self.out_dir / "ai.env")
        kw_env = fetcher.parse_env_file(self.out_dir / "knowledge_worker.env")
        for excluded_key in (
            "EVERYDAY_MODEL",
            "REASONING_MODEL",
            "INTENT_CLASSIFIER_MODEL",
            "KNOWLEDGE_WORKER_IDLE_POLL_SECONDS",
            "RERANK_SCORE_FORMAT",
            "CLOUDFLARE_API_TOKEN",
        ):
            self.assertNotIn(excluded_key, worker_env)
        self.assertEqual(ai_env.get("CLOUDFLARE_API_TOKEN"), "cf-tok-01")
        self.assertEqual(kw_env.get("CLOUDFLARE_API_TOKEN"), "cf-tok-01")

    def test_modal_qwen3_secret_scoping_worker_exclusions_and_local_pg_derivation(self) -> None:
        modal_config_values = {
            "EMBEDDING_API_BASE_URL": "https://example.modal.run",
            "EMBEDDING_MODEL_VERSION": "qwen3-embedding-0.6b-v1",
            "EMBEDDING_QUERY_INSTRUCTION": "Instruct: Retrieve relevant memories",
            "EMBEDDING_REQUEST_TIMEOUT_SECONDS": "30",
            "EMBEDDING_MAX_BATCH_SIZE": "32",
            "RERANK_API_BASE_URL": "https://example.modal.run",
            "RERANK_MODEL_VERSION": "qwen3-reranker-0.6b-v1",
            "RERANK_QUERY_INSTRUCTION": "Instruct: Judge relevance",
            "RERANK_REQUEST_TIMEOUT_SECONDS": "45",
            "RERANK_SCORING_METHOD": "yes_no_logits",
            "RERANK_THRESHOLD_VERSION": "v1",
            "RERANK_PREWARM_ENABLED": "true",
            "RERANK_PREWARM_TIMEOUT_SECONDS": "60",
            "MAX_RERANK_CANDIDATES": "20",
            "AI_REQUEST_TIMEOUT_SECONDS": "120",
            "AI_STREAM_TIMEOUT_SECONDS": "180",
        }
        base_lines = [
            "POSTGRES_PROVIDER=local",
            "POSTGRES_DB=wikime",
            "POSTGRES_USER=wikime",
            "PUBLIC_WEB_URL=https://wikime.dev",
            "RESEND_ENABLED=true",
            "RESEND_FROM_EMAIL=WikiMe <no-reply@wikime.dev>",
            "GOOGLE_OAUTH_ENABLED=false",
            "GITHUB_OAUTH_ENABLED=false",
            "OWNER_EMAIL=owner@wikime.dev",
            "DOMAIN=wikime.dev",
            "WEB_HOST_PORT=3001",
            "BACKEND_HOST_PORT=8100",
            "AI_ENABLED=true",
            "KNOWLEDGE_RAG_ENABLED=true",
            "QDRANT_ENABLED=true",
            "QDRANT_PROVIDER=cloud",
            "QDRANT_URL=https://qdrant.example.invalid",
            "EMBEDDING_PROVIDER=modal-qwen3",
            "RERANK_PROVIDER=modal-qwen3",
        ]
        base_lines.extend(f"{k}={v}" for k, v in modal_config_values.items())
        modal_base_env = self.root / "prod-modal-local-pg.env"
        modal_base_env.write_text("\n".join(base_lines) + "\n", encoding="utf-8")

        modal_map = self._write_local_map(include_ai=True)
        map_data = json.loads(modal_map.read_text(encoding="utf-8"))
        map_data["secrets"]["EMBEDDING_API_KEY"] = {
            "secret_name": "alpha-home-01-wikime-embedding-api-key",
            "required": "when:EMBEDDING_PROVIDER=modal-qwen3",
            "targets": ["ai", "knowledge_worker"],
        }
        map_data["secrets"]["RERANK_API_KEY"] = {
            "secret_name": "alpha-home-01-wikime-rerank-api-key",
            "required": "when:RERANK_PROVIDER=modal-qwen3",
            "targets": ["ai"],
        }
        map_data["secret_keys"].extend(["EMBEDDING_API_KEY", "RERANK_API_KEY"])
        modal_map.write_text(json.dumps(map_data), encoding="utf-8")

        secrets = dict(self.valid_secrets)
        secrets.update(
            {
                "alpha-home-01-wikime-nvidia-api-key": _b64("nvapi-modal-test-01"),
                "alpha-home-01-wikime-ai-internal-token": _b64("ai-internal-modal-01"),
                "alpha-home-01-wikime-qdrant-api-key": _b64("qdrant-modal-01"),
                "alpha-home-01-wikime-embedding-api-key": _b64("embed-modal-secret-01"),
                "alpha-home-01-wikime-rerank-api-key": _b64("rerank-modal-secret-01"),
            }
        )
        fake_oci, _ = _make_fake_oci(secrets)

        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
            rc = fetcher.main(
                [
                    "--base-env", str(modal_base_env),
                    "--map", str(modal_map),
                    "--vault-env", str(self.vault_env),
                    "--write-dir", str(self.out_dir),
                ]
            )
        self.assertEqual(rc, 0, stderr_buf.getvalue())
        combined_out = stdout_buf.getvalue() + stderr_buf.getvalue()
        for sensitive in ("embed-modal-secret-01", "rerank-modal-secret-01", "p@ss/w:ord+123"):
            self.assertNotIn(sensitive, combined_out)

        expected_dsn = "postgresql://wikime:p%40ss%2Fw%3Aord%2B123@wikime-postgres:5432/wikime"
        ai_env = fetcher.parse_env_file(self.out_dir / "ai.env")
        kw_env = fetcher.parse_env_file(self.out_dir / "knowledge_worker.env")
        backend_env = fetcher.parse_env_file(self.out_dir / "backend.env")
        worker_env = fetcher.parse_env_file(self.out_dir / "worker.env")
        migrate_env = fetcher.parse_env_file(self.out_dir / "migrate.env")
        web_env = fetcher.parse_env_file(self.out_dir / "web.env")
        postgres_env = fetcher.parse_env_file(self.out_dir / "postgres.env")

        # Local Postgres derivation and postgres.env population
        self.assertEqual(postgres_env.get("POSTGRES_PASSWORD"), "p@ss/w:ord+123")
        self.assertEqual(postgres_env.get("POSTGRES_USER"), "wikime")
        self.assertEqual(postgres_env.get("POSTGRES_DB"), "wikime")
        self.assertNotIn("EMBEDDING_API_KEY", postgres_env)
        self.assertNotIn("RERANK_API_KEY", postgres_env)
        for target_env in (backend_env, worker_env, migrate_env, ai_env, kw_env):
            self.assertEqual(target_env.get("POSTGRES_URL"), expected_dsn)

        # EMBEDDING_API_KEY -> ai + knowledge_worker only; RERANK_API_KEY -> ai only
        self.assertEqual(ai_env.get("EMBEDDING_API_KEY"), "embed-modal-secret-01")
        self.assertEqual(kw_env.get("EMBEDDING_API_KEY"), "embed-modal-secret-01")
        self.assertEqual(ai_env.get("RERANK_API_KEY"), "rerank-modal-secret-01")
        self.assertNotIn("RERANK_API_KEY", kw_env)
        for non_target in (backend_env, worker_env, migrate_env, web_env):
            self.assertNotIn("EMBEDDING_API_KEY", non_target)
            self.assertNotIn("RERANK_API_KEY", non_target)

        # All new Modal/retrieval/timeout config keys excluded from worker.env
        for cfg_key, cfg_val in modal_config_values.items():
            self.assertNotIn(cfg_key, worker_env)
            self.assertEqual(ai_env.get(cfg_key), cfg_val)

        # When providers are not modal-qwen3, conditional Modal secrets are skipped
        cf_base_env = self.root / "prod-cf.env"
        cf_base_env.write_text(
            modal_base_env.read_text(encoding="utf-8").replace(
                "EMBEDDING_PROVIDER=modal-qwen3", "EMBEDDING_PROVIDER=cloudflare"
            ).replace(
                "RERANK_PROVIDER=modal-qwen3", "RERANK_PROVIDER=cloudflare"
            ),
            encoding="utf-8",
        )
        no_modal_secrets = dict(secrets)
        no_modal_secrets.pop("alpha-home-01-wikime-embedding-api-key")
        no_modal_secrets.pop("alpha-home-01-wikime-rerank-api-key")
        fake_oci_cf, calls_cf = _make_fake_oci(no_modal_secrets)
        cf_out = self.root / "cf-out"
        with mock.patch.dict(sys.modules, {"oci": fake_oci_cf}), redirect_stdout(io.StringIO()):
            rc_cf = fetcher.main(
                [
                    "--base-env", str(cf_base_env),
                    "--map", str(modal_map),
                    "--vault-env", str(self.vault_env),
                    "--write-dir", str(cf_out),
                ]
            )
        self.assertEqual(rc_cf, 0)
        fetched_cf = [name for name, _ in calls_cf["gets"]]
        self.assertNotIn("alpha-home-01-wikime-embedding-api-key", fetched_cf)
        self.assertNotIn("alpha-home-01-wikime-rerank-api-key", fetched_cf)


if __name__ == "__main__":
    unittest.main()
