#!/usr/bin/env bash
# Health-gated, flock-locked rootless Podman deployment & automatic rollback script
# for WikiMe on Oracle Linux 9.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=./healthcheck.sh
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/healthcheck.sh"

# -----------------------------------------------------------------------------
# Configuration & Constants
# -----------------------------------------------------------------------------
DEPLOY_ROOT="${DEPLOY_ROOT:-/opt/wikime}"
RELEASES_DIR="${DEPLOY_ROOT}/releases"
ENV_FILE="${DEPLOY_ROOT}/env/prod.env"
OCI_VAULT_ENV_FILE="${OCI_VAULT_ENV_FILE:-${DEPLOY_ROOT}/env/oci-vault.env}"
OCI_SECRET_MAP_FILE="${OCI_SECRET_MAP_FILE:-${DEPLOY_ROOT}/config/oci-secrets.json}"
OCI_FETCH_SCRIPT="${OCI_FETCH_SCRIPT:-${SCRIPT_DIR}/fetch-oci-secrets.py}"
OPENBAO_ENV_FILE="${OPENBAO_ENV_FILE:-${DEPLOY_ROOT}/env/openbao.env}"
EFFECTIVE_ENV_FILE="$ENV_FILE"
BACKEND_ENV_FILE="$ENV_FILE"
WORKER_ENV_FILE="$ENV_FILE"
MIGRATE_ENV_FILE="$ENV_FILE"
WEB_ENV_FILE="$ENV_FILE"
AI_ENV_FILE="$ENV_FILE"
KNOWLEDGE_WORKER_ENV_FILE="$ENV_FILE"
RUNTIME_ENV_FILE=""
OPENBAO_TMP_DIR=""
OCI_TMP_DIR=""
OCI_OLD_TMP_DIR=""
OCI_VERSION_FILE=""
CURRENT_SECRETS_FILE="${CURRENT_SECRETS_FILE:-${DEPLOY_ROOT}/releases/current-secrets.json}"
LEGACY_ENV_FILE="${LEGACY_ENV_FILE:-}"
PREV_BACKEND_ENV_FILE=""
PREV_WORKER_ENV_FILE=""
PREV_WEB_ENV_FILE=""
PREV_AI_ENV_FILE=""
PREV_KNOWLEDGE_WORKER_ENV_FILE=""
DB_PASSWORD_ROTATED=0
OLD_DB_PASSWORD=""
BOOTSTRAP_VERSION_FILE="${DEPLOY_ROOT}/bootstrap.version"
LOGS_DIR="${DEPLOY_ROOT}/logs"
LOCK_FILE="${RELEASES_DIR}/deploy.lock"
CURRENT_ENV_FILE="${RELEASES_DIR}/current.env"
PREVIOUS_ENV_FILE="${RELEASES_DIR}/previous.env"

PODMAN_NETWORK="${PODMAN_NETWORK:-wikime-net}"
POSTGRES_CONTAINER="${POSTGRES_CONTAINER:-wikime-postgres}"
QDRANT_CONTAINER="${QDRANT_CONTAINER:-wikime-qdrant}"
REDIS_CONTAINER="${REDIS_CONTAINER:-wikime-redis}"
REDIS_IMAGE="${REDIS_IMAGE:-docker.io/library/redis:7.4-alpine}"
REDIS_MAXMEMORY="${REDIS_MAXMEMORY:-128mb}"
BACKEND_CONTAINER="${BACKEND_CONTAINER:-wikime-backend}"
WEB_CONTAINER="${WEB_CONTAINER:-wikime-web}"
WORKER_CONTAINER="${WORKER_CONTAINER:-wikime-outbox-worker}"
AI_CONTAINER="${AI_CONTAINER:-wikime-ai}"
KNOWLEDGE_WORKER_CONTAINER="${KNOWLEDGE_WORKER_CONTAINER:-wikime-knowledge-worker}"
BACKEND_CAND_CONTAINER="${BACKEND_CAND_CONTAINER:-wikime-backend-cand}"
WEB_CAND_CONTAINER="${WEB_CAND_CONTAINER:-wikime-web-cand}"
AI_CAND_CONTAINER="${AI_CAND_CONTAINER:-wikime-ai-cand}"

CANDIDATE_BACKEND_PORT="${CANDIDATE_BACKEND_PORT:-18100}"
CANDIDATE_WEB_PORT="${CANDIDATE_WEB_PORT:-13001}"
CANDIDATE_AI_PORT="${CANDIDATE_AI_PORT:-18080}"
BACKEND_HOST_PORT="${BACKEND_HOST_PORT:-}"
WEB_HOST_PORT="${WEB_HOST_PORT:-}"
AI_HOST_PORT="${AI_HOST_PORT:-}"
UPLOADS_VOLUME="${UPLOADS_VOLUME:-wikime_uploads_data}"
UPLOADS_MOUNT_PATH="${UPLOADS_MOUNT_PATH:-/var/lib/wikime/uploads}"
DOMAIN="${DOMAIN:-}"
POSTGRES_PROVIDER="${POSTGRES_PROVIDER:-}"
QDRANT_PROVIDER="${QDRANT_PROVIDER:-}"
PREV_POSTGRES_PROVIDER=""

MIN_FREE_KB="${MIN_FREE_KB:-2097152}"
EXPECTED_BOOTSTRAP_VERSION="1"

WEB_IMAGE="${WEB_IMAGE:-}"
BACKEND_IMAGE="${BACKEND_IMAGE:-}"
MIGRATE_IMAGE="${MIGRATE_IMAGE:-}"
AI_IMAGE="${AI_IMAGE:-}"

PREV_WEB_IMAGE=""
PREV_BACKEND_IMAGE=""
PREV_AI_IMAGE=""
CLEANUP_CANDIDATES=0
ROLLBACK_ARMED=0

# Ensure rootless Podman runtime directory is set for non-interactive SSH sessions.
if [[ -z "${XDG_RUNTIME_DIR:-}" ]]; then
  current_uid="$(id -u)"
  if [[ -d "/run/user/${current_uid}" ]]; then
    export XDG_RUNTIME_DIR="/run/user/${current_uid}"
  fi
fi

log() {
  printf '[%s] [deploy] %s\n' "$(date -u +"%Y-%m-%dT%H:%M:%SZ")" "$*"
}

err() {
  printf '[%s] [deploy] ERROR: %s\n' "$(date -u +"%Y-%m-%dT%H:%M:%SZ")" "$*" >&2
}

usage() {
  cat <<'EOF'
Usage:
  deploy.sh --web-image <ref@sha256:...> --backend-image <ref@sha256:...> --migrate-image <ref@sha256:...> --ai-image <ref@sha256:...>
  deploy.sh <web-image@sha256:...> <backend-image@sha256:...> <migrate-image@sha256:...> <ai-image@sha256:...>

Environment variables WEB_IMAGE, BACKEND_IMAGE, MIGRATE_IMAGE, and AI_IMAGE are also supported.
All image references must be immutable @sha256:<64-hex> digests.
EOF
}

validate_digest_ref() {
  local name="$1"
  local value="$2"
  if [[ -z "$value" ]]; then
    err "Missing required image reference: $name"
    return 1
  fi
  if [[ ! "$value" =~ ^[^[:space:]]+@sha256:[a-fA-F0-9]{64}$ ]]; then
    err "Invalid image reference for $name: '$value' (must be an immutable @sha256:<64-hex> digest)"
    return 1
  fi
}

parse_args() {
  local positional=()
  while [[ "$#" -gt 0 ]]; do
    case "$1" in
      --web-image)
        [[ "$#" -ge 2 ]] || { err "--web-image requires an argument"; return 1; }
        WEB_IMAGE="$2"
        shift 2
        ;;
      --backend-image)
        [[ "$#" -ge 2 ]] || { err "--backend-image requires an argument"; return 1; }
        BACKEND_IMAGE="$2"
        shift 2
        ;;
      --migrate-image)
        [[ "$#" -ge 2 ]] || { err "--migrate-image requires an argument"; return 1; }
        MIGRATE_IMAGE="$2"
        shift 2
        ;;
      --ai-image)
        [[ "$#" -ge 2 ]] || { err "--ai-image requires an argument"; return 1; }
        AI_IMAGE="$2"
        shift 2
        ;;
      -h|--help)
        usage
        exit 0
        ;;
      --)
        shift
        positional+=("$@")
        break
        ;;
      -*)
        err "Unknown option: $1"
        usage >&2
        return 1
        ;;
      *)
        positional+=("$1")
        shift
        ;;
    esac
  done

  if [[ "${#positional[@]}" -gt 0 ]]; then
    if [[ "${#positional[@]}" -eq 4 ]]; then
      WEB_IMAGE="${WEB_IMAGE:-${positional[0]}}"
      BACKEND_IMAGE="${BACKEND_IMAGE:-${positional[1]}}"
      MIGRATE_IMAGE="${MIGRATE_IMAGE:-${positional[2]}}"
      AI_IMAGE="${AI_IMAGE:-${positional[3]}}"
    elif [[ "${#positional[@]}" -eq 3 ]] && [[ -n "$AI_IMAGE" ]]; then
      WEB_IMAGE="${WEB_IMAGE:-${positional[0]}}"
      BACKEND_IMAGE="${BACKEND_IMAGE:-${positional[1]}}"
      MIGRATE_IMAGE="${MIGRATE_IMAGE:-${positional[2]}}"
    else
      err "Expected 0, 3 (with AI_IMAGE env), or 4 positional arguments (<web> <backend> <migrate> <ai>), got ${#positional[@]}"
      usage >&2
      return 1
    fi
  fi

  validate_digest_ref "WEB_IMAGE" "$WEB_IMAGE"
  validate_digest_ref "BACKEND_IMAGE" "$BACKEND_IMAGE"
  validate_digest_ref "MIGRATE_IMAGE" "$MIGRATE_IMAGE"
  validate_digest_ref "AI_IMAGE" "$AI_IMAGE"
}

