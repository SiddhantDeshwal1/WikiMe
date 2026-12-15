# Plan: `V1_047` — Enable Live AI, Uploads & Hybrid RAG Retrieval (v1 Production Rollout)

- **Task ID:** `V1_047`
- **Author/Assignee:** `@siddhantdeshwal1`
- **Target Scope:** v1 live AI layer, file/note upload ingestion, Qdrant Cloud indexing, and hybrid RAG retrieval (`/chat` SSE), keeping `KNOWLEDGE_ACCURACY_V2_ENABLED=False` (`V1_044` Phase 12 gate remains blocked separately).

## Phase 1 — Wire OCI Vault Map, Ansible Configuration & Docs
- [x] Verify `infra/scripts/fetch-oci-secrets.py`, `infra/ansible/playbooks/templates/prod.env.j2`, and `infra/scripts/deploy.sh` target/env contracts for `NVIDIA_API_KEY` and `AI_INTERNAL_TOKEN`
- [x] Add `NVIDIA_API_KEY` (`alpha-home-01-wikime-nvidia-api-key`, `when:AI_ENABLED=true`, `targets: ["ai", "knowledge_worker"]`) and `AI_INTERNAL_TOKEN` (`alpha-home-01-wikime-ai-internal-token`, `when:AI_ENABLED=true`, `targets: ["backend", "ai"]`) to `infra/config/oci-secrets.json` (`secrets` + `secret_keys`)
- [x] Reconcile Nemotron 3.5 models (`nvidia/nemotron-3.5-super-vl-120b-a12b`, `nvidia/nemotron-3.5-embed-1b`, `nvidia/nemotron-3.5-rerank-1b`) and enable `wikime_ai_enabled: "true"` + `wikime_knowledge_rag_enabled: "true"` in `infra/ansible/group_vars/all/main.yml`
- [x] Update active secret and rollout documentation (`docs/authentication/vault.md`, `infra/README.md`) to reflect `AI_ENABLED=true` and `KNOWLEDGE_RAG_ENABLED=true` while preserving `KNOWLEDGE_ACCURACY_V2_ENABLED=False`

## Phase 2 — Local Verification & Readiness Checks
- [x] Run infra validation & tests (`validate-oci-secrets-map.py`, `test_oci_naming.py`, `test_fetch_oci_secrets.py`, `test_pull_deploy.sh`, `test_deploy_oci_vault.sh`, `bash -n`, `diff -u AGENTS.md GEMINI.md`)
- [x] Run service test suites (`wikime-db` 164/164 PG18, `wikime-backend` 163/163 PG18, `wikime-ai` 513 passed / 23 env-skipped, `wikime-web` lint/typecheck/format/213 unit tests)
- [x] Verify NVIDIA NIM readiness (`services/wikime-ai/scripts/check_nvidia_readiness.py`) — verified live inside `wikime-ai` on `alpha-home-01` (`all_ok: true`, all 7 Nemotron 3.5 role probes passed)

## Phase 3 — Feature-Grouped Commits, Push & CI Monitoring
- [x] Complete `GIT.md` / `SPRINT.md` / `docs/PROGRESS.md` governance steps via `git-commit` workflow and create clean feature-grouped commits (`GENAI=YES`)
- [x] Push to `origin/main` and watch `.github/workflows/ci-deploy.yml` until all test jobs and dual-arch GHCR `:production` image builds pass

## Phase 4 — Production Host Rollout & End-to-End Verification (`alpha-home-01`)
- [x] Sync `alpha-home-01` configuration (`prod.env`, `oci-secrets.json`, `Caddyfile`, `wikime-redis.container`, `/opt/wikime/bin/*`) and verify host OCI Vault readiness (`fetch-oci-secrets.py --check-only` passed all 9 secrets)
- [x] Confirm `wikime-db-migrate` (`ensure-qdrant` `wikime_memories_v1_2048`), `wikime-redis`, `wikime-ai`, `wikime-knowledge-worker`, `wikime-backend`, and `wikime-web` are healthy (`/readyz` HTTP 200 on backend & AI)
- [x] Verify end-to-end live pipeline: HTTPS login -> upload `.txt` -> worker `AWAITING_REVIEW` -> confirm (`INDEXED`) -> `/chat` hybrid RAG streaming Q&A with `[E1]` citation + negative grounding `no_answer` -> cleanup
