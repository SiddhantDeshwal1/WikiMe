#!/usr/bin/env bash
# Read-only OCI Vault secret verification wrapper for alpha-home-01 and local checks.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

HOST_FETCH_SCRIPT="/opt/wikime/bin/fetch-oci-secrets.py"
HOST_BASE_ENV="/opt/wikime/env/prod.env"
HOST_MAP_FILE="/opt/wikime/config/oci-secrets.json"
HOST_VAULT_ENV="/opt/wikime/env/oci-vault.env"

REPO_FETCH_SCRIPT="${REPO_ROOT}/infra/scripts/fetch-oci-secrets.py"
REPO_MAP_FILE="${REPO_ROOT}/infra/config/oci-secrets.json"

usage() {
  cat <<'EOF'
Usage:
  check-host-secrets.sh
      On alpha-home-01 (when /opt/wikime/bin/fetch-oci-secrets.py and
      /opt/wikime/env/prod.env exist), runs --check-only against /opt/wikime paths.

  check-host-secrets.sh --base-env <path> [--vault-env <path>] [--map <path>] [options...]
      Delegates --check-only to /opt/wikime/bin/fetch-oci-secrets.py (if present)
      or infra/scripts/fetch-oci-secrets.py using the supplied flags.
EOF
}

for arg in "$@"; do
  case "${arg}" in
    -h|--help)
      usage
      exit 0
      ;;
  esac
done

if [[ $# -eq 0 ]]; then
  if [[ -f "${HOST_FETCH_SCRIPT}" && -f "${HOST_BASE_ENV}" ]]; then
    exec python3 "${HOST_FETCH_SCRIPT}" \
      --base-env "${HOST_BASE_ENV}" \
      --map "${HOST_MAP_FILE}" \
      --vault-env "${HOST_VAULT_ENV}" \
      --check-only
  fi

  echo "ERROR: Host layout not found (${HOST_FETCH_SCRIPT} / ${HOST_BASE_ENV}) and no arguments were provided." >&2
  usage >&2
  exit 1
fi

if [[ -f "${HOST_FETCH_SCRIPT}" ]]; then
  FETCH_SCRIPT="${HOST_FETCH_SCRIPT}"
  if [[ -f "${HOST_MAP_FILE}" ]]; then
    DEFAULT_MAP="${HOST_MAP_FILE}"
  else
    DEFAULT_MAP="${REPO_MAP_FILE}"
  fi
else
  FETCH_SCRIPT="${REPO_FETCH_SCRIPT}"
  DEFAULT_MAP="${REPO_MAP_FILE}"
fi

has_map=0
has_check_only=0
for arg in "$@"; do
  case "${arg}" in
    --map|--map=*)
      has_map=1
      ;;
    --check-only)
      has_check_only=1
      ;;
  esac
done

EXTRA_ARGS=()
if [[ "${has_map}" -eq 0 ]]; then
  EXTRA_ARGS+=(--map "${DEFAULT_MAP}")
fi
if [[ "${has_check_only}" -eq 0 ]]; then
  EXTRA_ARGS+=(--check-only)
fi

if ((${#EXTRA_ARGS[@]} > 0)); then
  exec python3 "${FETCH_SCRIPT}" "${EXTRA_ARGS[@]}" "$@"
else
  exec python3 "${FETCH_SCRIPT}" "$@"
fi