read_env_key() {
  local file="$1"
  local key="$2"
  local line
  [[ -f "$file" ]] || return 0
  line="$(grep -E "^${key}=" "$file" | tail -n 1 || true)"
  if [[ -n "$line" ]]; then
    line="${line#*=}"
    line="${line%\"}"
    line="${line#\"}"
    line="${line%\'}"
    line="${line#\'}"
    printf '%s' "$line"
  fi
}

resolve_active_digest() {
  local container="$1"
  local env_key="$2"
  local val=""

  if [[ -f "$CURRENT_ENV_FILE" ]]; then
    val="$(read_env_key "$CURRENT_ENV_FILE" "$env_key")"
    if [[ "$val" =~ ^[^[:space:]]+@sha256:[a-fA-F0-9]{64}$ ]]; then
      printf '%s' "$val"
      return 0
    fi
  fi

  if podman container exists "$container" >/dev/null 2>&1; then
    val="$(podman inspect -f '{{.ImageName}}' "$container" 2>/dev/null || true)"
    if [[ "$val" =~ ^[^[:space:]]+@sha256:[a-fA-F0-9]{64}$ ]]; then
      printf '%s' "$val"
      return 0
    fi
    val="$(podman inspect -f '{{index .RepoDigests 0}}' "$container" 2>/dev/null || true)"
    if [[ "$val" =~ ^[^[:space:]]+@sha256:[a-fA-F0-9]{64}$ ]]; then
      printf '%s' "$val"
      return 0
    fi
  fi

  printf ''
}

capture_container_logs() {
  local log_file="$1"
  shift
  mkdir -p "$LOGS_DIR"
  {
    printf '=== Failure log captured at %s ===\n' "$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
    local cname
    for cname in "$@"; do
      printf '\n--- Container: %s ---\n' "$cname"
      if podman container exists "$cname" >/dev/null 2>&1; then
        podman inspect -f 'Image={{.ImageName}} Status={{.State.Status}} ExitCode={{.State.ExitCode}}' "$cname" 2>&1 || true
        podman logs --tail 200 "$cname" 2>&1 || true
      else
        printf '(container does not exist)\n'
      fi
    done
  } > "$log_file"
  chmod 600 "$log_file" || true
  err "Captured container logs to $log_file"
}

podman_detached() {
  # Close lock FD 9 in detached container children so conmon/rootlessport never hold deploy.lock open.
  (
    exec 9>&- 2>/dev/null || true
    exec podman "$@"
  )
}

cleanup_runtime_env() {
  if [[ -n "${OCI_OLD_TMP_DIR:-}" ]] && [[ -d "$OCI_OLD_TMP_DIR" ]]; then
    rm -rf "$OCI_OLD_TMP_DIR"
    OCI_OLD_TMP_DIR=""
  fi
  if [[ -n "${OCI_TMP_DIR:-}" ]] && [[ -d "$OCI_TMP_DIR" ]]; then
    rm -rf "$OCI_TMP_DIR"
    OCI_TMP_DIR=""
  fi
  if [[ -n "${OPENBAO_TMP_DIR:-}" ]] && [[ -d "$OPENBAO_TMP_DIR" ]]; then
    rm -rf "$OPENBAO_TMP_DIR"
    OPENBAO_TMP_DIR=""
  fi
  if [[ -n "${RUNTIME_ENV_FILE:-}" ]] && [[ -f "$RUNTIME_ENV_FILE" ]]; then
    rm -f "$RUNTIME_ENV_FILE"
    RUNTIME_ENV_FILE=""
  fi
}

select_ephemeral_tmp_base() {
  if [[ -n "${XDG_RUNTIME_DIR:-}" ]] && [[ -d "$XDG_RUNTIME_DIR" ]] && [[ -w "$XDG_RUNTIME_DIR" ]]; then
    printf '%s' "$XDG_RUNTIME_DIR"
  elif [[ -d "/dev/shm" ]] && [[ -w "/dev/shm" ]]; then
    printf '%s' "/dev/shm"
  else
    return 1
  fi
}

resolve_oci_vault_env_files() {
  local oci_enabled="${OCI_VAULT_ENABLED:-}"
  if [[ -z "$oci_enabled" ]] && [[ -f "$OCI_VAULT_ENV_FILE" ]]; then
    oci_enabled="$(read_env_key "$OCI_VAULT_ENV_FILE" "OCI_VAULT_ENABLED")"
  fi
  oci_enabled="${oci_enabled,,}"
  if [[ "$oci_enabled" != "true" ]]; then
    return 1
  fi

  if ! command -v python3 >/dev/null 2>&1; then
    err "'python3' is required when OCI_VAULT_ENABLED=true."
    return 2
  fi
  if [[ ! -f "$OCI_FETCH_SCRIPT" ]]; then
    err "OCI Vault fetch script not found: '$OCI_FETCH_SCRIPT'."
    return 2
  fi
  if [[ ! -f "$OCI_SECRET_MAP_FILE" ]]; then
    err "OCI secret mapping file not found: '$OCI_SECRET_MAP_FILE'."
    return 2
  fi

  local tmp_base
  if ! tmp_base="$(select_ephemeral_tmp_base)"; then
    err "No RAM-backed runtime directory is available for OCI secrets."
    return 2
  fi
  OCI_TMP_DIR="$(mktemp -d "${tmp_base}/.wikime-oci.XXXXXX")"
  chmod 700 "$OCI_TMP_DIR"
  OCI_VERSION_FILE="${OCI_TMP_DIR}/versions.json"

  local vault_env_args=()
  if [[ -f "$OCI_VAULT_ENV_FILE" ]]; then
    vault_env_args=(--vault-env "$OCI_VAULT_ENV_FILE")
  fi

  log "Fetching runtime secrets from OCI Vault via Instance Principal..."
  local fetch_msg
  local pin_args=()
  if [[ -n "${OCI_PIN_VERSIONS_FILE:-}" ]]; then
    pin_args=(--pin-versions "$OCI_PIN_VERSIONS_FILE")
  fi
  if ! fetch_msg="$(python3 "$OCI_FETCH_SCRIPT" \
    --base-env "$ENV_FILE" \
    --map "$OCI_SECRET_MAP_FILE" \
    ${vault_env_args[@]+"${vault_env_args[@]}"} \
    ${pin_args[@]+"${pin_args[@]}"} \
    --versions-file "$OCI_VERSION_FILE" \
    --write-dir "$OCI_TMP_DIR")"; then
    err "Failed to fetch mandatory runtime secrets from OCI Vault; leaving existing containers untouched."
    return 2
  fi
  log "$fetch_msg"

  BACKEND_ENV_FILE="${OCI_TMP_DIR}/backend.env"
  WORKER_ENV_FILE="${OCI_TMP_DIR}/worker.env"
  MIGRATE_ENV_FILE="${OCI_TMP_DIR}/migrate.env"
  WEB_ENV_FILE="${OCI_TMP_DIR}/web.env"
  AI_ENV_FILE="${OCI_TMP_DIR}/ai.env"
  KNOWLEDGE_WORKER_ENV_FILE="${OCI_TMP_DIR}/knowledge_worker.env"
  EFFECTIVE_ENV_FILE="$BACKEND_ENV_FILE"

  # Keep the previous credential set in RAM for a complete app and DB rollback.
  if [[ -f "$CURRENT_SECRETS_FILE" ]] && ! cmp -s "$CURRENT_SECRETS_FILE" "$OCI_VERSION_FILE"; then
    OCI_OLD_TMP_DIR="$(mktemp -d "${tmp_base}/.wikime-oci-previous.XXXXXX")"
    chmod 700 "$OCI_OLD_TMP_DIR"
    if ! python3 "$OCI_FETCH_SCRIPT" --base-env "$ENV_FILE" --map "$OCI_SECRET_MAP_FILE" \
      ${vault_env_args[@]+"${vault_env_args[@]}"} \
      --pin-versions "$CURRENT_SECRETS_FILE" --allow-unpinned-new --write-dir "$OCI_OLD_TMP_DIR" >/dev/null; then
      err "Previous OCI secret versions are unavailable; refusing deployment."
      return 2
    fi
    PREV_BACKEND_ENV_FILE="${OCI_OLD_TMP_DIR}/backend.env"
    PREV_WORKER_ENV_FILE="${OCI_OLD_TMP_DIR}/worker.env"
    PREV_WEB_ENV_FILE="${OCI_OLD_TMP_DIR}/web.env"
    PREV_AI_ENV_FILE="${OCI_OLD_TMP_DIR}/ai.env"
    PREV_KNOWLEDGE_WORKER_ENV_FILE="${OCI_OLD_TMP_DIR}/knowledge_worker.env"
  elif [[ ! -f "$CURRENT_SECRETS_FILE" && -n "$LEGACY_ENV_FILE" ]]; then
    if [[ ! -f "$LEGACY_ENV_FILE" ]] || [[ "$(stat -c '%a' "$LEGACY_ENV_FILE")" != "600" ]]; then
      err "Legacy rollback env must exist with mode 0600."
      return 2
    fi
    PREV_BACKEND_ENV_FILE="$LEGACY_ENV_FILE"
    PREV_WORKER_ENV_FILE="$LEGACY_ENV_FILE"
    PREV_WEB_ENV_FILE="$LEGACY_ENV_FILE"
    PREV_AI_ENV_FILE="$LEGACY_ENV_FILE"
    PREV_KNOWLEDGE_WORKER_ENV_FILE="$LEGACY_ENV_FILE"
  elif [[ ! -f "$CURRENT_SECRETS_FILE" ]] && podman container exists "$BACKEND_CONTAINER" >/dev/null 2>&1; then
    err "First OCI cutover requires LEGACY_ENV_FILE for safe rollback."
    return 2
  fi

  local f
  for f in "$BACKEND_ENV_FILE" "$WORKER_ENV_FILE" "$MIGRATE_ENV_FILE" "$WEB_ENV_FILE" "$AI_ENV_FILE" "$KNOWLEDGE_WORKER_ENV_FILE"; do
    if [[ ! -f "$f" ]]; then
      err "Expected scoped runtime env file missing: '$f'."
      return 2
    fi
  done

  return 0
}

