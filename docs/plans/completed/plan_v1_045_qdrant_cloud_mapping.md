# Plan: `V1_045` — Qdrant Cloud Vector Store & OCI Vault Mapping

## Goal
Map the provisioned Qdrant Cloud instance (`https://80f72bc9-d7d3-4801-a148-8d0f9b1136fa.ap-northeast-2-0.aws.cloud.qdrant.io`) and OCI Vault secret `alpha-home-01-wikime-qdrant-01` cleanly into `wikime-db` runtime config validation, OCI Vault secret mapping (`infra/config/oci-secrets.json`), Ansible (`main.yml`, `bootstrap.yml`, `prod.env.j2`), `fetch-oci-secrets.py`, `deploy.sh`, and documentation without touching production host state or enabling `KNOWLEDGE_ACCURACY_V2_ENABLED`.

## Phases
- [x] Phase 1 (`V1_045.1` — Secrets Mapping & Provider Support):
  - Add `wikime_qdrant_provider: "cloud"`, `wikime_qdrant_enabled: "true"`, and `wikime_qdrant_url` in `infra/ansible/group_vars/all/main.yml`; pass `QDRANT_PROVIDER` in `prod.env.j2`.
  - Add `QDRANT_API_KEY` (`secret_name: "alpha-home-01-wikime-qdrant-01"`, `required: "when:QDRANT_ENABLED=true"`, `targets: ["migrate", "backend", "ai", "knowledge_worker"]`) in `infra/config/oci-secrets.json` and `secret_keys`.
  - Update `scripts/authentication/validate-oci-secrets-map.py` and `infra/scripts/fetch-oci-secrets.py` to support `QDRANT_PROVIDER=local|cloud` (requiring `https://` + forbidding local `"qdrant"` container target in `cloud` mode; passing `QDRANT_API_KEY` to `migrate`/`backend`/`ai`/`knowledge_worker`).
- [x] Phase 2 (`V1_045.2` — Ansible & Deploy Script Cloud Mode):
  - Update `infra/ansible/playbooks/bootstrap.yml` and `infra/scripts/deploy.sh` so `QDRANT_PROVIDER=cloud` does NOT require or start a local `wikime-qdrant` container while `migrate` (`ensure-qdrant`), `backend`, `ai`, and `knowledge_worker` receive `QDRANT_URL` + `QDRANT_API_KEY`.
- [x] Phase 3 (`V1_045.3` — DB / Backend Compatibility & Tests):
  - Verify `QdrantVectorStore` (`services/wikime-db/wikime_db/vector_store.py`) and `wikime-backend` / `wikime-db-migrate` handle Qdrant Cloud `https://...` URLs cleanly without hardcoding local container assumptions, add automated unit tests covering `QDRANT_PROVIDER=cloud` in `infra/scripts/test_fetch_oci_secrets.py` + `validate-oci-secrets-map.py` + `QdrantVectorStore`, and verify all infra & Python tests.
- [x] Phase 4 (`V1_045.4` — Documentation & Governance):
  - Update `infra/README.md`, `docs/database/README.md`, `docs/authentication/vault.md`, `docs/PROGRESS.md`, `SPRINT.md`, and `docs/history/GIT_V1_045_QDRANT_CLOUD.md`.
