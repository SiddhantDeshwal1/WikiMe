# GIT Change Summary — V1_053 (Audit Remediation: Backup Hardening, Reranker Validation & Doc Sync)

- **Task ID & Title:** `[V1_053]` WikiMe Master Execution — Audit Remediation (Findings 1–7)
- **Commit Type:** `fix(ops)` (`GENAI=YES`)
- **Timestamp:** `2026-12-20 21:50:00 IST`

## Changes Summary
- **Backup reproducibility & security (Findings 1–3):**
  - Tracked `infra/scripts/neon-backup-dataops.py` with verified `tmpfs` enforcement (`/proc/mounts` check; fails closed if unavailable), streaming `pg_dump | gpg --encrypt` pipe (zero plaintext dump written to disk, in-memory `plaintext_sha256`), post-upload streaming `get_object` download + SHA-256 verification, paginated `list_objects`, and strict `--retain >= 1` guard.
  - Added tracked Ansible templates `infra/ansible/playbooks/templates/wikime-neon-backup.{service,timer}.j2` wired in `infra/ansible/playbooks/bootstrap.yml` and `infra/ansible/group_vars/all/main.yml`.
  - Applied OCI Object Lifecycle policy `expire-noncurrent-backup-versions-30d` on `alpha-database-backups` (`wikime/neon/`, 30-day expiry for non-current versions).
  - Added pure stdlib unit suite `infra/scripts/test_neon_backup_dataops.py` (`6/6` passed).
- **Cloudflare reranker hardening (Finding 6):**
  - Updated `services/wikime-ai/app/providers/cloudflare.py` to strictly reject non-integer/bool/float/negative/out-of-range/duplicate/omitted IDs and scores outside `[0.0, 1.0]` instead of coercing/clamping.
  - Added 9 parametrized malformed-response tests in `services/wikime-ai/tests/test_cloudflare_provider.py`.
- **Documentation & plan reconciliation (Findings 4 & 7):**
  - Updated `docs/database/README.md`, `docs/database/neon-migration-runbook.md`, `docs/architecture/overview.md`, `services/wikime-ai/docs/ARCHITECTURE.md`, `services/wikime-ai/docs/ROADMAP.md`, `infra/README.md`, `docs/plans/ongoing/plan_v1_053_master_execution.md`, and `SPRINT.md` to reflect live Cloudflare `1,024`-dim retrieval (`wikime_memories_cf_bge_m3_1024`), preserved `wikime_memories_v1_2048` rollback, hardened DataOps backups, reconciled `Recovery P3`, and open Phase 7 / calibration / dry-run gates.

## Files Touched / Created
- `infra/scripts/neon-backup-dataops.py` (added)
- `infra/scripts/test_neon_backup_dataops.py` (added)
- `infra/ansible/playbooks/templates/wikime-neon-backup.service.j2` (added)
- `infra/ansible/playbooks/templates/wikime-neon-backup.timer.j2` (added)
- `infra/ansible/playbooks/bootstrap.yml`, `infra/ansible/group_vars/all/main.yml` (modified)
- `services/wikime-ai/app/providers/cloudflare.py` (modified)
- `services/wikime-ai/tests/test_cloudflare_provider.py` (modified)
- `docs/database/README.md`, `docs/database/neon-migration-runbook.md`, `docs/architecture/overview.md` (modified)
- `services/wikime-ai/docs/ARCHITECTURE.md`, `services/wikime-ai/docs/ROADMAP.md`, `infra/README.md` (modified)
- `docs/plans/ongoing/plan_v1_053_master_execution.md`, `SPRINT.md` (modified)

## Verification
- `python3 infra/scripts/test_neon_backup_dataops.py` -> `6/6 OK`
- `pytest services/wikime-ai/tests/test_cloudflare_provider.py test_outage_fts_fallback.py test_intent_dispatcher.py test_v2_answer_composer.py` -> `44 passed in 37.23s`
- `ruff check` on all touched Python files -> `All checks passed!`
- `validate-oci-secrets-map.py` -> `11/11 OK`
- `test_oci_naming.py` -> `10/10 OK`
- `test_fetch_oci_secrets.py` -> `21/21 OK`
- `test_deploy_oci_vault.sh` -> `12/12 PASS`
- `test_pull_deploy.sh` -> `8/8 PASS`
- OCI lifecycle rule `expire-noncurrent-backup-versions-30d` -> `is-enabled: true`
