# Git Commit Summary — `V1_013` Live Host & Caddy Deployment Fixes

- **Task:** `V1_013` (Frontend Auth MVP & Oracle Linux Deployment — Live VPS Bootstrap & Auto-Deploy Fixes)
- **Commit Type:** `fix(infra)`
- **Author:** `@siddhantdeshwal1` (`GENAI=YES`)

## Modified Files
- `infra/scripts/healthcheck.sh`: Updated the synthetic invalid-login health probe email from `healthcheck-probe@invalid.local` (rejected with `422` by Pydantic `EmailStr` `.local` validation) to `healthcheck-probe@wikime.dev` so backend health probes receive the expected `401` JSON response.
- `infra/scripts/deploy.sh`: Added `podman_detached()` closing lock FD `9` (`exec 9>&- 2>/dev/null || true`) before `exec podman "$@"` when starting or running detached containers so `conmon` / `rootlessport` never inherit `/opt/wikime/releases/deploy.lock` and stall `flock`.
- `infra/ansible/playbooks/templates/Caddyfile.j2`: Appended `import /etc/caddy/conf.d/*.caddy` so existing host Caddy virtual hosts (`/etc/caddy/conf.d/mailox.caddy`) remain active alongside `wikime.dev`.
- `infra/ansible/playbooks/templates/wikime-auto-deploy.service.j2`: Added `KillMode=process` under `[Service]` so systemd does not kill detached `podman run -d` containers when the oneshot auto-deploy service finishes.
- `infra/ansible/playbooks/bootstrap.yml`: Added SELinux context restoration (`restorecon -R {{ wikime_caddy_log_dir }}`) and ran `caddy validate` as `become_user: caddy` to prevent root-owned `/var/log/caddy/wikime-access.log` files from blocking `caddy.service`.
- `SPRINT.md`: Updated completion timestamp after live verification.

## Verification
- `shellcheck` on all infra shell scripts: passed.
- `ansible-lint playbooks/bootstrap.yml` (`production` profile): passed (`0 failure(s), 0 warning(s)`).
- `./infra/scripts/test_pull_deploy.sh`: 3/3 scenarios passed.
- Live VPS bootstrap (`ansible-playbook playbooks/bootstrap.yml`) and consecutive `wikime-auto-deploy.service` runs: passed; `https://wikime.dev` (`login`, `/healthz`, `/api/healthz`, `/api/v1/auth/{login,me,refresh,logout}`) and `https://mailox.me` verified live returning `200` / expected JSON.