resolve_runtime_env_file() {
  EFFECTIVE_ENV_FILE="$ENV_FILE"
  BACKEND_ENV_FILE="$ENV_FILE"
  WORKER_ENV_FILE="$ENV_FILE"
  MIGRATE_ENV_FILE="$ENV_FILE"
  WEB_ENV_FILE="$ENV_FILE"
  AI_ENV_FILE="$ENV_FILE"
  KNOWLEDGE_WORKER_ENV_FILE="$ENV_FILE"

  local oci_rc=0
  resolve_oci_vault_env_files || oci_rc=$?
  if [[ "$oci_rc" -eq 0 ]]; then
    return 0
  elif [[ "$oci_rc" -eq 2 ]]; then
    return 1
  fi

  if [[ ! -f "$OPENBAO_ENV_FILE" ]]; then
    return 0
  fi

  local openbao_enabled openbao_mode
  openbao_enabled="$(read_env_key "$OPENBAO_ENV_FILE" "OPENBAO_ENABLED")"
  openbao_enabled="${openbao_enabled,,}"
  if [[ "$openbao_enabled" != "true" ]]; then
    return 0
  fi

  openbao_mode="$(stat -c '%a' "$OPENBAO_ENV_FILE")"
  if [[ "$openbao_mode" != "600" ]]; then
    err "OpenBao config '$OPENBAO_ENV_FILE' has mode '$openbao_mode', expected '600'."
    return 1
  fi

  if ! command -v curl >/dev/null 2>&1 || ! command -v python3 >/dev/null 2>&1; then
    err "Both 'curl' and 'python3' are required when OPENBAO_ENABLED=true."
    return 1
  fi

  local openbao_addr openbao_secret_path openbao_ca_cert openbao_role_id openbao_secret_id
  openbao_addr="$(read_env_key "$OPENBAO_ENV_FILE" "OPENBAO_ADDR")"
  openbao_secret_path="$(read_env_key "$OPENBAO_ENV_FILE" "OPENBAO_SECRET_PATH")"
  openbao_ca_cert="$(read_env_key "$OPENBAO_ENV_FILE" "OPENBAO_CA_CERT")"
  openbao_role_id="$(read_env_key "$OPENBAO_ENV_FILE" "OPENBAO_ROLE_ID")"
  openbao_secret_id="$(read_env_key "$OPENBAO_ENV_FILE" "OPENBAO_SECRET_ID")"

  if [[ -z "$openbao_addr" ]] || [[ -z "$openbao_secret_path" ]] \
    || [[ -z "$openbao_role_id" ]] || [[ -z "$openbao_secret_id" ]]; then
    err "OpenBao is enabled in '$OPENBAO_ENV_FILE', but required fields (OPENBAO_ADDR, OPENBAO_SECRET_PATH, OPENBAO_ROLE_ID, OPENBAO_SECRET_ID) are missing."
    return 1
  fi

  openbao_addr="${openbao_addr%/}"
  openbao_secret_path="${openbao_secret_path#/}"

  local curl_ca_args=()
  if [[ -n "$openbao_ca_cert" ]] && [[ -r "$openbao_ca_cert" ]]; then
    curl_ca_args=(--cacert "$openbao_ca_cert")
  fi

  OPENBAO_TMP_DIR="$(mktemp -d "${RELEASES_DIR}/.openbao.XXXXXX")"
  chmod 700 "$OPENBAO_TMP_DIR"

  local login_payload_file="${OPENBAO_TMP_DIR}/login.json"
  local login_resp_file="${OPENBAO_TMP_DIR}/login-resp.json"
  local curl_cfg_file="${OPENBAO_TMP_DIR}/curl.cfg"
  local secret_resp_file="${OPENBAO_TMP_DIR}/secret-resp.json"

  log "Fetching runtime secrets from OpenBao (${openbao_addr}/v1/${openbao_secret_path})..."

  OPENBAO_ROLE_ID="$openbao_role_id" OPENBAO_SECRET_ID="$openbao_secret_id" \
    python3 - "$login_payload_file" <<'PY'
import json
import os
import sys

with open(sys.argv[1], "w", encoding="utf-8") as fh:
    json.dump(
        {
            "role_id": os.environ["OPENBAO_ROLE_ID"],
            "secret_id": os.environ["OPENBAO_SECRET_ID"],
        },
        fh,
    )
PY
  chmod 600 "$login_payload_file"

  if ! curl --fail --silent --show-error --max-time 10 \
    ${curl_ca_args[@]+"${curl_ca_args[@]}"} \
    -X POST \
    -H "Content-Type: application/json" \
    --data-binary "@${login_payload_file}" \
    "${openbao_addr}/v1/auth/approle/login" \
    -o "$login_resp_file"; then
    err "OpenBao AppRole login request failed."
    return 1
  fi
  rm -f "$login_payload_file"

  if ! python3 - "$login_resp_file" "$curl_cfg_file" <<'PY'
import json
import sys

with open(sys.argv[1], "r", encoding="utf-8") as fh:
    payload = json.load(fh)

token = (payload.get("auth") or {}).get("client_token")
if not isinstance(token, str) or not token.strip() or any(ch in token for ch in ("\r", "\n")):
    sys.stderr.write("OpenBao AppRole login response missing valid auth.client_token\n")
    sys.exit(1)

with open(sys.argv[2], "w", encoding="utf-8") as out:
    out.write(f"header = {json.dumps('X-Vault-Token: ' + token.strip())}\n")
PY
  then
    err "Failed to extract OpenBao AppRole client token."
    return 1
  fi
  chmod 600 "$curl_cfg_file"
  rm -f "$login_resp_file"

  if ! curl --fail --silent --show-error --max-time 10 \
    ${curl_ca_args[@]+"${curl_ca_args[@]}"} \
    -K "$curl_cfg_file" \
    "${openbao_addr}/v1/${openbao_secret_path}" \
    -o "$secret_resp_file"; then
    err "OpenBao KV secret read failed for path '${openbao_secret_path}'."
    return 1
  fi
  rm -f "$curl_cfg_file"

  RUNTIME_ENV_FILE="$(mktemp "${RELEASES_DIR}/.runtime-env.XXXXXX")"
  chmod 600 "$RUNTIME_ENV_FILE"

  local merged_count
  if ! merged_count="$(python3 - "$ENV_FILE" "$secret_resp_file" "$RUNTIME_ENV_FILE" <<'PY'
import json
import re
import sys

base_env_path, secret_json_path, out_env_path = sys.argv[1], sys.argv[2], sys.argv[3]

with open(secret_json_path, "r", encoding="utf-8") as fh:
    payload = json.load(fh)

raw_secrets = (payload.get("data") or {}).get("data")
if not isinstance(raw_secrets, dict):
    sys.stderr.write("OpenBao KV v2 response missing .data.data JSON object\n")
    sys.exit(1)

overrides = {}
for key, val in raw_secrets.items():
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
        continue
    if val is None:
        continue
    if isinstance(val, bool):
        rendered = "true" if val else "false"
    elif isinstance(val, (int, float)):
        rendered = str(val)
    elif isinstance(val, str):
        if val == "":
            continue
        if "\n" in val or "\r" in val:
            sys.stderr.write(f"OpenBao secret value for key '{key}' contains invalid newline characters\n")
            sys.exit(1)
        rendered = val
    else:
        continue
    overrides[key] = rendered

written_keys = set()
out_lines = []
with open(base_env_path, "r", encoding="utf-8") as base_fh:
    for line in base_fh:
        stripped = line.rstrip("\r\n")
        if not stripped or stripped.lstrip().startswith("#") or "=" not in stripped:
            out_lines.append(stripped)
            continue
        key = stripped.split("=", 1)[0].strip()
        if key in overrides:
            out_lines.append(f"{key}={overrides[key]}")
            written_keys.add(key)
        else:
            out_lines.append(stripped)

for key, val in overrides.items():
    if key not in written_keys:
        out_lines.append(f"{key}={val}")

with open(out_env_path, "w", encoding="utf-8") as out_fh:
    out_fh.write("\n".join(out_lines) + "\n")

print(len(overrides))
PY
  )"; then
    err "Failed to merge OpenBao secrets into runtime environment file."
    return 1
  fi

  rm -rf "$OPENBAO_TMP_DIR"
  OPENBAO_TMP_DIR=""
  EFFECTIVE_ENV_FILE="$RUNTIME_ENV_FILE"
  BACKEND_ENV_FILE="$RUNTIME_ENV_FILE"
  WORKER_ENV_FILE="$RUNTIME_ENV_FILE"
  MIGRATE_ENV_FILE="$RUNTIME_ENV_FILE"
  WEB_ENV_FILE="$RUNTIME_ENV_FILE"
  AI_ENV_FILE="$RUNTIME_ENV_FILE"
  KNOWLEDGE_WORKER_ENV_FILE="$RUNTIME_ENV_FILE"
  log "Injected ${merged_count} non-empty secret key(s) from OpenBao into temporary runtime env."
}

