# Git Commit Summary — [V1_033] Phase 3 Prep (Disable Inactive AI/Qdrant Flags)

- **Task ID & Title:** `[V1_033]` Cloud Database Migration (Neon PostgreSQL) & Store Governance
- **Changes Summary:**
  - Set `wikime_ai_enabled: "false"` and `wikime_qdrant_enabled: "false"` in `infra/ansible/group_vars/all/main.yml` so Phase 3 PostgreSQL cutover runs without requiring unprovisioned `V1_032` RAG/Qdrant secrets.
  - Removed inactive `NVIDIA_API_KEY`, `AI_INTERNAL_TOKEN`, and `QDRANT_API_KEY` entries from `infra/config/oci-secrets.json` per the active-only rule (`5` active secrets validated).
  - Updated `infra/scripts/test_fetch_oci_secrets.py` so fixture-based AI/Qdrant and `local`-provider tests use self-contained temp maps (`_write_local_map`) while `test_live_map_google_oauth_enabled_when_configured` adapts cleanly across `local` and `neon`.
- **Files Touched / Created:**
  - `infra/ansible/group_vars/all/main.yml`
  - `infra/config/oci-secrets.json`
  - `infra/scripts/test_fetch_oci_secrets.py`
  - `docs/history/GIT_V1_033_phase3_prep.md`
- **Verification:**
  - `validate-oci-secrets-map.py` (`5` active secrets OK)
  - `test_oci_naming.py` (`8/8` OK), `test_fetch_oci_secrets.py` (`19/19` OK), `test_pull_deploy.sh` (`6/6` OK), `test_deploy_oci_vault.sh` (`9/9` OK), `bootstrap.yml --syntax-check` OK
