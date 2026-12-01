# Git Commit Summary — [V1_013] Native Dual-Arch CI & Pull-Based Zero-SSH Deployment

## Task ID & Title
- `[V1_013]` Frontend Auth MVP & Oracle Linux Deployment (CI Speedup + Zero-SSH Pull Deploy)

## Changes Summary
1. **CI/CD (`.github/workflows/ci-deploy.yml`):**
   - Replaced sequential QEMU multi-arch build with a 6-job native parallel matrix (`ubuntu-latest` for `linux/amd64` + `ubuntu-24.04-arm` for `linux/arm64`) followed by `publish-manifests` (`docker buildx imagetools create` promoting `:sha-<sha>`, `:production`, `:latest` + SLSA provenance attestations).
   - Added job `timeout-minutes` and workflow `concurrency`; removed the SSH `deploy-production` job completely.
2. **Pull-Based VPS Auto-Deploy (`infra/scripts/pull-deploy.sh`, `test_pull_deploy.sh`):**
   - Added 2-minute GHCR poller resolving `:production` `@sha256:...` digests and invoking health-gated `deploy.sh` only when digests change or active containers are stopped.
   - Added automated shell unit tests (`infra/scripts/test_pull_deploy.sh`).
3. **Ansible & Quadlet Systemd (`infra/ansible/`):**
   - Added rootless Quadlet `wikime-postgres.container.j2`, `wikime-auto-deploy.{service,timer}.j2`, `/healthz` routing in `Caddyfile.j2`, `DOMAIN`/`GHCR_OWNER` in `prod.env.j2`, and optional SSH/GHCR credentials for public GHCR + zero-SSH deployments.
   - Updated `infra/README.md`, `SPRINT.md`, and `docs/PROGRESS.md`.

## Verification
- `infra/scripts/test_pull_deploy.sh`: 3/3 scenarios passed.
- `shellcheck infra/scripts/*.sh`: passed (0 issues).
- `ansible-playbook --syntax-check` & `ansible-lint` (`production` profile): passed (0 failures, 0 warnings).
- `.github/workflows/ci-deploy.yml` YAML validation: passed.
