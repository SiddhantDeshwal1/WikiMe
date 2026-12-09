---
name: deploy-service
description: >-
  Use this skill whenever the user asks about CI/CD builds, GHCR image publishing,
  Ansible bootstrap, pull-deploy.sh, deploy.sh, Caddy routing, or production rollbacks
  on alpha-home-01.
---

# Service Deployment & Release Operations

## Canonical Documentation
Read the deployment and infrastructure docs before changing workflows, Ansible playbooks, or deploy scripts:
- Deployment guide: [`docs/deployment/README.md`](../../../docs/deployment/README.md)
- Infrastructure & VPS operations: [`infra/README.md`](../../../infra/README.md)
- CI/CD pipeline: [`.github/workflows/ci-deploy.yml`](../../../.github/workflows/ci-deploy.yml)
- Deployment & verification scripts:
  - [`infra/scripts/pull-deploy.sh`](../../../infra/scripts/pull-deploy.sh)
  - [`infra/scripts/deploy.sh`](../../../infra/scripts/deploy.sh)
  - [`infra/scripts/fetch-oci-secrets.py`](../../../infra/scripts/fetch-oci-secrets.py)
  - [`infra/scripts/healthcheck.sh`](../../../infra/scripts/healthcheck.sh)
  - [`scripts/authentication/check-host-secrets.sh`](../../../scripts/authentication/check-host-secrets.sh)

## Deployment Architecture Summary
1. **Zero-SSH Dual-Arch CI (`.github/workflows/ci-deploy.yml`):**
   - Runs `infra-check` and `prepare-source` (formatting + Trivy secret scan) on PRs and `main` pushes.
   - On `main` pushes, natively builds `linux/amd64` and `linux/arm64` images, publishes multi-arch `:production` manifests (`wikime-web`, `wikime-backend`, `wikime-db-migrate`) to GHCR, and attaches build provenance attestations with zero SSH secrets.
2. **Pull-Based Auto-Deploy on `alpha-home-01`:**
   - `wikime-auto-deploy.timer` triggers `wikime-auto-deploy.service` every 2 minutes -> `/opt/wikime/bin/pull-deploy.sh` -> `/opt/wikime/bin/deploy.sh` with immutable `@sha256:` image digests.
   - `deploy.sh` fetches required secrets via `/opt/wikime/bin/fetch-oci-secrets.py` into RAM-backed scoped `0600` env files, runs `migrate` and `seed-owner`, health-gates candidate containers (`127.0.0.1:18100`, `127.0.0.1:13001`), activates live containers (`wikime-backend` on `127.0.0.1:8100`, `wikime-web` on `127.0.0.1:3001`, `wikime-outbox-worker`) behind Caddy TLS, and rolls back to `/opt/wikime/releases/previous.env` on failure.
3. **Pre-Deploy Secret Check & Verification:**
   - Before controlled changes on `alpha-home-01`, verify OCI Vault readiness read-only via `bash scripts/authentication/check-host-secrets.sh` (or `fetch-oci-secrets.py --check-only`).
   - After modifying `infra/`, run `infra/scripts/test_fetch_oci_secrets.py`, `infra/scripts/test_pull_deploy.sh`, `infra/scripts/test_deploy_oci_vault.sh`, and `shellcheck` as defined in `ci-deploy.yml`.
