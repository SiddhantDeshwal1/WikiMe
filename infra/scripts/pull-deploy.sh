#!/usr/bin/env bash
# Zero-SSH GHCR image poller for WikiMe rootless Podman deployments.
# Pulls :production tags, resolves immutable @sha256 digests, and delegates
# to deploy.sh only when a digest changed or an active container is not running.

set -euo pipefail

# -----------------------------------------------------------------------------
# Configuration & Constants
# -----------------------------------------------------------------------------
DEPLOY_ROOT="${DEPLOY_ROOT:-/opt/wikime}"
ENV_FILE="${ENV_FILE:-${DEPLOY_ROOT}/env/prod.env}"
CURRENT_ENV_FILE="${CURRENT_ENV_FILE:-${DEPLOY_ROOT}/releases/current.env}"
PULL_LOCK_FILE="${PULL_LOCK_FILE:-${DEPLOY_ROOT}/releases/pull.lock}"
DEPLOY_SCRIPT="${DEPLOY_SCRIPT:-${DEPLOY_ROOT}/bin/deploy.sh}"
BOOTSTRAP_VERSION_FILE="${BOOTSTRAP_VERSION_FILE:-${DEPLOY_ROOT}/bootstrap.version}"

GHCR_OWNER="${GHCR_OWNER:-}"
IMAGE_TAG="${IMAGE_TAG:-}"
WEB_CONTAINER="${WEB_CONTAINER:-wikime-web}"
BACKEND_CONTAINER="${BACKEND_CONTAINER:-wikime-backend}"
WORKER_CONTAINER="${WORKER_CONTAINER:-wikime-outbox-worker}"
PODMAN_BIN="${PODMAN_BIN:-podman}"

# Ensure rootless Podman runtime directory is set for systemd/non-interactive runs.
if [[ -z "${XDG_RUNTIME_DIR:-}" ]]; then
  current_uid="$(id -u)"
  if [[ -d "/run/user/${current_uid}" ]]; then
    export XDG_RUNTIME_DIR="/run/user/${current_uid}"
  fi
fi

log() {
  printf '[%s] [pull-deploy] %s\n' "$(date -u +"%Y-%m-%dT%H:%M:%SZ")" "$*"
}

