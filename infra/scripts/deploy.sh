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
BOOTSTRAP_VERSION_FILE="${DEPLOY_ROOT}/bootstrap.version"
LOGS_DIR="${DEPLOY_ROOT}/logs"
LOCK_FILE="${RELEASES_DIR}/deploy.lock"
CURRENT_ENV_FILE="${RELEASES_DIR}/current.env"
PREVIOUS_ENV_FILE="${RELEASES_DIR}/previous.env"

PODMAN_NETWORK="${PODMAN_NETWORK:-wikime-net}"
POSTGRES_CONTAINER="${POSTGRES_CONTAINER:-wikime-postgres}"
BACKEND_CONTAINER="${BACKEND_CONTAINER:-wikime-backend}"
WEB_CONTAINER="${WEB_CONTAINER:-wikime-web}"
BACKEND_CAND_CONTAINER="${BACKEND_CAND_CONTAINER:-wikime-backend-cand}"
WEB_CAND_CONTAINER="${WEB_CAND_CONTAINER:-wikime-web-cand}"

CANDIDATE_BACKEND_PORT="${CANDIDATE_BACKEND_PORT:-18100}"
CANDIDATE_WEB_PORT="${CANDIDATE_WEB_PORT:-13001}"
BACKEND_HOST_PORT="${BACKEND_HOST_PORT:-}"
WEB_HOST_PORT="${WEB_HOST_PORT:-}"
DOMAIN="${DOMAIN:-}"

MIN_FREE_KB="${MIN_FREE_KB:-2097152}"
EXPECTED_BOOTSTRAP_VERSION="1"

WEB_IMAGE="${WEB_IMAGE:-}"
BACKEND_IMAGE="${BACKEND_IMAGE:-}"
MIGRATE_IMAGE="${MIGRATE_IMAGE:-}"

PREV_WEB_IMAGE=""
PREV_BACKEND_IMAGE=""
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
  deploy.sh --web-image <ref@sha256:...> --backend-image <ref@sha256:...> --migrate-image <ref@sha256:...>
  deploy.sh <web-image@sha256:...> <backend-image@sha256:...> <migrate-image@sha256:...>

Environment variables WEB_IMAGE, BACKEND_IMAGE, and MIGRATE_IMAGE are also supported.
All three image references must be immutable @sha256:<64-hex> digests.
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
    if [[ "${#positional[@]}" -ne 3 ]]; then
      err "Expected either 0 or 3 positional arguments (<web> <backend> <migrate>), got ${#positional[@]}"
      usage >&2
      return 1
    fi
    WEB_IMAGE="${WEB_IMAGE:-${positional[0]}}"
    BACKEND_IMAGE="${BACKEND_IMAGE:-${positional[1]}}"
    MIGRATE_IMAGE="${MIGRATE_IMAGE:-${positional[2]}}"
  fi

  validate_digest_ref "WEB_IMAGE" "$WEB_IMAGE"
  validate_digest_ref "BACKEND_IMAGE" "$BACKEND_IMAGE"
  validate_digest_ref "MIGRATE_IMAGE" "$MIGRATE_IMAGE"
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

start_active_pair() {
  local backend_img="$1"
  local web_img="$2"

  podman rm -f "$BACKEND_CONTAINER" "$WEB_CONTAINER" >/dev/null 2>&1 || true

  podman_detached run -d \
    --name "$BACKEND_CONTAINER" \
    --restart=unless-stopped \
    --network "$PODMAN_NETWORK" \
    --env-file "$ENV_FILE" \
    -p "127.0.0.1:${BACKEND_HOST_PORT}:8000" \
    "$backend_img" >/dev/null

  podman_detached run -d \
    --name "$WEB_CONTAINER" \
    --restart=unless-stopped \
    --network "$PODMAN_NETWORK" \
    --env-file "$ENV_FILE" \
    -p "127.0.0.1:${WEB_HOST_PORT}:3000" \
    "$web_img" >/dev/null
}

cleanup_candidates() {
  podman rm -f "$BACKEND_CAND_CONTAINER" "$WEB_CAND_CONTAINER" >/dev/null 2>&1 || true
}

