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

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_write_scoped_envs_and_zero_secret_leakage(self) -> None:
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
                        str(MAP_PATH),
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
                        str(MAP_PATH),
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
                        str(MAP_PATH),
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
                        str(MAP_PATH),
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
        fake_oci, calls = _make_fake_oci(self.valid_secrets)
        record = self.root / "versions.json"
        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stdout(io.StringIO()):
            rc = fetcher.main([
                "--base-env", str(self.base_env), "--map", str(MAP_PATH),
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
                "--base-env", str(self.base_env), "--map", str(MAP_PATH),
                "--vault-env", str(self.vault_env), "--write-dir", str(self.out_dir),
                "--pin-versions", str(record),
            ])
            self.assertEqual(rc, 0)
        self.assertEqual(len(calls["gets"]), 8)

    def test_postgres_target_does_not_read_unrelated_secrets(self) -> None:
        only_postgres = {"alpha-home-01-wikime-postgres-password": self.valid_secrets[
            "alpha-home-01-wikime-postgres-password"]}
        fake_oci, calls = _make_fake_oci(only_postgres)
        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stdout(io.StringIO()):
            rc = fetcher.main([
                "--base-env", str(self.base_env), "--map", str(MAP_PATH),
                "--vault-env", str(self.vault_env), "--write-dir", str(self.out_dir),
                "--target", "postgres",
            ])
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls["gets"]), 1)
        self.assertEqual(sorted(p.name for p in self.out_dir.iterdir()), ["postgres.env"])
        self.assertEqual(fetcher.parse_env_file(self.out_dir / "postgres.env")["POSTGRES_PASSWORD"],
                         "p@ss/w:ord+123")

    def test_rejects_missing_pinned_version_before_writing(self) -> None:
        record = self.root / "versions.json"
        record.write_text("{}", encoding="utf-8")
        fake_oci, _ = _make_fake_oci(self.valid_secrets)
        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stderr(io.StringIO()):
            rc = fetcher.main([
                "--base-env", str(self.base_env), "--map", str(MAP_PATH),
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
        mapping = json.loads(MAP_PATH.read_text(encoding="utf-8"))
        mapping.setdefault("secrets", {})["GOOGLE_CLIENT_SECRET"] = {
            "secret_name": "alpha-home-01-wikime-google-client-secret",
            "required": "when:GOOGLE_OAUTH_ENABLED=true",
            "targets": ["backend"],
        }
        secret_keys = list(mapping.get("secret_keys") or [])
        if "GOOGLE_CLIENT_SECRET" not in secret_keys:
            secret_keys.append("GOOGLE_CLIENT_SECRET")
        mapping["secret_keys"] = secret_keys
        map_file = self.root / "oci-secrets-google.json"
        map_file.write_text(json.dumps(mapping), encoding="utf-8")
        return map_file

    def _assert_google_oauth_enabled_scoped_to_backend(
        self, map_path: Path, out_dir: Path
    ) -> None:
        google_env = self._write_google_oauth_base_env()
        synthetic_google_secret = "GOCSPX-synthetic-unit-test-secret-01"
        secrets = dict(self.valid_secrets)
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

        for non_backend in ("worker.env", "migrate.env", "postgres.env", "web.env"):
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
        self, map_path: Path, out_dir: Path
    ) -> None:
        google_env = self._write_google_oauth_base_env()
        fake_oci, _ = _make_fake_oci(dict(self.valid_secrets))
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
        if "GOOGLE_CLIENT_SECRET" not in (live_map.get("secrets") or {}):
            self.skipTest("live oci-secrets.json does not yet declare GOOGLE_CLIENT_SECRET")
        self._assert_google_oauth_enabled_scoped_to_backend(MAP_PATH, self.root / "live-out")
        self._assert_google_oauth_enabled_missing_secret_fails_closed(
            MAP_PATH, self.root / "live-missing-out"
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
                        "--map", str(MAP_PATH),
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
        only_qdrant = {"alpha-home-01-wikime-qdrant-api-key": _b64("qdrant-only-key")}
        fake_oci, calls = _make_fake_oci(only_qdrant)
        with mock.patch.dict(sys.modules, {"oci": fake_oci}), redirect_stdout(io.StringIO()):
            rc = fetcher.main(
                [
                    "--base-env", str(ai_base_env),
                    "--map", str(MAP_PATH),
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
                    "--map", str(MAP_PATH),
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


if __name__ == "__main__":
    unittest.main()
