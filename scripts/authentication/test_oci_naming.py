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
            "alpha-home-01-wikime-resend-webhook-secret",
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
            "alpha-home-01-wikime-qdrant-01",
            "alpha-home-01-wikime-neon-app-password",
            "alpha-home-01-wikime-neon-migrate-password",
            "alpha-postgres-01-neon-owner-password",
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

    def test_accepts_valid_neon_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            map_file = tmp_dir / "oci-secrets-neon.json"
            main_yml = tmp_dir / "main.yml"

            main_yml.write_text('wikime_postgres_provider: "neon"\n', encoding="utf-8")
            map_data = {
                "schema_version": 1,
                "vault_id_env": "OCI_VAULT_OCID",
                "region_env": "OCI_REGION",
                "secrets": {
                    "NEON_APP_PASSWORD": {
                        "secret_name": "alpha-home-01-wikime-neon-app-password",
                        "required": "when:POSTGRES_PROVIDER=neon",
                        "targets": ["backend", "worker", "ai", "knowledge_worker"],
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
                ],
                "web_allowed_keys": ["PORT", "NODE_ENV", "PUBLIC_WEB_URL"],
            }
            map_file.write_text(json.dumps(map_data), encoding="utf-8")

            validator.validate_mapping(map_file, main_yml)

            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                rc = validator.main(["--map", str(map_file), "--main-yml", str(main_yml)])
            self.assertEqual(rc, 0, stderr_buf.getvalue())
            self.assertIn("OK: validated 3 active OCI secret(s)", stdout_buf.getvalue())

    def test_rejects_mismatched_postgres_provider_and_insecure_neon_derived(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            map_file = tmp_dir / "oci-secrets-neon.json"
            main_yml = tmp_dir / "main.yml"

            # Mismatched wikime_postgres_provider ("local" vs when:POSTGRES_PROVIDER=neon)
            main_yml.write_text('wikime_postgres_provider: "local"\n', encoding="utf-8")
            map_data = {
                "schema_version": 1,
                "vault_id_env": "OCI_VAULT_OCID",
                "region_env": "OCI_REGION",
                "secrets": {
                    "POSTGRES_PASSWORD": {
                        "secret_name": "alpha-home-01-wikime-postgres-password",
                        "required": "when:POSTGRES_PROVIDER=local",
                        "targets": ["migrate", "backend", "worker", "postgres"],
                    },
                    "NEON_APP_PASSWORD": {
                        "secret_name": "alpha-home-01-wikime-neon-app-password",
                        "required": "when:POSTGRES_PROVIDER=neon",
                        "targets": ["backend", "worker"],
                    },
                },
                "derived": {
                    "POSTGRES_URL": {
                        "type": "postgres_url",
                        "targets": ["migrate", "backend", "worker", "ai", "knowledge_worker"],
                    }
                },
                "secret_keys": ["POSTGRES_PASSWORD", "NEON_APP_PASSWORD", "POSTGRES_URL"],
                "web_allowed_keys": ["PORT"],
            }
            map_file.write_text(json.dumps(map_data), encoding="utf-8")
            with self.assertRaises(ValueError) as ctx:
                validator.validate_mapping(map_file, main_yml)
            self.assertIn("wikime_postgres_provider", str(ctx.exception))

            # Neon active, but insecure sslmode_default, postgres target, and leaked role targets
            main_yml.write_text('wikime_postgres_provider: "neon"\n', encoding="utf-8")
            bad_neon = {
                "schema_version": 1,
                "vault_id_env": "OCI_VAULT_OCID",
                "region_env": "OCI_REGION",
                "secrets": {
                    "NEON_APP_PASSWORD": {
                        "secret_name": "alpha-home-01-wikime-neon-app-password",
                        "required": "when:POSTGRES_PROVIDER=neon",
                        "targets": ["backend", "worker", "migrate", "qdrant"],
                    },
                    "NEON_MIGRATE_PASSWORD": {
                        "secret_name": "alpha-home-01-wikime-neon-migrate-password",
                        "required": "when:POSTGRES_PROVIDER=neon",
                        "targets": ["migrate", "ai"],
                    },
                },
                "derived": {
                    "POSTGRES_URL": {
                        "type": "postgres_url",
                        "sslmode_default": "disable",
                        "targets": ["migrate", "backend", "worker", "postgres"],
                    }
                },
                "secret_keys": ["NEON_APP_PASSWORD", "NEON_MIGRATE_PASSWORD", "POSTGRES_URL"],
                "web_allowed_keys": ["PORT"],
            }
            map_file.write_text(json.dumps(bad_neon), encoding="utf-8")
            with self.assertRaises(ValueError) as ctx_bad:
                validator.validate_mapping(map_file, main_yml)
            err_text = str(ctx_bad.exception)
            self.assertIn("sslmode_default", err_text)
            self.assertIn("postgres", err_text)
            self.assertIn("NEON_APP_PASSWORD", err_text)
            self.assertIn("NEON_MIGRATE_PASSWORD", err_text)

    def test_accepts_valid_qdrant_cloud_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            map_file = tmp_dir / "oci-secrets-qdrant-cloud.json"
            main_yml = tmp_dir / "main.yml"

            main_yml.write_text(
                'wikime_qdrant_enabled: "true"\n'
                'wikime_qdrant_provider: "cloud"\n'
                'wikime_qdrant_url: "https://80f72bc9-d7d3-4801-a148-8d0f9b1136fa.ap-northeast-2-0.aws.cloud.qdrant.io"\n',
                encoding="utf-8",
            )
            map_data = {
                "schema_version": 1,
                "vault_id_env": "OCI_VAULT_OCID",
                "region_env": "OCI_REGION",
                "secrets": {
                    "QDRANT_API_KEY": {
                        "secret_name": "alpha-home-01-wikime-qdrant-01",
                        "required": "when:QDRANT_ENABLED=true",
                        "targets": ["migrate", "backend", "ai", "knowledge_worker"],
                    }
                },
                "derived": {},
                "secret_keys": ["QDRANT_API_KEY"],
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

            # Backward-compatible when wikime_qdrant_provider is omitted (defaults to 'local')
            main_yml.write_text('wikime_qdrant_enabled: "true"\n', encoding="utf-8")
            map_data["secrets"]["QDRANT_API_KEY"]["required"] = "when:QDRANT_PROVIDER=local"
            map_data["secrets"]["QDRANT_API_KEY"]["targets"] = ["qdrant", "migrate", "ai"]
            map_file.write_text(json.dumps(map_data), encoding="utf-8")
            validator.validate_mapping(map_file, main_yml)

    def test_rejects_qdrant_cloud_local_target_and_non_https_url(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            map_file = tmp_dir / "oci-secrets-qdrant-bad.json"
            main_yml = tmp_dir / "main.yml"

            # Cloud mode with non-https URL and local 'qdrant' target
            main_yml.write_text(
                'wikime_qdrant_enabled: "true"\n'
                'wikime_qdrant_provider: "cloud"\n'
                'wikime_qdrant_url: "http://wikime-qdrant:6333"\n',
                encoding="utf-8",
            )
            bad_map = {
                "schema_version": 1,
                "vault_id_env": "OCI_VAULT_OCID",
                "region_env": "OCI_REGION",
                "secrets": {
                    "QDRANT_API_KEY": {
                        "secret_name": "alpha-home-01-wikime-qdrant-01",
                        "required": "when:QDRANT_ENABLED=true",
                        "targets": ["qdrant", "migrate", "backend", "ai", "knowledge_worker"],
                    }
                },
                "derived": {},
                "secret_keys": ["QDRANT_API_KEY"],
                "web_allowed_keys": ["PORT"],
            }
            map_file.write_text(json.dumps(bad_map), encoding="utf-8")

            with self.assertRaises(ValueError) as ctx:
                validator.validate_mapping(map_file, main_yml)
            err_text = str(ctx.exception)
            self.assertIn("https://", err_text)
            self.assertIn("qdrant", err_text)

            # Cloud mode with QDRANT_ENABLED=true but missing QDRANT_API_KEY
            main_yml.write_text(
                'wikime_qdrant_enabled: "true"\n'
                'wikime_qdrant_provider: "cloud"\n'
                'wikime_qdrant_url: "https://80f72bc9-d7d3-4801-a148-8d0f9b1136fa.ap-northeast-2-0.aws.cloud.qdrant.io"\n',
                encoding="utf-8",
            )
            missing_qdrant_key_map = {
                "schema_version": 1,
                "vault_id_env": "OCI_VAULT_OCID",
                "region_env": "OCI_REGION",
                "secrets": {
                    "JWT_SECRET": {
                        "secret_name": "alpha-home-01-wikime-jwt-secret",
                        "required": "always",
                        "targets": ["backend", "worker"],
                    }
                },
                "derived": {},
                "secret_keys": ["JWT_SECRET"],
                "web_allowed_keys": ["PORT"],
            }
            map_file.write_text(json.dumps(missing_qdrant_key_map), encoding="utf-8")
            with self.assertRaises(ValueError) as ctx_missing:
                validator.validate_mapping(map_file, main_yml)
            self.assertIn("QDRANT_API_KEY", str(ctx_missing.exception))

            # Invalid wikime_qdrant_provider value
            main_yml.write_text('wikime_qdrant_provider: "hosted"\n', encoding="utf-8")
            with self.assertRaises(ValueError) as ctx_prov:
                validator.validate_mapping(map_file, main_yml)
            self.assertIn("wikime_qdrant_provider", str(ctx_prov.exception))

    def test_when_any_required_rule_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            map_file = tmp_path / "oci-secrets.json"
            main_yml = tmp_path / "main.yml"
            mapping = {
                "schema_version": 1,
                "vault_id_env": "OCI_VAULT_OCID",
                "region_env": "OCI_REGION",
                "secrets": {
                    "CLOUDFLARE_API_TOKEN": {
                        "secret_name": "alpha-home-01-wikime-cloudflare-api-token",
                        "required": "when_any:EMBEDDING_PROVIDER=cloudflare,RERANK_PROVIDER=cloudflare",
                        "targets": ["ai", "knowledge_worker"],
                    }
                },
                "derived": {},
                "secret_keys": ["CLOUDFLARE_API_TOKEN"],
                "web_allowed_keys": [],
            }
            map_file.write_text(json.dumps(mapping), encoding="utf-8")

            main_yml.write_text(
                'wikime_embedding_provider: "nvidia-nim"\n'
                'wikime_rerank_provider: "cloudflare"\n',
                encoding="utf-8",
            )
            validator.validate_mapping(map_file, main_yml)

            main_yml.write_text(
                'wikime_embedding_provider: "nvidia-nim"\n'
                'wikime_rerank_provider: "nvidia-nim"\n',
                encoding="utf-8",
            )
            with self.assertRaises(ValueError) as ctx_inactive:
                validator.validate_mapping(map_file, main_yml)
            self.assertIn("CLOUDFLARE_API_TOKEN", str(ctx_inactive.exception))

    def test_modal_qwen3_conditional_rule_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            map_file = tmp_path / "oci-secrets-modal.json"
            main_yml = tmp_path / "main.yml"
            mapping = {
                "schema_version": 1,
                "vault_id_env": "OCI_VAULT_OCID",
                "region_env": "OCI_REGION",
                "secrets": {
                    "EMBEDDING_API_KEY": {
                        "secret_name": "alpha-home-01-wikime-embedding-api-key",
                        "required": "when:EMBEDDING_PROVIDER=modal-qwen3",
                        "targets": ["ai", "knowledge_worker"],
                    },
                    "RERANK_API_KEY": {
                        "secret_name": "alpha-home-01-wikime-rerank-api-key",
                        "required": "when:RERANK_PROVIDER=modal-qwen3",
                        "targets": ["ai"],
                    },
                },
                "derived": {},
                "secret_keys": ["EMBEDDING_API_KEY", "RERANK_API_KEY"],
                "web_allowed_keys": ["PORT", "NODE_ENV"],
            }
            map_file.write_text(json.dumps(mapping), encoding="utf-8")

            main_yml.write_text(
                'wikime_embedding_provider: "modal-qwen3"\n'
                'wikime_rerank_provider: "modal-qwen3"\n',
                encoding="utf-8",
            )
            validator.validate_mapping(map_file, main_yml)

            main_yml.write_text(
                'wikime_embedding_provider: "cloudflare"\n'
                'wikime_rerank_provider: "cloudflare"\n',
                encoding="utf-8",
            )
            with self.assertRaises(ValueError) as ctx_inactive:
                validator.validate_mapping(map_file, main_yml)
            err_text = str(ctx_inactive.exception)
            self.assertIn("EMBEDDING_API_KEY", err_text)
            self.assertIn("RERANK_API_KEY", err_text)


if __name__ == "__main__":
    unittest.main()