err() {
  printf '[%s] [pull-deploy] ERROR: %s\n' "$(date -u +"%Y-%m-%dT%H:%M:%SZ")" "$*" >&2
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

resolve_image_digest() {
  local repo="$1"
  local tag_ref="$2"
  local digest_ref=""
  local line=""

  while IFS= read -r line; do
    if [[ "$line" == "${repo}@sha256:"* ]] && [[ "$line" =~ ^[^[:space:]]+@sha256:[a-fA-F0-9]{64}$ ]]; then
      digest_ref="$line"
      break
    fi
  done < <("$PODMAN_BIN" image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$tag_ref" 2>/dev/null || true)

  if [[ -z "$digest_ref" ]]; then
    digest_ref="$("$PODMAN_BIN" image inspect --format '{{index .RepoDigests 0}}' "$tag_ref" 2>/dev/null || true)"
  fi

  if [[ ! "$digest_ref" =~ ^[^[:space:]]+@sha256:[a-fA-F0-9]{64}$ ]]; then
    err "Failed to resolve immutable @sha256 digest for '${tag_ref}' (got: '${digest_ref:-empty}')."
    return 1
  fi

  printf '%s' "$digest_ref"
}

container_is_running() {
  local cname="$1"
  local running
  running="$("$PODMAN_BIN" inspect -f '{{.State.Running}}' "$cname" 2>/dev/null || echo "false")"
  [[ "$running" == "true" ]]
}

main() {
  local lock_dir
  local web_repo backend_repo migrate_repo
  local web_tag_ref backend_tag_ref migrate_tag_ref
  local new_web_image new_backend_image new_migrate_image
  local cur_web_image cur_backend_image cur_migrate_image

  # ---------------------------------------------------------------------------
  # Step 1: Acquire non-blocking exclusive flock on pull.lock
  # ---------------------------------------------------------------------------
  lock_dir="$(dirname "$PULL_LOCK_FILE")"
  if [[ ! -d "$lock_dir" ]]; then
    err "Releases directory '$lock_dir' does not exist. Run the manual Ansible bootstrap first."
    exit 1
  fi
  exec 8>"$PULL_LOCK_FILE"
  if ! flock -n 8; then
    log "Another pull-deploy check is already in progress (lock held on $PULL_LOCK_FILE); exiting cleanly."
    exit 0
  fi

  # ---------------------------------------------------------------------------
  # Step 2: Verify bootstrap completed and resolve GHCR configuration
  # ---------------------------------------------------------------------------
  if [[ ! -f "$BOOTSTRAP_VERSION_FILE" ]]; then
    err "Missing '$BOOTSTRAP_VERSION_FILE'. Run the manual Ansible bootstrap before running pull-deploy."
    exit 1
  fi

  if [[ -z "$GHCR_OWNER" ]]; then
    GHCR_OWNER="$(read_env_key "$ENV_FILE" "GHCR_OWNER")"
  fi
  GHCR_OWNER="${GHCR_OWNER:-siddhantdeshwal1}"
  GHCR_OWNER="${GHCR_OWNER,,}"

  if [[ -z "$IMAGE_TAG" ]]; then
    IMAGE_TAG="$(read_env_key "$ENV_FILE" "IMAGE_TAG")"
  fi
  IMAGE_TAG="${IMAGE_TAG:-production}"

  web_repo="ghcr.io/${GHCR_OWNER}/wikime-web"
  backend_repo="ghcr.io/${GHCR_OWNER}/wikime-backend"
  migrate_repo="ghcr.io/${GHCR_OWNER}/wikime-db-migrate"

  web_tag_ref="${web_repo}:${IMAGE_TAG}"
  backend_tag_ref="${backend_repo}:${IMAGE_TAG}"
  migrate_tag_ref="${migrate_repo}:${IMAGE_TAG}"

  # ---------------------------------------------------------------------------
  # Step 3: Pull :production images from GHCR
  # ---------------------------------------------------------------------------
  log "Pulling images (${web_tag_ref}, ${backend_tag_ref}, ${migrate_tag_ref})..."
  "$PODMAN_BIN" pull --quiet "$web_tag_ref" >/dev/null
  "$PODMAN_BIN" pull --quiet "$backend_tag_ref" >/dev/null
  "$PODMAN_BIN" pull --quiet "$migrate_tag_ref" >/dev/null

  # ---------------------------------------------------------------------------
  # Step 4: Resolve immutable @sha256:... digests
  # ---------------------------------------------------------------------------
  new_web_image="$(resolve_image_digest "$web_repo" "$web_tag_ref")"
  new_backend_image="$(resolve_image_digest "$backend_repo" "$backend_tag_ref")"
  new_migrate_image="$(resolve_image_digest "$migrate_repo" "$migrate_tag_ref")"

  # ---------------------------------------------------------------------------
  # Step 5: Compare against current.env and verify active containers are running
  # ---------------------------------------------------------------------------
  cur_web_image="$(read_env_key "$CURRENT_ENV_FILE" "WEB_IMAGE")"
  cur_backend_image="$(read_env_key "$CURRENT_ENV_FILE" "BACKEND_IMAGE")"
  cur_migrate_image="$(read_env_key "$CURRENT_ENV_FILE" "MIGRATE_IMAGE")"

  if [[ "$new_web_image" == "$cur_web_image" ]] \
    && [[ "$new_backend_image" == "$cur_backend_image" ]] \
    && [[ "$new_migrate_image" == "$cur_migrate_image" ]]; then
    if container_is_running "$WEB_CONTAINER" \
      && container_is_running "$BACKEND_CONTAINER" \
      && container_is_running "$WORKER_CONTAINER"; then
      log "No image digest changes detected; skipping deploy."
      exit 0
    fi
    log "Image digests match current release, but active containers are not all running; triggering deploy."
  else
    log "Detected new image digest(s); triggering deploy."
  fi

  # ---------------------------------------------------------------------------
  # Step 6: Release pull lock FD and delegate to deploy.sh
  # ---------------------------------------------------------------------------
  if [[ ! -x "$DEPLOY_SCRIPT" ]]; then
    err "Deploy script '$DEPLOY_SCRIPT' does not exist or is not executable."
    exit 1
  fi

  log "Handing off to '$DEPLOY_SCRIPT'..."
  unset WEB_IMAGE BACKEND_IMAGE MIGRATE_IMAGE
  exec 8>&-
  exec "$DEPLOY_SCRIPT" "$new_web_image" "$new_backend_image" "$new_migrate_image"
}

main "$@"
