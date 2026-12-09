#!/usr/bin/env bash
# Automated integration tests for pull-deploy.sh using mocked podman and deploy.sh.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PULL_DEPLOY_SCRIPT="${PULL_DEPLOY_SCRIPT:-${SCRIPT_DIR}/pull-deploy.sh}"

TEST_DIR=""

cleanup() {
  if [[ -n "$TEST_DIR" && -d "$TEST_DIR" ]]; then
    rm -rf "$TEST_DIR"
  fi
}
trap cleanup EXIT

fail() {
  printf 'FAIL: %s\n' "$*" >&2
  exit 1
}

pass() {
  printf 'PASS: %s\n' "$*"
}

assert_eq() {
  local label="$1"
  local expected="$2"
  local actual="$3"
  if [[ "$expected" != "$actual" ]]; then
    fail "${label}: expected '${expected}', got '${actual}'"
  fi
}

read_kv() {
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

write_digests() {
  local map_file="$1"
  local web_digest="$2"
  local backend_digest="$3"
  local migrate_digest="$4"
  cat > "$map_file" <<EOF
ghcr.io/testowner/wikime-web:main=${web_digest}
ghcr.io/testowner/wikime-backend:main=${backend_digest}
ghcr.io/testowner/wikime-db-migrate:main=${migrate_digest}
EOF
}

deploy_call_count() {
  local log_file="$1"
  if [[ ! -f "$log_file" ]]; then
    printf '0'
    return 0
  fi
  wc -l < "$log_file" | tr -d '[:space:]'
}

create_mocks() {
  local bin_dir="$1"
  local mock_podman="${bin_dir}/podman"
  local mock_deploy="${bin_dir}/deploy.sh"
  local mock_fetch="${bin_dir}/fetch-oci-secrets.py"

  cat > "$mock_podman" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail

STATE_DIR="${MOCK_STATE_DIR:?}"
DIGEST_MAP="${STATE_DIR}/digests.map"
CONTAINERS_FILE="${STATE_DIR}/containers_running"
PODMAN_LOG="${STATE_DIR}/podman_calls.log"

printf '%s\n' "$*" >> "$PODMAN_LOG"

cmd="${1:-}"
if [[ "$#" -gt 0 ]]; then
  shift
fi

if [[ "$cmd" == "image" || "$cmd" == "container" ]]; then
  sub="${1:-}"
  if [[ "$#" -gt 0 ]]; then
    shift
  fi
  cmd="${cmd}_${sub}"
fi

lookup_digest() {
  local ref="$1"
  local line
  line="$(grep -F "${ref}=" "$DIGEST_MAP" | tail -n 1 || true)"
  if [[ -n "$line" ]]; then
    printf '%s' "${line#*=}"
    return 0
  fi
  return 1
}

case "$cmd" in
  pull|image_pull)
    target=""
    for arg in "$@"; do
      case "$arg" in
        -*) ;;
        *) target="$arg" ;;
      esac
    done
    [[ -n "$target" ]] || { printf 'mock podman pull: missing image\n' >&2; exit 1; }
    lookup_digest "$target" >/dev/null || {
      printf 'mock podman pull: unknown image %s\n' "$target" >&2
      exit 1
    }
    printf 'Trying to pull %s...\n' "$target"
    ;;

  inspect|image_inspect|container_inspect)
    format_str=""
    targets=()
    while [[ "$#" -gt 0 ]]; do
      case "$1" in
        -f|--format)
          format_str="${2:-}"
          shift 2
          ;;
        -f=*|--format=*)
          format_str="${1#*=}"
          shift
          ;;
        --type)
          shift 2
          ;;
        --type=*)
          shift
          ;;
        -*)
          shift
          ;;
        *)
          targets+=("$1")
          shift
          ;;
      esac
    done

    for target in "${targets[@]}"; do
      if [[ "$format_str" == *"State.Running"* || "$format_str" == *"State.Status"* || "$target" == "wikime-web" || "$target" == "wikime-backend" ]]; then
        running="false"
        if [[ -f "$CONTAINERS_FILE" ]]; then
          running="$(tr -d '[:space:]' < "$CONTAINERS_FILE")"
        fi
        if [[ "$format_str" == *"State.Status"* ]]; then
          if [[ "$running" == "true" ]]; then
            printf 'running\n'
          else
            printf 'exited\n'
          fi
        else
          printf '%s\n' "$running"
        fi
      else
        if [[ "$format_str" == *"org.opencontainers.image.revision"* ]]; then
          if [[ "${MOCK_MIXED_REVISION:-false}" == "true" && "$target" == *"wikime-db-migrate"* ]]; then
            printf '%s\n' 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'
          else
            printf '%s\n' "${MOCK_SOURCE_REVISION:-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}"
          fi
          continue
        fi
        digest_ref="$(lookup_digest "$target" || true)"
        if [[ -z "$digest_ref" ]]; then
          printf 'mock podman inspect: unknown target %s\n' "$target" >&2
          exit 1
        fi
        if [[ "$format_str" == *"json"* ]]; then
          printf '["%s"]\n' "$digest_ref"
        elif [[ "$format_str" == *"index"* || "$format_str" == *"range"* ]]; then
          printf '%s\n' "$digest_ref"
        elif [[ "$format_str" == *".RepoDigests"* ]]; then
          printf '[%s]\n' "$digest_ref"
        else
          printf '%s\n' "$digest_ref"
        fi
      fi
    done
    ;;

  container_exists)
    running="false"
    if [[ -f "$CONTAINERS_FILE" ]]; then
      running="$(tr -d '[:space:]' < "$CONTAINERS_FILE")"
    fi
    [[ "$running" == "true" ]]
    ;;

  image_exists)
    exit 0
    ;;

  ps)
    running="false"
    if [[ -f "$CONTAINERS_FILE" ]]; then
      running="$(tr -d '[:space:]' < "$CONTAINERS_FILE")"
    fi
    if [[ "$running" == "true" ]]; then
      printf 'wikime-web\nwikime-backend\n'
    fi
    ;;

  *)
    ;;
