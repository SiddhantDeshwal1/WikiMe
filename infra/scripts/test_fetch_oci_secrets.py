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


if __name__ == "__main__":
    unittest.main()
