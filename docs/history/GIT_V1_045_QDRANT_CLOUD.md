# GIT Summary: `[V1_045]` Qdrant Cloud Vector Store & OCI Vault Mapping

- **Task ID & Title:** `[V1_045]` Qdrant Cloud Vector Store & OCI Vault Mapping (`alpha-home-01-wikime-qdrant-01`)
- **Branch:** `main` (local commit; not pushed to `origin/main`)
- **Changes Summary:**
  - Mapped OCI Vault secret `alpha-home-01-wikime-qdrant-01` -> `QDRANT_API_KEY` (`when:QDRANT_ENABLED=true`, `targets: ["migrate", "backend", "ai", "knowledge_worker"]`) in `infra/config/oci-secrets.json` and configured `wikime_qdrant_provider: "cloud"`, `wikime_qdrant_enabled: "true"`, and `wikime_qdrant_url: "https://80f72bc9-d7d3-4801-a148-8d0f9b1136fa.ap-northeast-2-0.aws.cloud.qdrant.io"` in `infra/ansible/group_vars/all/main.yml` and `prod.env.j2`.
  - Extended `scripts/authentication/validate-oci-secrets-map.py`, `infra/scripts/fetch-oci-secrets.py`, `infra/ansible/playbooks/bootstrap.yml`, and `infra/scripts/deploy.sh` to support `QDRANT_PROVIDER=local|cloud` (requiring `https://` and forbidding local `wikime-qdrant` container provisioning/waits in `cloud` mode).
  - Hardened `QdrantVectorStore.__init__`, `wikime-db/main.py`, and `wikime-backend/app/knowledge/service.py` URL/API-key normalization (`test_qdrant_cloud_config.py`) and updated `infra/README.md`, `docs/database/README.md`, `services/wikime-db/`, and `docs/authentication/vault.md`.
- **Verification:**
  - `python3 scripts/authentication/validate-oci-secrets-map.py`: `OK: validated 7 active OCI secret(s)`
  - `scripts/authentication` unittest: `10 tests OK`; `infra/scripts` unittest: `21 tests OK`
  - `test_deploy_oci_vault.sh` Scenarios 1–12 & `test_pull_deploy.sh` Scenarios 1–8: PASS
  - `wikime-db` `164 passed`, `wikime-backend` `163 passed`, `ruff check`: clean
