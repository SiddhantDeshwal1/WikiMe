# Git Commit Summary — [V1_013] Ansible Live Bootstrap Fixes

## Task ID & Title
- `[V1_013]` Frontend Auth MVP & Oracle Linux Deployment (Ansible Live Bootstrap Fixes)

## Changes Summary
- `infra/ansible/group_vars/all/main.yml`: Qualified `wikime_postgres_image` to `docker.io/library/postgres:16-alpine` so non-interactive Podman Quadlet systemd units resolve without TTY short-name prompts.
- `infra/ansible/playbooks/group_vars`: Added symlink `../group_vars` so `ansible-playbook playbooks/bootstrap.yml` resolves `group_vars/all/` consistently under both `inventory/hosts.yml` and `-i localhost,`.

## Verification
- `ansible-playbook --syntax-check playbooks/bootstrap.yml` & `ansible-lint playbooks/bootstrap.yml` (`production` profile): 0 failures, 0 warnings.
- Live VPS execution `ansible-playbook playbooks/bootstrap.yml --vault-password-file .vault_pass`: `ok=45, failed=0`.