start_active_pair() {
  local backend_img="$1"
  local web_img="$2"
  local backend_env="${3:-$BACKEND_ENV_FILE}"
  local web_env="${4:-$WEB_ENV_FILE}"
  local worker_env="${5:-$WORKER_ENV_FILE}"
  local ai_img="${6:-$AI_IMAGE}"
  local ai_env="${7:-$AI_ENV_FILE}"
  local knowledge_worker_env="${8:-$KNOWLEDGE_WORKER_ENV_FILE}"

  podman rm -f "$BACKEND_CONTAINER" "$WEB_CONTAINER" "$WORKER_CONTAINER" "$AI_CONTAINER" "$KNOWLEDGE_WORKER_CONTAINER" >/dev/null 2>&1 || true

  if [[ -n "$ai_img" ]]; then
    podman_detached run -d \
      --name "$AI_CONTAINER" \
      --restart=unless-stopped \
      --network "$PODMAN_NETWORK" \
      --env-file "$ai_env" \
      -p "127.0.0.1:${AI_HOST_PORT}:8080" \
      "$ai_img" >/dev/null
  fi

  podman_detached run -d \
    --name "$BACKEND_CONTAINER" \
    --restart=unless-stopped \
    --network "$PODMAN_NETWORK" \
    --env-file "$backend_env" \
    -v "${UPLOADS_VOLUME}:${UPLOADS_MOUNT_PATH}" \
    -p "127.0.0.1:${BACKEND_HOST_PORT}:8000" \
    "$backend_img" >/dev/null

  podman_detached run -d \
    --name "$WEB_CONTAINER" \
    --restart=unless-stopped \
    --network "$PODMAN_NETWORK" \
    --env-file "$web_env" \
    -p "127.0.0.1:${WEB_HOST_PORT}:3000" \
    "$web_img" >/dev/null

  podman_detached run -d \
    --name "$WORKER_CONTAINER" \
    --restart=unless-stopped \
    --network "$PODMAN_NETWORK" \
    --env-file "$worker_env" \
    --health-cmd='["python","-c","import os,sys;sys.exit(0 if any(b\"app.auth.worker\" in open(f\"/proc/{d}/cmdline\",\"rb\").read() for d in os.listdir(\"/proc\") if d.isdigit() and os.path.exists(f\"/proc/{d}/cmdline\")) else 1)"]' \
    --health-interval=15s \
    --health-timeout=5s \
    --health-retries=3 \
    --health-start-period=10s \
    "$backend_img" python -m app.auth.worker >/dev/null

  if [[ -n "$ai_img" ]] && is_knowledge_worker_enabled "$knowledge_worker_env"; then
    podman_detached run -d \
      --name "$KNOWLEDGE_WORKER_CONTAINER" \
      --restart=unless-stopped \
      --network "$PODMAN_NETWORK" \
      --env-file "$knowledge_worker_env" \
      -v "${UPLOADS_VOLUME}:${UPLOADS_MOUNT_PATH}" \
      --health-cmd='["python","-c","import os,sys;sys.exit(0 if any(b\"app.worker\" in open(f\"/proc/{d}/cmdline\",\"rb\").read() for d in os.listdir(\"/proc\") if d.isdigit() and os.path.exists(f\"/proc/{d}/cmdline\")) else 1)"]' \
      --health-interval=15s \
      --health-timeout=5s \
      --health-retries=3 \
      --health-start-period=10s \
      "$ai_img" python -m app.worker >/dev/null
  else
    podman rm -f "$KNOWLEDGE_WORKER_CONTAINER" >/dev/null 2>&1 || true
    log "Skipping knowledge worker container '$KNOWLEDGE_WORKER_CONTAINER' (AI_ENABLED and KNOWLEDGE_RAG_ENABLED are disabled)."
  fi
}

cleanup_candidates() {
  podman rm -f "$BACKEND_CAND_CONTAINER" "$WEB_CAND_CONTAINER" "$AI_CAND_CONTAINER" >/dev/null 2>&1 || true
}