esac
EOF

  cat > "$mock_deploy" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail

STATE_DIR="${MOCK_STATE_DIR:?}"
DEPLOY_LOG="${STATE_DIR}/deploy_calls.log"
LAST_DEPLOY="${STATE_DIR}/last_deploy.env"
CURRENT_ENV="${CURRENT_ENV_FILE:?}"

web_img="${WEB_IMAGE:-}"
backend_img="${BACKEND_IMAGE:-}"
migrate_img="${MIGRATE_IMAGE:-}"
positional=()
raw_args="$*"

while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --web-image)
      web_img="${2:-}"
      shift 2
      ;;
    --backend-image)
      backend_img="${2:-}"
      shift 2
      ;;
    --migrate-image)
      migrate_img="${2:-}"
      shift 2
      ;;
    *)
      positional+=("$1")
      shift
      ;;
  esac
done

if [[ "${#positional[@]}" -eq 3 ]]; then
  web_img="${web_img:-${positional[0]}}"
  backend_img="${backend_img:-${positional[1]}}"
  migrate_img="${migrate_img:-${positional[2]}}"
elif [[ "${#positional[@]}" -ne 0 ]]; then
  printf 'mock deploy.sh: unexpected positional args (%d): %s\n' "${#positional[@]}" "$raw_args" >&2
  exit 1
fi

digest_re='^[^[:space:]]+@sha256:[a-fA-F0-9]{64}$'
for pair in "WEB_IMAGE:${web_img}" "BACKEND_IMAGE:${backend_img}" "MIGRATE_IMAGE:${migrate_img}"; do
  key="${pair%%:*}"
  val="${pair#*:}"
  if [[ ! "$val" =~ $digest_re ]]; then
    printf 'mock deploy.sh: invalid %s=%s\n' "$key" "$val" >&2
    exit 1
  fi
done

printf 'WEB_IMAGE=%s BACKEND_IMAGE=%s MIGRATE_IMAGE=%s\n' "$web_img" "$backend_img" "$migrate_img" >> "$DEPLOY_LOG"
{
  printf 'WEB_IMAGE=%s\n' "$web_img"
  printf 'BACKEND_IMAGE=%s\n' "$backend_img"
  printf 'MIGRATE_IMAGE=%s\n' "$migrate_img"
  printf 'RAW_ARGS=%s\n' "$raw_args"
} > "$LAST_DEPLOY"

