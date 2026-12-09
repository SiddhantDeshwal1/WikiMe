# Authentication & OCI Vault Validation Scripts

This directory holds validation and host-check wrappers for WikiMe's OCI Vault secret mapping.

## Ownership & Boundaries

- **Operator-only write tools (`oci-secret-add` and admin mutation scripts):** Live strictly on the operator's laptop/workstation. There is intentionally no server-side or repository implementation for creating, updating, or rotating OCI Vault secrets—production compute hosts only hold read-only Instance Principal access.
- **Production secret fetcher:** Remains in `infra/scripts/fetch-oci-secrets.py` (deployed by Ansible to `/opt/wikime/bin/fetch-oci-secrets.py`) so Ansible playbooks, systemd Quadlets, pull-deploy automation, and CI tests remain stable.
- **Validation & check wrappers (`scripts/authentication/`):**
  - `validate-oci-secrets-map.py` — Validates OCI secret naming conventions and verifies `infra/config/oci-secrets.json` only maps active secrets consistent with `infra/ansible/group_vars/all/main.yml`.
  - `check-host-secrets.sh` — Read-only `--check-only` wrapper that prefers `/opt/wikime/bin/fetch-oci-secrets.py` with `/opt/wikime` paths on `alpha-home-01`, or delegates passed flags (`--base-env`, `--vault-env`, etc.) to `infra/scripts/fetch-oci-secrets.py`.
  - `test_oci_naming.py` — `unittest` suite covering OCI secret naming rules and validating the live `infra/config/oci-secrets.json` mapping.