set_database_role_password() {
  if [[ "${POSTGRES_PROVIDER:-local}" == "neon" ]]; then
    return 0
  fi
  local password="$1"
  local pg_user="wikime"
  if [[ -n "$OCI_TMP_DIR" && -f "${OCI_TMP_DIR}/postgres.env" ]]; then
    local configured_user
    configured_user="$(read_env_key "${OCI_TMP_DIR}/postgres.env" "POSTGRES_USER")"
    if [[ -n "$configured_user" ]]; then
      pg_user="$configured_user"
    fi
  fi
  if [[ ! "$pg_user" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
    err "Invalid PostgreSQL username in postgres.env; refusing to rotate role password."
    return 1
  fi
  local sql_file
  sql_file="$(mktemp "${OCI_TMP_DIR}/.rotate-db.XXXXXX")"
  chmod 600 "$sql_file"
  # Pass the password and role name through the child environment, never an argv item or log.
  WIKIME_ROTATE_PASSWORD="$password" WIKIME_ROTATE_USER="$pg_user" python3 - "$sql_file" <<'PY'
import os
import re
import sys

user = os.environ["WIKIME_ROTATE_USER"]
if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", user):
    raise ValueError("Invalid PostgreSQL role name")
password = os.environ["WIKIME_ROTATE_PASSWORD"]
escaped = password.replace("'", "''")
with open(sys.argv[1], "w", encoding="utf-8") as out:
    out.write(f"ALTER ROLE {user} PASSWORD '{escaped}';\n")
PY
  if ! podman exec -i "$POSTGRES_CONTAINER" psql -U "$pg_user" -d postgres -v ON_ERROR_STOP=1 < "$sql_file" >/dev/null 2>&1; then
    rm -f "$sql_file"
    return 1
  fi
  rm -f "$sql_file"
}

rotate_database_password_if_needed() {
  if [[ "${POSTGRES_PROVIDER:-local}" == "neon" ]]; then
    return 0
  fi
  [[ -n "$OCI_TMP_DIR" ]] || return 0
  local old_env="" new_password="" old_password=""
  if [[ -n "$OCI_OLD_TMP_DIR" ]]; then
    old_env="${OCI_OLD_TMP_DIR}/postgres.env"
  elif [[ -n "$LEGACY_ENV_FILE" ]]; then
    old_env="$LEGACY_ENV_FILE"
  fi
  [[ -n "$old_env" ]] || return 0
  new_password="$(read_env_key "${OCI_TMP_DIR}/postgres.env" "POSTGRES_PASSWORD")"
  old_password="$(read_env_key "$old_env" "POSTGRES_PASSWORD")"
  if [[ -z "$new_password" || -z "$old_password" ]]; then
    err "Database password is missing from the new or previous snapshot."
    return 1
  fi
  if [[ "$new_password" == "$old_password" ]]; then return 0; fi
  OLD_DB_PASSWORD="$old_password"
  log "Rotating PostgreSQL role password to the selected OCI version..."
  DB_PASSWORD_ROTATED=1
  set_database_role_password "$new_password"
}

on_exit() {
  local exit_code=$?
  set +e

  if [[ "$exit_code" -ne 0 ]]; then
    local ts
    ts="$(date -u +"%Y%m%dT%H%M%SZ")"

    if [[ "$CLEANUP_CANDIDATES" -eq 1 ]]; then
      capture_container_logs "${LOGS_DIR}/candidate-failed-${ts}.log" \
        "$BACKEND_CAND_CONTAINER" "$WEB_CAND_CONTAINER" "$AI_CAND_CONTAINER"
      cleanup_candidates
    fi

    if [[ "$DB_PASSWORD_ROTATED" -eq 1 ]] && [[ "${POSTGRES_PROVIDER:-local}" != "neon" ]]; then
      if ! set_database_role_password "$OLD_DB_PASSWORD"; then
        err "CRITICAL: Database password rollback failed."
      fi
      DB_PASSWORD_ROTATED=0
    fi

    if [[ "$ROLLBACK_ARMED" -eq 1 ]]; then
      err "Activation or live verification failed (exit=${exit_code}); initiating automatic rollback."
      capture_container_logs "${LOGS_DIR}/failed-${ts}.log" \
        "$BACKEND_CONTAINER" "$WEB_CONTAINER" "$WORKER_CONTAINER" "$AI_CONTAINER" "$KNOWLEDGE_WORKER_CONTAINER"

      if [[ -n "$PREV_WEB_IMAGE" ]] && [[ -n "$PREV_BACKEND_IMAGE" ]]; then
        local rollback_backend_env="${PREV_BACKEND_ENV_FILE:-$BACKEND_ENV_FILE}"
        local rollback_web_env="${PREV_WEB_ENV_FILE:-$WEB_ENV_FILE}"
        local rollback_worker_env="${PREV_WORKER_ENV_FILE:-$WORKER_ENV_FILE}"
        local rollback_ai_env="${PREV_AI_ENV_FILE:-$AI_ENV_FILE}"
        local rollback_knowledge_worker_env="${PREV_KNOWLEDGE_WORKER_ENV_FILE:-$KNOWLEDGE_WORKER_ENV_FILE}"
        local prev_env_provider=""
        if [[ -n "${PREV_BACKEND_ENV_FILE:-}" ]]; then
          prev_env_provider="$(read_env_key "$PREV_BACKEND_ENV_FILE" "POSTGRES_PROVIDER")"
          prev_env_provider="${prev_env_provider,,}"
        fi
        if [[ "${POSTGRES_PROVIDER:-local}" == "neon" ]] \
          && { [[ "${PREV_POSTGRES_PROVIDER:-}" == "local" ]] || [[ "$prev_env_provider" == "local" ]]; }; then
          log "WARNING: Refusing to restore local-provider env files during POSTGRES_PROVIDER=neon rollback; keeping current neon env files for container image rollback."
          rollback_backend_env="$BACKEND_ENV_FILE"
          rollback_web_env="$WEB_ENV_FILE"
          rollback_worker_env="$WORKER_ENV_FILE"
          rollback_ai_env="$AI_ENV_FILE"
          rollback_knowledge_worker_env="$KNOWLEDGE_WORKER_ENV_FILE"
        fi
        log "Restoring previous containers: backend=$PREV_BACKEND_IMAGE web=$PREV_WEB_IMAGE ai=${PREV_AI_IMAGE:-none}"
        if start_active_pair "$PREV_BACKEND_IMAGE" "$PREV_WEB_IMAGE" \
          "$rollback_backend_env" \
          "$rollback_web_env" \
          "$rollback_worker_env" \
          "$PREV_AI_IMAGE" \
          "$rollback_ai_env" \
          "$rollback_knowledge_worker_env" \
          && hc_probe_backend_health "http://127.0.0.1:${BACKEND_HOST_PORT}" 60 \
          && hc_probe_web_health "http://127.0.0.1:${WEB_HOST_PORT}" 60 \
          && hc_probe_worker_health "$WORKER_CONTAINER" 30 \
          && { [[ -z "$PREV_AI_IMAGE" ]] || { hc_probe_ai_health "http://127.0.0.1:${AI_HOST_PORT}" 60 && { ! is_knowledge_worker_enabled "$rollback_knowledge_worker_env" || hc_probe_knowledge_worker_health "$KNOWLEDGE_WORKER_CONTAINER" 30; }; }; }; then
          log "Automatic rollback succeeded and previous services are healthy."
        else
          err "CRITICAL: Automatic rollback failed or rolled-back containers failed health checks!"
        fi
      else
        err "No previous immutable digests recorded in $PREVIOUS_ENV_FILE; cannot auto-rollback."
      fi
    fi
  elif [[ "$CLEANUP_CANDIDATES" -eq 1 ]]; then
    cleanup_candidates
  fi

  cleanup_runtime_env
  exit "$exit_code"
}

wait_for_postgres_container() {
  local attempt=1
  local max_attempts=30
  local running status

  if ! podman container exists "$POSTGRES_CONTAINER" >/dev/null 2>&1; then
    err "Container '$POSTGRES_CONTAINER' does not exist. Rerun the manual Ansible bootstrap."
    return 1
  fi

  running="$(podman inspect -f '{{.State.Running}}' "$POSTGRES_CONTAINER" 2>/dev/null || echo "false")"
  if [[ "$running" != "true" ]]; then
    log "Starting stopped container '$POSTGRES_CONTAINER'..."
    podman_detached start "$POSTGRES_CONTAINER" >/dev/null
  fi

  while (( attempt <= max_attempts )); do
    status="$(podman inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$POSTGRES_CONTAINER" 2>/dev/null || echo "none")"
    if [[ "$status" == "healthy" ]]; then
      log "PostgreSQL container '$POSTGRES_CONTAINER' is healthy."
      return 0
    fi
    if [[ "$status" == "none" ]]; then
      if podman exec "$POSTGRES_CONTAINER" pg_isready >/dev/null 2>&1; then
        log "PostgreSQL container '$POSTGRES_CONTAINER' is accepting connections."
        return 0
      fi
    fi
    sleep 2
    attempt=$((attempt + 1))
  done

  err "PostgreSQL container '$POSTGRES_CONTAINER' did not become healthy in time (status=$status)."
  return 1
}

wait_for_qdrant_container() {
  local qdrant_enabled qdrant_provider qdrant_url
  qdrant_enabled="$(read_env_key "$EFFECTIVE_ENV_FILE" "QDRANT_ENABLED")"
  qdrant_enabled="${qdrant_enabled,,}"
  if [[ "$qdrant_enabled" == "false" ]]; then
    return 0
  fi

  qdrant_provider="${QDRANT_PROVIDER:-}"
  if [[ -z "$qdrant_provider" ]]; then
    qdrant_provider="$(read_env_key "$EFFECTIVE_ENV_FILE" "QDRANT_PROVIDER")"
  fi
  if [[ -z "$qdrant_provider" ]] && [[ "$EFFECTIVE_ENV_FILE" != "$ENV_FILE" ]]; then
    qdrant_provider="$(read_env_key "$ENV_FILE" "QDRANT_PROVIDER")"
  fi
  qdrant_provider="${qdrant_provider:-local}"
  qdrant_provider="${qdrant_provider,,}"
  if [[ "$qdrant_provider" == "cloud" ]]; then
    qdrant_url="$(read_env_key "$EFFECTIVE_ENV_FILE" "QDRANT_URL")"
    if [[ -z "$qdrant_url" ]] && [[ "$EFFECTIVE_ENV_FILE" != "$ENV_FILE" ]]; then
      qdrant_url="$(read_env_key "$ENV_FILE" "QDRANT_URL")"
    fi
    log "Remote Qdrant Cloud is configured (${qdrant_url:-QDRANT_URL unset}); skipping local Qdrant container wait (QDRANT_PROVIDER=cloud)."
    return 0
  fi

  local attempt=1
  local max_attempts=30
  local running status

  if ! podman container exists "$QDRANT_CONTAINER" >/dev/null 2>&1; then
    err "Container '$QDRANT_CONTAINER' does not exist. Rerun the manual Ansible bootstrap."
    return 1
  fi

  running="$(podman inspect -f '{{.State.Running}}' "$QDRANT_CONTAINER" 2>/dev/null || echo "false")"
  if [[ "$running" != "true" ]]; then
    log "Starting stopped container '$QDRANT_CONTAINER'..."
    podman_detached start "$QDRANT_CONTAINER" >/dev/null
  fi

  while (( attempt <= max_attempts )); do
    status="$(podman inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$QDRANT_CONTAINER" 2>/dev/null || echo "none")"
    if [[ "$status" == "healthy" ]]; then
      log "Qdrant container '$QDRANT_CONTAINER' is healthy."
      return 0
    fi
    if [[ "$status" == "none" ]]; then
      if podman exec "$QDRANT_CONTAINER" bash -ec 'exec 3<>/dev/tcp/127.0.0.1/6333 && printf "GET /readyz HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n" >&3 && grep -qE "^HTTP/1\.[01] 200" <&3' >/dev/null 2>&1; then
        log "Qdrant container '$QDRANT_CONTAINER' is ready."
        return 0
      fi
    fi
    sleep 2
    attempt=$((attempt + 1))
  done

  err "Qdrant container '$QDRANT_CONTAINER' did not become healthy in time (status=$status)."
  return 1
}

