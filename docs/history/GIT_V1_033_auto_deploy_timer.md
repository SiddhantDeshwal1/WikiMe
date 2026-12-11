# Git Commit Summary — [V1_033] Fix 2-Minute Auto-Deploy Timer & Neon Service Unit

- **Task ID & Title:** `[V1_033]` Cloud Database Migration (Neon PostgreSQL) & Store Governance
- **Changes Summary:**
  - Fixed `infra/ansible/playbooks/templates/wikime-auto-deploy.service.j2` so `After=network-online.target` and `Wants=network-online.target` stay on separate lines when `wikime_postgres_provider` is `neon` (eliminating `Failed to add dependency on network-online.targetWants=network-online.target`).
  - Added `OnActiveSec={{ wikime_auto_deploy_interval }}` to `infra/ansible/playbooks/templates/wikime-auto-deploy.timer.j2` so restarting `wikime-auto-deploy.timer` after a cutover or bootstrap schedules its 2-minute polling loop immediately instead of remaining `active (elapsed)` with `Trigger: n/a`.
  - Updated `docs/architecture/servers.md` to document `OnActiveSec=2min` on `wikime-auto-deploy.timer`.
- **Files Touched / Created:**
  - `infra/ansible/playbooks/templates/wikime-auto-deploy.service.j2`
  - `infra/ansible/playbooks/templates/wikime-auto-deploy.timer.j2`
  - `docs/architecture/servers.md`
  - `docs/history/GIT_V1_033_auto_deploy_timer.md`
- **Verification:**
  - `validate-oci-secrets-map.py` (`6` active secrets OK), `test_oci_naming.py` (`8/8` OK), `test_fetch_oci_secrets.py` (`19/19` OK), `test_pull_deploy.sh` (`6/6` OK), `test_deploy_oci_vault.sh` (`9/9` OK), and `ansible-playbook -i infra/ansible/inventory/hosts.example.yml infra/ansible/playbooks/bootstrap.yml --syntax-check`.
  - Applied `bootstrap.yml` on `alpha-home-01` (`ok=51 changed=3 failed=0`), verified automatic 2-minute timer execution pulling & deploying `e64bbc2` (`V1_034`) live to `https://wikime.dev`, and verified subsequent recurring 2-minute poll execution.