on_exit() {
  local exit_code=$?
  set +e

  if [[ "$exit_code" -ne 0 ]]; then
    local ts
    ts="$(date -u +"%Y%m%dT%H%M%SZ")"

    if [[ "$CLEANUP_CANDIDATES" -eq 1 ]]; then
      capture_container_logs "${LOGS_DIR}/candidate-failed-${ts}.log" \
        "$BACKEND_CAND_CONTAINER" "$WEB_CAND_CONTAINER"
      cleanup_candidates
    fi

    if [[ "$ROLLBACK_ARMED" -eq 1 ]]; then
      err "Activation or live verification failed (exit=${exit_code}); initiating automatic rollback."
      capture_container_logs "${LOGS_DIR}/failed-${ts}.log" \
        "$BACKEND_CONTAINER" "$WEB_CONTAINER"

      if [[ -n "$PREV_WEB_IMAGE" ]] && [[ -n "$PREV_BACKEND_IMAGE" ]]; then
        log "Restoring previous containers: backend=$PREV_BACKEND_IMAGE web=$PREV_WEB_IMAGE"
        if start_active_pair "$PREV_BACKEND_IMAGE" "$PREV_WEB_IMAGE" \
          && hc_probe_backend_health "http://127.0.0.1:${BACKEND_HOST_PORT}" 60 \
          && hc_probe_web_health "http://127.0.0.1:${WEB_HOST_PORT}" 60; then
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

  if [[ -z "${DOMAIN:-}" ]]; then
    DOMAIN="$(read_env_key "$ENV_FILE" "DOMAIN")"
  fi
  DOMAIN="${DOMAIN:-wikime.dev}"

  if [[ -z "${BACKEND_HOST_PORT:-}" ]]; then
    BACKEND_HOST_PORT="$(read_env_key "$ENV_FILE" "BACKEND_HOST_PORT")"
  fi
  BACKEND_HOST_PORT="${BACKEND_HOST_PORT:-8100}"

  if [[ -z "${WEB_HOST_PORT:-}" ]]; then
    WEB_HOST_PORT="$(read_env_key "$ENV_FILE" "WEB_HOST_PORT")"
  fi
  WEB_HOST_PORT="${WEB_HOST_PORT:-3001}"

  mkdir -p "$LOGS_DIR"
  wait_for_postgres_container

  # ---------------------------------------------------------------------------
  # Step 3: Save currently active digests to /opt/wikime/releases/previous.env
  # ---------------------------------------------------------------------------
  log "Step 3/10: Recording currently active image digests to $PREVIOUS_ENV_FILE..."
  PREV_WEB_IMAGE="$(resolve_active_digest "$WEB_CONTAINER" "WEB_IMAGE")"
  PREV_BACKEND_IMAGE="$(resolve_active_digest "$BACKEND_CONTAINER" "BACKEND_IMAGE")"
  write_release_env "$PREVIOUS_ENV_FILE" \
    "WEB_IMAGE=${PREV_WEB_IMAGE}" \
    "BACKEND_IMAGE=${PREV_BACKEND_IMAGE}" \
    "SAVED_AT=$(date -u +"%Y-%m-%dT%H:%M:%SZ")"

  # ---------------------------------------------------------------------------
  # Step 4: Pull all 3 candidate images by immutable digest
  # ---------------------------------------------------------------------------
  log "Step 4/10: Pulling candidate images by immutable digest..."
  podman pull "$WEB_IMAGE"
  podman pull "$BACKEND_IMAGE"
  podman pull "$MIGRATE_IMAGE"

  # ---------------------------------------------------------------------------
  # Step 5: Run forward-only migration and idempotent owner seed
  # ---------------------------------------------------------------------------
  log "Step 5/10: Running database migrations and idempotent owner seed..."
  podman run --rm \
    --network "$PODMAN_NETWORK" \
    --env-file "$ENV_FILE" \
    "$MIGRATE_IMAGE" migrate

  podman run --rm \
    --network "$PODMAN_NETWORK" \
    --env-file "$ENV_FILE" \
    "$MIGRATE_IMAGE" seed-owner

  # ---------------------------------------------------------------------------
  # Step 6: Start temporary candidate containers
  # ---------------------------------------------------------------------------
  log "Step 6/10: Starting temporary candidate containers (ports ${CANDIDATE_BACKEND_PORT}, ${CANDIDATE_WEB_PORT})..."
  cleanup_candidates
  CLEANUP_CANDIDATES=1

  podman_detached run -d \
    --name "$BACKEND_CAND_CONTAINER" \
    --network "$PODMAN_NETWORK" \
    --env-file "$ENV_FILE" \
    -p "127.0.0.1:${CANDIDATE_BACKEND_PORT}:8000" \
    "$BACKEND_IMAGE" >/dev/null

  podman_detached run -d \
    --name "$WEB_CAND_CONTAINER" \
    --network "$PODMAN_NETWORK" \
    --env-file "$ENV_FILE" \
    -p "127.0.0.1:${CANDIDATE_WEB_PORT}:3000" \
    "$WEB_IMAGE" >/dev/null

  # ---------------------------------------------------------------------------
  # Step 7: Verify candidate health and synthetic auth probe
  # ---------------------------------------------------------------------------
  log "Step 7/10: Verifying candidate health & synthetic auth probe..."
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

  start_active_pair "$BACKEND_IMAGE" "$WEB_IMAGE"

  # ---------------------------------------------------------------------------
  # Step 9: Verify live public endpoints through Caddy + local loopback
  # ---------------------------------------------------------------------------
  log "Step 9/10: Verifying live public endpoints (https://${DOMAIN}) and loopback health..."
  hc_probe_backend_health "http://127.0.0.1:${BACKEND_HOST_PORT}" 60
  hc_probe_web_health "http://127.0.0.1:${WEB_HOST_PORT}" 60
  hc_probe_public_page "https://${DOMAIN}/login" 30
  hc_probe_auth_unauthenticated "GET" "https://${DOMAIN}/api/v1/auth/me" 30
  hc_probe_auth_unauthenticated "POST" "https://${DOMAIN}/api/v1/auth/refresh" 30

  # ---------------------------------------------------------------------------
  # Step 10: Write current.env, prune dangling images, disarm traps
  # ---------------------------------------------------------------------------
  log "Step 10/10: Finalizing release metadata and pruning dangling images..."
  ROLLBACK_ARMED=0
  write_release_env "$CURRENT_ENV_FILE" \
    "WEB_IMAGE=${WEB_IMAGE}" \
    "BACKEND_IMAGE=${BACKEND_IMAGE}" \
    "MIGRATE_IMAGE=${MIGRATE_IMAGE}" \
    "DEPLOYED_AT=$(date -u +"%Y-%m-%dT%H:%M:%SZ")"

  podman image prune -f >/dev/null 2>&1 || true
  trap - EXIT
  log "Deployment completed successfully."
}

main "$@"