is_knowledge_worker_enabled() {
  local env_file="${1:-$EFFECTIVE_ENV_FILE}"
  local ai_enabled="${AI_ENABLED:-}"
  local rag_enabled="${KNOWLEDGE_RAG_ENABLED:-}"
  if [[ -z "$ai_enabled" ]] && [[ -f "$env_file" ]]; then
    ai_enabled="$(read_env_key "$env_file" "AI_ENABLED")"
  fi
  if [[ -z "$ai_enabled" ]] && [[ "$env_file" != "$ENV_FILE" ]] && [[ -f "$ENV_FILE" ]]; then
    ai_enabled="$(read_env_key "$ENV_FILE" "AI_ENABLED")"
  fi
  if [[ -z "$rag_enabled" ]] && [[ -f "$env_file" ]]; then
    rag_enabled="$(read_env_key "$env_file" "KNOWLEDGE_RAG_ENABLED")"
  fi
  if [[ -z "$rag_enabled" ]] && [[ "$env_file" != "$ENV_FILE" ]] && [[ -f "$ENV_FILE" ]]; then
    rag_enabled="$(read_env_key "$ENV_FILE" "KNOWLEDGE_RAG_ENABLED")"
  fi
  ai_enabled="${ai_enabled:-false}"
  rag_enabled="${rag_enabled:-false}"
  ai_enabled="${ai_enabled,,}"
  rag_enabled="${rag_enabled,,}"
  [[ "$ai_enabled" == "true" || "$rag_enabled" == "true" ]]
}

is_redis_enabled() {
  local redis_enabled="${REDIS_ENABLED:-}"
  if [[ -z "$redis_enabled" ]] && [[ -f "$EFFECTIVE_ENV_FILE" ]]; then
    redis_enabled="$(read_env_key "$EFFECTIVE_ENV_FILE" "REDIS_ENABLED")"
  fi
  if [[ -z "$redis_enabled" ]] && [[ "$EFFECTIVE_ENV_FILE" != "$ENV_FILE" ]]; then
    redis_enabled="$(read_env_key "$ENV_FILE" "REDIS_ENABLED")"
  fi
  redis_enabled="${redis_enabled:-true}"
  redis_enabled="${redis_enabled,,}"
  [[ "$redis_enabled" != "false" ]]
}

ensure_redis_container() {
  if ! is_redis_enabled; then
    log "Skipping Redis container startup (REDIS_ENABLED=false)."
    return 0
  fi

  local attempt=1
  local max_attempts=30
  local running status="" ping_out=""

  if podman container exists "$REDIS_CONTAINER" >/dev/null 2>&1; then
    running="$(podman inspect -f '{{.State.Running}}' "$REDIS_CONTAINER" 2>/dev/null || echo "false")"
    if [[ "$running" != "true" ]]; then
      log "Starting stopped container '$REDIS_CONTAINER'..."
      podman_detached start "$REDIS_CONTAINER" >/dev/null
    fi
  else
    log "Creating and starting disposable Redis container '$REDIS_CONTAINER' (${REDIS_IMAGE})..."
    podman_detached run -d \
      --name "$REDIS_CONTAINER" \
      --restart=unless-stopped \
      --network "$PODMAN_NETWORK" \
      --memory=192m \
      --health-cmd='redis-cli ping' \
      --health-interval=15s \
      --health-timeout=5s \
      --health-retries=5 \
      "$REDIS_IMAGE" \
      redis-server --save "" --appendonly no --maxmemory "$REDIS_MAXMEMORY" --maxmemory-policy allkeys-lru >/dev/null
  fi

  while (( attempt <= max_attempts )); do
    status="$(podman inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$REDIS_CONTAINER" 2>/dev/null || echo "none")"
    if [[ "$status" == "healthy" || "$status" == "none" ]]; then
      ping_out="$(podman exec "$REDIS_CONTAINER" redis-cli ping 2>/dev/null || true)"
      ping_out="${ping_out//$'\r'/}"
      if [[ "$ping_out" == "PONG" ]]; then
        log "Redis container '$REDIS_CONTAINER' is healthy."
        return 0
      fi
    fi
    sleep 2
    attempt=$((attempt + 1))
  done

  err "Redis container '$REDIS_CONTAINER' did not become healthy in time (status=$status)."
  return 1
}

upsert_env_key_if_missing() {
  local file="$1"
  local key="$2"
  local val="$3"
  local existing=""
  existing="$(read_env_key "$file" "$key")"
  if [[ -n "$existing" ]]; then
    return 0
  fi
  if grep -qE "^${key}=" "$file"; then
    local filtered_env
    filtered_env="$(grep -vE "^${key}=" "$file" || true)"
    if [[ -n "$filtered_env" ]]; then
      printf '%s\n%s=%s\n' "$filtered_env" "$key" "$val" > "$file"
    else
      printf '%s=%s\n' "$key" "$val" > "$file"
    fi
  else
    printf '%s=%s\n' "$key" "$val" >> "$file"
  fi
}

ensure_redis_env() {
  if ! is_redis_enabled; then
    return 0
  fi

  local default_redis_url="redis://${REDIS_CONTAINER}:6379/0"
  local target_redis_url=""
  if [[ -f "$EFFECTIVE_ENV_FILE" ]]; then
    target_redis_url="$(read_env_key "$EFFECTIVE_ENV_FILE" "REDIS_URL")"
  fi
  if [[ -z "$target_redis_url" ]] && [[ "$EFFECTIVE_ENV_FILE" != "$ENV_FILE" ]] && [[ -f "$ENV_FILE" ]]; then
    target_redis_url="$(read_env_key "$ENV_FILE" "REDIS_URL")"
  fi
  target_redis_url="${target_redis_url:-$default_redis_url}"

  if [[ "$BACKEND_ENV_FILE" == "$ENV_FILE" ]]; then
    local existing_url existing_enabled
    existing_url="$(read_env_key "$ENV_FILE" "REDIS_URL")"
    existing_enabled="$(read_env_key "$ENV_FILE" "REDIS_ENABLED")"
    if [[ -z "$existing_url" ]] || [[ -z "$existing_enabled" ]]; then
      local tmp_base
      if tmp_base="$(select_ephemeral_tmp_base)"; then
        RUNTIME_ENV_FILE="$(mktemp "${tmp_base}/.wikime-redis-env.XXXXXX")"
      else
        RUNTIME_ENV_FILE="$(mktemp "${RELEASES_DIR}/.redis-env.XXXXXX")"
      fi
      cp "$ENV_FILE" "$RUNTIME_ENV_FILE"
      chmod 600 "$RUNTIME_ENV_FILE"
      BACKEND_ENV_FILE="$RUNTIME_ENV_FILE"
      WORKER_ENV_FILE="$RUNTIME_ENV_FILE"
      KNOWLEDGE_WORKER_ENV_FILE="$RUNTIME_ENV_FILE"
      EFFECTIVE_ENV_FILE="$RUNTIME_ENV_FILE"
    fi
  fi

  local target_files=("$BACKEND_ENV_FILE" "$WORKER_ENV_FILE")
  if is_knowledge_worker_enabled "$KNOWLEDGE_WORKER_ENV_FILE"; then
    target_files+=("$KNOWLEDGE_WORKER_ENV_FILE")
  fi

  local seen_files="" f
  for f in "${target_files[@]}"; do
    [[ -f "$f" ]] || continue
    case " $seen_files " in
      *" $f "*) continue ;;
    esac
    seen_files="${seen_files} $f"
    upsert_env_key_if_missing "$f" "REDIS_ENABLED" "true"
    upsert_env_key_if_missing "$f" "REDIS_URL" "$target_redis_url"
  done
}