mkdir -p "$(dirname "$CURRENT_ENV")"
{
  printf 'WEB_IMAGE=%s\n' "$web_img"
  printf 'BACKEND_IMAGE=%s\n' "$backend_img"
  printf 'MIGRATE_IMAGE=%s\n' "$migrate_img"
  printf 'OCI_VAULT_ENABLED=%s\n' "${MOCK_VAULT_ENABLED:-false}"
  printf 'DEPLOYED_AT=2026-12-01T00:00:00Z\n'
} > "$CURRENT_ENV"
if [[ "${MOCK_VAULT_ENABLED:-false}" == "true" ]]; then
  cp "${OCI_PIN_VERSIONS_FILE:?}" "${CURRENT_SECRETS_FILE:?}"
fi
EOF

  cat > "$mock_fetch" <<'EOF'
#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

target = Path(sys.argv[sys.argv.index("--versions-file") + 1])
target.write_text(json.dumps({"JWT_SECRET": {"secret_name": "alpha-home-01-wikime-jwt-secret", "version_number": int(os.environ.get("MOCK_SECRET_VERSION", "1"))}}, sort_keys=True), encoding="utf-8")
EOF

  chmod +x "$mock_podman" "$mock_deploy" "$mock_fetch"
}

main() {
  if [[ ! -x "$PULL_DEPLOY_SCRIPT" ]]; then
    fail "pull-deploy.sh not found or not executable at: ${PULL_DEPLOY_SCRIPT}"
  fi

  TEST_DIR="$(mktemp -d)"
  local bin_dir="${TEST_DIR}/bin"
  local state_dir="${TEST_DIR}/state"
  local deploy_root="${TEST_DIR}/deploy_root"
  local env_file="${deploy_root}/env/prod.env"
  local current_env_file="${deploy_root}/releases/current.env"
  local pull_lock_file="${deploy_root}/releases/pull.lock"
  local digest_map="${state_dir}/digests.map"
  local containers_file="${state_dir}/containers_running"
  local deploy_calls_log="${state_dir}/deploy_calls.log"
  local last_deploy_env="${state_dir}/last_deploy.env"
  local podman_calls_log="${state_dir}/podman_calls.log"
  local current_secrets_file="${deploy_root}/releases/current-secrets.json"

  mkdir -p "$bin_dir" "$state_dir" "${deploy_root}/env" "${deploy_root}/releases"
  create_mocks "$bin_dir"

  printf '1\n' > "${deploy_root}/bootstrap.version"
  printf 'GHCR_OWNER=testowner\n' > "$env_file"

  export MOCK_STATE_DIR="$state_dir"
  export DEPLOY_ROOT="$deploy_root"
  export ENV_FILE="$env_file"
  export CURRENT_ENV_FILE="$current_env_file"
  export PULL_LOCK_FILE="$pull_lock_file"
  export DEPLOY_SCRIPT="${bin_dir}/deploy.sh"
  export GHCR_OWNER="testowner"
  export IMAGE_TAG="main"
  export PODMAN_BIN="${bin_dir}/podman"
  export OCI_FETCH_SCRIPT="${bin_dir}/fetch-oci-secrets.py"
  export CURRENT_SECRETS_FILE="$current_secrets_file"
  export PATH="${bin_dir}:${PATH}"

  local web_v1="ghcr.io/testowner/wikime-web@sha256:1111111111111111111111111111111111111111111111111111111111111111"
  local backend_v1="ghcr.io/testowner/wikime-backend@sha256:2222222222222222222222222222222222222222222222222222222222222222"
  local migrate_v1="ghcr.io/testowner/wikime-db-migrate@sha256:3333333333333333333333333333333333333333333333333333333333333333"
  local web_v2="ghcr.io/testowner/wikime-web@sha256:4444444444444444444444444444444444444444444444444444444444444444"

  # ---------------------------------------------------------------------------
  # Scenario 1: First deploy (no current.env)
  # ---------------------------------------------------------------------------
  rm -f "$current_env_file"
  printf 'false\n' > "$containers_file"
  write_digests "$digest_map" "$web_v1" "$backend_v1" "$migrate_v1"

  "$PULL_DEPLOY_SCRIPT"

  assert_eq "Scenario 1 deploy count" "1" "$(deploy_call_count "$deploy_calls_log")"
  assert_eq "Scenario 1 WEB_IMAGE" "$web_v1" "$(read_kv "$last_deploy_env" "WEB_IMAGE")"
  assert_eq "Scenario 1 BACKEND_IMAGE" "$backend_v1" "$(read_kv "$last_deploy_env" "BACKEND_IMAGE")"
  assert_eq "Scenario 1 MIGRATE_IMAGE" "$migrate_v1" "$(read_kv "$last_deploy_env" "MIGRATE_IMAGE")"
  if ! grep -q "pull .*wikime-web:main" "$podman_calls_log"; then
    fail "Scenario 1: expected podman pull for wikime-web:main"
  fi
  pass "Scenario 1 (first deploy without current.env invokes deploy.sh with 3 immutable digests)"

  # ---------------------------------------------------------------------------
  # Scenario 2: No-op poll (current.env matches digests & containers running)
  # ---------------------------------------------------------------------------
  [[ -f "$current_env_file" ]] || fail "Scenario 2 setup: current.env missing"
  printf 'true\n' > "$containers_file"

  "$PULL_DEPLOY_SCRIPT"

  assert_eq "Scenario 2 deploy count unchanged" "1" "$(deploy_call_count "$deploy_calls_log")"
  pass "Scenario 2 (no-op poll with matching digests and running containers skips deploy.sh)"

  # ---------------------------------------------------------------------------
  # Scenario 3: Updated digest poll (wikime-web digest changes)
  # ---------------------------------------------------------------------------
  write_digests "$digest_map" "$web_v2" "$backend_v1" "$migrate_v1"
  printf 'true\n' > "$containers_file"

  "$PULL_DEPLOY_SCRIPT"

  assert_eq "Scenario 3 deploy count incremented" "2" "$(deploy_call_count "$deploy_calls_log")"
  assert_eq "Scenario 3 WEB_IMAGE updated" "$web_v2" "$(read_kv "$last_deploy_env" "WEB_IMAGE")"
  assert_eq "Scenario 3 BACKEND_IMAGE" "$backend_v1" "$(read_kv "$last_deploy_env" "BACKEND_IMAGE")"
  assert_eq "Scenario 3 MIGRATE_IMAGE" "$migrate_v1" "$(read_kv "$last_deploy_env" "MIGRATE_IMAGE")"
  pass "Scenario 3 (updated wikime-web digest invokes deploy.sh with updated 3 digests)"

  # Scenario 4: A Vault version change deploys unchanged image digests.
  printf 'OCI_VAULT_ENABLED=true\n' > "${deploy_root}/env/oci-vault.env"
  mkdir -p "${deploy_root}/config"
  printf '{}\n' > "${deploy_root}/config/oci-secrets.json"
  export MOCK_VAULT_ENABLED=true MOCK_SECRET_VERSION=1
  printf 'OCI_VAULT_ENABLED=true\n' >> "$current_env_file"
  printf '{"JWT_SECRET": {"secret_name": "alpha-home-01-wikime-jwt-secret", "version_number": 1}}' > "$current_secrets_file"
  "$PULL_DEPLOY_SCRIPT"
  assert_eq "Scenario 4 baseline unchanged" "2" "$(deploy_call_count "$deploy_calls_log")"
  export MOCK_SECRET_VERSION=2
  "$PULL_DEPLOY_SCRIPT"
  assert_eq "Scenario 4 secret-only deploy" "3" "$(deploy_call_count "$deploy_calls_log")"
  pass "Scenario 4 (Vault version change deploys unchanged images)"

  export MOCK_MIXED_REVISION=true MOCK_SECRET_VERSION=3
  "$PULL_DEPLOY_SCRIPT"
  assert_eq "Scenario 5 mixed commits skipped" "3" "$(deploy_call_count "$deploy_calls_log")"
  pass "Scenario 5 (mixed production image commits are skipped)"
}

main "$@"
