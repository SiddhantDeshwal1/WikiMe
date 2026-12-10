#!/usr/bin/env python3
"""Unit tests for OCI secret naming rules and active mapping validation."""

from __future__ import annotations

import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent
VALIDATOR_PATH = SCRIPT_DIR / "validate-oci-secrets-map.py"
LIVE_MAP_PATH = REPO_ROOT / "infra" / "config" / "oci-secrets.json"
LIVE_MAIN_YML_PATH = REPO_ROOT / "infra" / "ansible" / "group_vars" / "all" / "main.yml"

spec = importlib.util.spec_from_file_location("validate_oci_secrets_map", VALIDATOR_PATH)
assert spec is not None and spec.loader is not None
validator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validator)


class OciNamingTests(unittest.TestCase):
    def test_valid_secret_names(self) -> None:
        valid_names = [
            "alpha-global-nvidia-api-key",
            "alpha-global-gemini-api-key",
            "alpha-global-openai-api-key",
            "alpha-home-01-wikime-postgres-password",
            "alpha-home-01-wikime-jwt-secret",
            "alpha-home-01-wikime-owner-password-hash",
            "alpha-home-01-wikime-resend-api-key",
            "alpha-db-01-postgres-password",
            "alpha-db-01-mongodb-password",
            "alpha-db-01-cassandra-password",
            "alpha-db-01-qdrant-api-key",
            "alpha-db-01-redis-password",
            "alpha-db-01-elasticsearch-password",
            "alpha-home-01-wikime-google-client-secret",
            "alpha-home-01-wikime-github-client-secret",
            "alpha-home-01-wikime-nvidia-api-key",
            "alpha-home-01-wikime-ai-internal-token",
            "alpha-home-01-wikime-qdrant-api-key",
        ]
        for name in valid_names:
            with self.subTest(name=name):
                validator.validate_secret_name(name)

    def test_invalid_secret_names(self) -> None:
        invalid_names = [
            "",
            "global-nvidia-api-key",
            "alpha-home-server-wikime-google-client-secret",
            "alpha-server-01-wikime-jwt-secret",
            "Alpha_Upper",
            "alpha-home-01-wikime-jwt--secret",
            "alpha-home-01-wikime-jwt secret",
            "alpha-home-1-wikime-jwt-secret",
            "alpha-home-01-wikime-postgres-pass",
            "alpha-home-01-wikime-jwt-secret-v2",
            "alpha-home-01-wikime-jwt-secret-v1",
        ]
        for name in invalid_names:
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    validator.validate_secret_name(name)

    def test_live_mapping_passes_validation(self) -> None:
        validator.validate_mapping(LIVE_MAP_PATH, LIVE_MAIN_YML_PATH)

        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
            rc = validator.main([])
        self.assertEqual(rc, 0, stderr_buf.getvalue())
        self.assertIn("OK:", stdout_buf.getvalue())

    def test_rejects_inactive_feature_flag_secret(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            map_file = tmp_dir / "oci-secrets.json"
            main_yml = tmp_dir / "main.yml"

            main_yml.write_text(
                'wikime_resend_enabled: "true"\nwikime_google_oauth_enabled: "false"\n',
                encoding="utf-8",
            )
            map_data = json.loads(LIVE_MAP_PATH.read_text(encoding="utf-8"))
            map_data["secrets"]["GOOGLE_CLIENT_SECRET"] = {
                "secret_name": "alpha-home-01-wikime-google-client-secret",
                "required": "when:GOOGLE_OAUTH_ENABLED=true",
                "targets": ["backend"],
            }
            if "GOOGLE_CLIENT_SECRET" not in map_data["secret_keys"]:
                map_data["secret_keys"].append("GOOGLE_CLIENT_SECRET")
            map_file.write_text(json.dumps(map_data), encoding="utf-8")

            with self.assertRaises(ValueError) as ctx:
                validator.validate_mapping(map_file, main_yml)
            self.assertIn("GOOGLE_CLIENT_SECRET", str(ctx.exception))
            self.assertIn("wikime_google_oauth_enabled", str(ctx.exception))

            stderr_buf = io.StringIO()
            with redirect_stderr(stderr_buf):
                rc = validator.main(["--map", str(map_file), "--main-yml", str(main_yml)])
            self.assertEqual(rc, 1)
            self.assertIn("ERROR:", stderr_buf.getvalue())

    def test_accepts_active_google_oauth_secret(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            map_file = tmp_dir / "oci-secrets.json"
            main_yml = tmp_dir / "main.yml"

            main_yml.write_text('wikime_google_oauth_enabled: "true"\n', encoding="utf-8")
            map_data = {
                "schema_version": 1,
                "vault_id_env": "OCI_VAULT_OCID",
                "region_env": "OCI_REGION",
                "secrets": {
                    "GOOGLE_CLIENT_SECRET": {
                        "secret_name": "alpha-home-01-wikime-google-client-secret",
                        "required": "when:GOOGLE_OAUTH_ENABLED=true",
                        "targets": ["backend"],
                    }
                },
                "derived": {},
                "secret_keys": ["GOOGLE_CLIENT_SECRET"],
                "web_allowed_keys": ["PORT", "NODE_ENV"],
            }
            map_file.write_text(json.dumps(map_data), encoding="utf-8")

            validator.validate_mapping(map_file, main_yml)

            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                rc = validator.main(["--map", str(map_file), "--main-yml", str(main_yml)])
            self.assertEqual(rc, 0, stderr_buf.getvalue())
            self.assertIn("OK: validated 1 active OCI secret(s)", stdout_buf.getvalue())

    def test_rejects_stale_secret_keys_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            map_file = tmp_dir / "oci-secrets.json"
            map_data = json.loads(LIVE_MAP_PATH.read_text(encoding="utf-8"))
            map_data["secret_keys"].append("GITHUB_CLIENT_SECRET")
            map_file.write_text(json.dumps(map_data), encoding="utf-8")

            with self.assertRaises(ValueError) as ctx:
                validator.validate_mapping(map_file, LIVE_MAIN_YML_PATH)
            self.assertIn("GITHUB_CLIENT_SECRET", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