assert_matching_retrieval_env() {
  local key="" val="" ref_val="" ref_file="" f=""
  local files=("$AI_ENV_FILE" "$KNOWLEDGE_WORKER_ENV_FILE" "$BACKEND_ENV_FILE" "$MIGRATE_ENV_FILE")
  for key in "QDRANT_COLLECTION_NAME" "EMBEDDING_DIMENSION"; do
    ref_val=""
    ref_file=""
    for f in "${files[@]}"; do
      [[ -f "$f" ]] || continue
      val="$(read_env_key "$f" "$key")"
      [[ -n "$val" ]] || continue
      if [[ -z "$ref_val" ]]; then
        ref_val="$val"
        ref_file="$f"
      elif [[ "$val" != "$ref_val" ]]; then
        err "Retrieval env drift detected for ${key}: '${f}' has '${val}' but '${ref_file}' has '${ref_val}'."
        return 1
      fi
    done
  done
}

write_release_env() {
  local target_file="$1"
  shift
  local tmp_file
  tmp_file="$(mktemp "${RELEASES_DIR}/.tmp.XXXXXX")"
  printf '%s\n' "$@" > "$tmp_file"
  chmod 600 "$tmp_file"
  mv "$tmp_file" "$target_file"
}

main() {
  parse_args "$@"
  trap on_exit EXIT

  # ---------------------------------------------------------------------------
  # Step 1: Acquire exclusive flock on /opt/wikime/releases/deploy.lock
  # ---------------------------------------------------------------------------
  log "Step 1/10: Acquiring deployment lock ($LOCK_FILE)..."
  if [[ ! -d "$RELEASES_DIR" ]]; then
    err "Releases directory '$RELEASES_DIR' does not exist. Run the manual Ansible bootstrap first."
    exit 1
  fi
  exec 9>"$LOCK_FILE"
  if ! flock -n 9; then
    err "Another deployment is currently running (lock held on $LOCK_FILE)."
    exit 1
  fi

  # ---------------------------------------------------------------------------
  # Step 2: Preflight checks
  # ---------------------------------------------------------------------------
  log "Step 2/10: Running preflight checks..."
  if [[ ! -f "$BOOTSTRAP_VERSION_FILE" ]]; then
    err "Missing '$BOOTSTRAP_VERSION_FILE'. Please rerun the manual Ansible bootstrap playbook."
    exit 1
  fi
  local bootstrap_ver
  bootstrap_ver="$(read_env_key "$BOOTSTRAP_VERSION_FILE" "BOOTSTRAP_VERSION")"
  if [[ "$bootstrap_ver" != "$EXPECTED_BOOTSTRAP_VERSION" ]]; then
    err "Unsupported or outdated bootstrap version ('${bootstrap_ver:-unset}', expected '${EXPECTED_BOOTSTRAP_VERSION}'). Please rerun the manual Ansible bootstrap playbook."
    exit 1
  fi

  local free_kb
  free_kb="$(df -Pk "$DEPLOY_ROOT" | awk 'NR==2 {print $4}')"
  if [[ -z "$free_kb" ]] || (( free_kb < MIN_FREE_KB )); then
    err "Insufficient free disk space on $DEPLOY_ROOT: ${free_kb:-0} KB available, require >= ${MIN_FREE_KB} KB (2 GB)."
    exit 1
  fi

  if ! podman info >/dev/null 2>&1; then
    err "Podman is not operational for user '$(id -un)'."
    exit 1
  fi

  if ! podman network exists "$PODMAN_NETWORK" >/dev/null 2>&1; then
    err "Podman network '$PODMAN_NETWORK' does not exist. Please rerun the manual Ansible bootstrap."
    exit 1
  fi

  if ! systemctl is-active --quiet caddy; then
    err "Caddy service is not active ('systemctl is-active --quiet caddy' failed)."
    exit 1
  fi

  if [[ ! -f "$ENV_FILE" ]]; then
    err "Environment file '$ENV_FILE' does not exist. Please rerun the manual Ansible bootstrap."
    exit 1
  fi
  local env_mode
  env_mode="$(stat -c '%a' "$ENV_FILE")"
  if [[ "$env_mode" != "600" ]]; then
    err "Environment file '$ENV_FILE' has mode '$env_mode', expected '600'."
    exit 1
  fi

  resolve_runtime_env_file

  if [[ -z "${POSTGRES_PROVIDER:-}" ]]; then
    POSTGRES_PROVIDER="$(read_env_key "$EFFECTIVE_ENV_FILE" "POSTGRES_PROVIDER")"
  fi
  if [[ -z "${POSTGRES_PROVIDER:-}" ]] && [[ "$EFFECTIVE_ENV_FILE" != "$ENV_FILE" ]]; then
    POSTGRES_PROVIDER="$(read_env_key "$ENV_FILE" "POSTGRES_PROVIDER")"
  fi
  POSTGRES_PROVIDER="${POSTGRES_PROVIDER:-local}"
  POSTGRES_PROVIDER="${POSTGRES_PROVIDER,,}"
  if [[ "$POSTGRES_PROVIDER" != "local" && "$POSTGRES_PROVIDER" != "neon" ]]; then
    err "Invalid POSTGRES_PROVIDER '${POSTGRES_PROVIDER}': must be 'local' or 'neon'."
    exit 1
  fi

  if [[ -z "${QDRANT_PROVIDER:-}" ]]; then
    QDRANT_PROVIDER="$(read_env_key "$EFFECTIVE_ENV_FILE" "QDRANT_PROVIDER")"
  fi
  if [[ -z "${QDRANT_PROVIDER:-}" ]] && [[ "$EFFECTIVE_ENV_FILE" != "$ENV_FILE" ]]; then
    QDRANT_PROVIDER="$(read_env_key "$ENV_FILE" "QDRANT_PROVIDER")"
  fi
  QDRANT_PROVIDER="${QDRANT_PROVIDER:-local}"
  QDRANT_PROVIDER="${QDRANT_PROVIDER,,}"
  if [[ "$QDRANT_PROVIDER" != "local" && "$QDRANT_PROVIDER" != "cloud" ]]; then
    err "Invalid QDRANT_PROVIDER '${QDRANT_PROVIDER}': must be 'local' or 'cloud'."
    exit 1
  fi

  if [[ -z "${DOMAIN:-}" ]]; then
    DOMAIN="$(read_env_key "$EFFECTIVE_ENV_FILE" "DOMAIN")"
  fi
  DOMAIN="${DOMAIN:-wikime.dev}"

  if [[ -z "${BACKEND_HOST_PORT:-}" ]]; then
    BACKEND_HOST_PORT="$(read_env_key "$EFFECTIVE_ENV_FILE" "BACKEND_HOST_PORT")"
  fi
  BACKEND_HOST_PORT="${BACKEND_HOST_PORT:-8100}"

  if [[ -z "${WEB_HOST_PORT:-}" ]]; then
    WEB_HOST_PORT="$(read_env_key "$EFFECTIVE_ENV_FILE" "WEB_HOST_PORT")"
  fi
  WEB_HOST_PORT="${WEB_HOST_PORT:-3001}"

  if [[ -z "${AI_HOST_PORT:-}" ]]; then
    AI_HOST_PORT="$(read_env_key "$EFFECTIVE_ENV_FILE" "AI_HOST_PORT")"
  fi
  AI_HOST_PORT="${AI_HOST_PORT:-8080}"

  mkdir -p "$LOGS_DIR"
  if [[ "$POSTGRES_PROVIDER" == "neon" ]]; then
    log "Skipping local PostgreSQL container wait (POSTGRES_PROVIDER=neon)."
  else
    wait_for_postgres_container
  fi
  wait_for_qdrant_container
  ensure_redis_container
  ensure_redis_env

  # Previous image digests are captured before changing database credentials.
  PREV_WEB_IMAGE="$(resolve_active_digest "$WEB_CONTAINER" "WEB_IMAGE")"
  PREV_BACKEND_IMAGE="$(resolve_active_digest "$BACKEND_CONTAINER" "BACKEND_IMAGE")"
  PREV_AI_IMAGE="$(resolve_active_digest "$AI_CONTAINER" "AI_IMAGE")"
  if [[ "$POSTGRES_PROVIDER" == "neon" ]]; then
    log "Skipping local PostgreSQL role password rotation (POSTGRES_PROVIDER=neon)."
  else
    rotate_database_password_if_needed
  fi

  PREV_POSTGRES_PROVIDER="$(read_env_key "$CURRENT_ENV_FILE" "POSTGRES_PROVIDER")"
  PREV_POSTGRES_PROVIDER="${PREV_POSTGRES_PROVIDER,,}"

  # ---------------------------------------------------------------------------
  # Step 3: Save currently active digests to /opt/wikime/releases/previous.env
  # ---------------------------------------------------------------------------
  log "Step 3/10: Recording currently active image digests to $PREVIOUS_ENV_FILE..."
  write_release_env "$PREVIOUS_ENV_FILE" \
    "WEB_IMAGE=${PREV_WEB_IMAGE}" \
    "BACKEND_IMAGE=${PREV_BACKEND_IMAGE}" \
    "AI_IMAGE=${PREV_AI_IMAGE}" \
    "POSTGRES_PROVIDER=${POSTGRES_PROVIDER}" \
    "SAVED_AT=$(date -u +"%Y-%m-%dT%H:%M:%SZ")"

  # ---------------------------------------------------------------------------
  # Step 4: Pull all 4 candidate images by immutable digest
  # ---------------------------------------------------------------------------
  log "Step 4/10: Pulling candidate images by immutable digest..."
  podman pull "$WEB_IMAGE"
  podman pull "$BACKEND_IMAGE"
  podman pull "$MIGRATE_IMAGE"
  podman pull "$AI_IMAGE"

  # ---------------------------------------------------------------------------
  # Step 5: Run forward-only migration, owner seed, and Qdrant schema check
  # ---------------------------------------------------------------------------
  assert_matching_retrieval_env
  log "Step 5/10: Running database migrations, owner seed, and Qdrant schema setup..."
  podman run --rm \
    --network "$PODMAN_NETWORK" \
    --env-file "$MIGRATE_ENV_FILE" \
    "$MIGRATE_IMAGE" migrate

  local seed_owner_email seed_owner_hash
  seed_owner_email="$(read_env_key "$MIGRATE_ENV_FILE" "OWNER_EMAIL")"
  seed_owner_hash="$(read_env_key "$MIGRATE_ENV_FILE" "OWNER_PASSWORD_HASH")"
  if [[ -n "$seed_owner_email" ]] && [[ -n "$seed_owner_hash" ]]; then
    podman run --rm \
      --network "$PODMAN_NETWORK" \
      --env-file "$MIGRATE_ENV_FILE" \
      "$MIGRATE_IMAGE" seed-owner
  else
    log "Skipping seed-owner: OWNER_EMAIL or OWNER_PASSWORD_HASH not set."
  fi

  local qdrant_enabled
  qdrant_enabled="$(read_env_key "$EFFECTIVE_ENV_FILE" "QDRANT_ENABLED")"
  qdrant_enabled="${qdrant_enabled,,}"
  if [[ "${qdrant_enabled:-true}" != "false" ]]; then
    podman run --rm \
      --network "$PODMAN_NETWORK" \
      --env-file "$MIGRATE_ENV_FILE" \
      "$MIGRATE_IMAGE" ensure-qdrant
  fi

  # ---------------------------------------------------------------------------
  # Step 6: Start temporary candidate containers
  # ---------------------------------------------------------------------------
  log "Step 6/10: Starting temporary candidate containers (ports ${CANDIDATE_BACKEND_PORT}, ${CANDIDATE_WEB_PORT}, ${CANDIDATE_AI_PORT})..."
  cleanup_candidates
  CLEANUP_CANDIDATES=1

  podman_detached run -d \
    --name "$AI_CAND_CONTAINER" \
    --network "$PODMAN_NETWORK" \
    --env-file "$AI_ENV_FILE" \
    -p "127.0.0.1:${CANDIDATE_AI_PORT}:8080" \
    "$AI_IMAGE" >/dev/null

  podman_detached run -d \
    --name "$BACKEND_CAND_CONTAINER" \
    --network "$PODMAN_NETWORK" \
    --env-file "$BACKEND_ENV_FILE" \
    -v "${UPLOADS_VOLUME}:${UPLOADS_MOUNT_PATH}" \
    -p "127.0.0.1:${CANDIDATE_BACKEND_PORT}:8000" \
    "$BACKEND_IMAGE" >/dev/null

  podman_detached run -d \
    --name "$WEB_CAND_CONTAINER" \
    --network "$PODMAN_NETWORK" \
    --env-file "$WEB_ENV_FILE" \
    -p "127.0.0.1:${CANDIDATE_WEB_PORT}:3000" \
    "$WEB_IMAGE" >/dev/null

  # ---------------------------------------------------------------------------
  # Step 7: Verify candidate health and synthetic auth probe
  # ---------------------------------------------------------------------------
  log "Step 7/10: Verifying candidate health & synthetic auth probe..."
  hc_probe_ai_health "http://127.0.0.1:${CANDIDATE_AI_PORT}" 60
  hc_probe_web_health "http://127.0.0.1:${CANDIDATE_WEB_PORT}" 60
  hc_probe_backend_health "http://127.0.0.1:${CANDIDATE_BACKEND_PORT}" 60
  hc_probe_auth_login "http://127.0.0.1:${CANDIDATE_BACKEND_PORT}" 30

  # ---------------------------------------------------------------------------
  # Step 8: Clean up candidates & recreate active containers (rollback armed)
  # ---------------------------------------------------------------------------
  log "Step 8/10: Removing candidate containers and activating new containers..."
  cleanup_candidates
  CLEANUP_CANDIDATES=0
  ROLLBACK_ARMED=1

  start_active_pair "$BACKEND_IMAGE" "$WEB_IMAGE" \
    "$BACKEND_ENV_FILE" "$WEB_ENV_FILE" "$WORKER_ENV_FILE" \
    "$AI_IMAGE" "$AI_ENV_FILE" "$KNOWLEDGE_WORKER_ENV_FILE"

  # ---------------------------------------------------------------------------
  # Step 9: Verify live public endpoints through Caddy + local loopback
  # ---------------------------------------------------------------------------
  log "Step 9/10: Verifying live public endpoints (https://${DOMAIN}) and loopback health..."
  hc_probe_ai_health "http://127.0.0.1:${AI_HOST_PORT}" 60
  hc_probe_backend_health "http://127.0.0.1:${BACKEND_HOST_PORT}" 60
  hc_probe_web_health "http://127.0.0.1:${WEB_HOST_PORT}" 60
  hc_probe_worker_health "$WORKER_CONTAINER" 30
  if is_knowledge_worker_enabled "$KNOWLEDGE_WORKER_ENV_FILE"; then
    hc_probe_knowledge_worker_health "$KNOWLEDGE_WORKER_CONTAINER" 30
  else
    log "Skipping health check for '$KNOWLEDGE_WORKER_CONTAINER' (AI/RAG disabled)."
  fi
  hc_probe_public_page "https://${DOMAIN}/" 30
  hc_probe_public_page "https://${DOMAIN}/login" 30
  hc_probe_auth_capabilities "https://${DOMAIN}/api/v1/auth/capabilities" 30
  hc_probe_auth_unauthenticated "GET" "https://${DOMAIN}/api/v1/auth/me" 30
  hc_probe_auth_unauthenticated "POST" "https://${DOMAIN}/api/v1/auth/refresh" 30

  # ---------------------------------------------------------------------------
  # Step 10: Write current.env, prune dangling images, disarm traps
  # ---------------------------------------------------------------------------
  log "Step 10/10: Finalizing release metadata and pruning dangling images..."
  ROLLBACK_ARMED=0
  local prod_env_sha=""
  if [[ -f "$ENV_FILE" ]]; then
    prod_env_sha="$(sha256sum "$ENV_FILE" | awk '{print $1}')"
  fi
  write_release_env "$CURRENT_ENV_FILE" \
    "WEB_IMAGE=${WEB_IMAGE}" \
    "BACKEND_IMAGE=${BACKEND_IMAGE}" \
    "MIGRATE_IMAGE=${MIGRATE_IMAGE}" \
    "AI_IMAGE=${AI_IMAGE}" \
    "POSTGRES_PROVIDER=${POSTGRES_PROVIDER}" \
    "QDRANT_PROVIDER=${QDRANT_PROVIDER}" \
    "PROD_ENV_SHA256=${prod_env_sha}" \
    "KNOWLEDGE_WORKER_ENABLED=$(is_knowledge_worker_enabled && printf true || printf false)" \
    "OCI_VAULT_ENABLED=$([[ -n "$OCI_VERSION_FILE" ]] && printf true || printf false)" \
    "DEPLOYED_AT=$(date -u +"%Y-%m-%dT%H:%M:%SZ")"

  if [[ -n "$OCI_VERSION_FILE" ]]; then
    local secret_versions_tmp
    secret_versions_tmp="$(mktemp "${RELEASES_DIR}/.current-secrets.XXXXXX")"
    cp "$OCI_VERSION_FILE" "$secret_versions_tmp"
    chmod 600 "$secret_versions_tmp"
    mv "$secret_versions_tmp" "$CURRENT_SECRETS_FILE"
  fi

  podman image prune -f >/dev/null 2>&1 || true
  cleanup_runtime_env
  trap - EXIT
  log "Deployment completed successfully."
}

main "$@"
