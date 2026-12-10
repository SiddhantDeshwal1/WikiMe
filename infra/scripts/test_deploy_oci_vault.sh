#!/usr/bin/env bash
# Integration tests for deploy.sh OCI Vault secret injection, failure isolation, and cleanup.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEPLOY_SCRIPT="${SCRIPT_DIR}/deploy.sh"
OCI_MAP="${SCRIPT_DIR}/../config/oci-secrets.json"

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

create_mocks() {
  local bin_dir="$1"

  cat > "${bin_dir}/podman" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
STATE_DIR="${MOCK_STATE_DIR:?}"
printf '%s\n' "$*" >> "${STATE_DIR}/podman_calls.log"

cmd="${1:-}"
shift || true
if [[ "$cmd" == "image" || "$cmd" == "container" || "$cmd" == "network" ]]; then
  sub="${1:-}"
  shift || true
  cmd="${cmd}_${sub}"
fi

case "$cmd" in
  info|network_exists|container_exists|image_prune)
    exit 0
    ;;
  inspect)
    fmt=""
    target=""
    while [[ "$#" -gt 0 ]]; do
      case "$1" in
        -f|--format) fmt="${2:-}"; shift 2 ;;
        *) target="$1"; shift ;;
      esac
    done
    if [[ "$fmt" == *"State.Running"* ]]; then
      printf 'true\n'
    elif [[ "$fmt" == *"State.Health"* ]]; then
      printf 'healthy\n'
    elif [[ "$fmt" == *"Config.Healthcheck"* ]]; then
      printf 'false\n'
    elif [[ "$fmt" == *"ImageName"* ]]; then
      printf 'ghcr.io/test/%s@sha256:0000000000000000000000000000000000000000000000000000000000000000\n' "$target"
    fi
    ;;
  exec)
    if [[ "$*" == *" psql "* ]]; then
      cat >> "${STATE_DIR}/role_sql.log"
    fi
    exit 0
    ;;
  pull|rm)
    exit 0
    ;;
  run)
    name=""
    env_file=""
    args=("$@")
    for ((i=0; i<${#args[@]}; i++)); do
      if [[ "${args[$i]}" == "--name" ]]; then
        name="${args[$((i+1))]:-}"
      elif [[ "${args[$i]}" == "--env-file" ]]; then
        env_file="${args[$((i+1))]:-}"
      fi
    done
    if [[ -n "$env_file" && -f "$env_file" ]]; then
      label="${name:-oneshot}"
      if [[ -z "$name" ]]; then
        label="migrate_${args[-1]}"
      fi
      cp "$env_file" "${STATE_DIR}/seen_${label}.env"
    fi
    if [[ "${MOCK_MIGRATE_FAIL:-false}" == "true" && "${args[-1]}" == "migrate" ]]; then
      exit 1
    fi
    ;;
esac
EOF

  cat > "${bin_dir}/systemctl" <<'EOF'
#!/usr/bin/env bash
exit 0
EOF

  cat > "${bin_dir}/df" <<'EOF'
#!/usr/bin/env bash
printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\n'
printf '/dev/sda1 10000000 1000000 9000000 10%% /opt/wikime\n'
EOF

  cat > "${bin_dir}/curl" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
out_file=""
url=""
while [[ "$#" -gt 0 ]]; do
  case "$1" in
    -o) out_file="${2:-}"; shift 2 ;;
    -X|-H|-d|--max-time|-w) shift 2 ;;
    -s|-S|-sS|-f) shift ;;
    *) url="$1"; shift ;;
  esac
done
if [[ "$url" == *"/api/healthz"* ]]; then
  printf '{"status":"ok"}' > "$out_file"
  printf '200'
elif [[ "$url" == *":18080/healthz"* || "$url" == *":8080/healthz"* ]]; then
  printf '{"status":"healthy","service":"wikime-ai"}' > "$out_file"
  printf '200'
elif [[ "$url" == *"/healthz"* ]]; then
  printf '{"status":"ok","database":"ok"}' > "$out_file"
  printf '200'
elif [[ "$url" == *"/api/v1/auth/capabilities"* ]]; then
  printf '{"email_signup":{"enabled":true},"oauth":{"google":{"enabled":false},"github":{"enabled":false}}}' > "$out_file"
  printf '200'
elif [[ "$url" == *"/api/v1/auth/"* ]]; then
  printf '{"detail":"unauthorized"}' > "$out_file"
  printf '401'
else
  printf '<html>ok</html>' > "$out_file"
  printf '200'
fi
EOF

  cat > "${bin_dir}/mock-fetch-oci.py" <<'EOF'
#!/usr/bin/env python3
import os
import sys
from pathlib import Path

mode = os.environ.get("MOCK_FETCH_MODE", "ok")
if mode == "fail":
    print("ERROR: MISSING JWT_SECRET <- alpha-home-01-wikime-jwt-secret", file=sys.stderr)
    sys.exit(1)

write_dir = Path(sys.argv[sys.argv.index("--write-dir") + 1])
write_dir.mkdir(parents=True, exist_ok=True)
old = "--pin-versions" in sys.argv
db_password = "dbpass" if old else os.environ.get("MOCK_DB_PASSWORD", "dbpass")
if "--versions-file" in sys.argv:
    import json
    version_path = Path(sys.argv[sys.argv.index("--versions-file") + 1])
    version_path.write_text(json.dumps({"POSTGRES_PASSWORD": {"secret_name": "alpha-home-01-wikime-postgres-password", "version_number": 1 if old else int(os.environ.get("MOCK_SECRET_VERSION", "1"))}}), encoding="utf-8")
files = {
    "postgres.env": f"POSTGRES_PASSWORD={db_password}\nPOSTGRES_USER=wikime\nPOSTGRES_DB=wikime\n",
    "backend.env": "DOMAIN=wikime.dev\nWEB_HOST_PORT=13001\nBACKEND_HOST_PORT=18100\nAI_HOST_PORT=18080\nJWT_SECRET=super_secret_jwt_value_0123456789abcdef\nAI_INTERNAL_TOKEN=internal_ai_tok_123\nPOSTGRES_URL=postgresql://wikime:dbpass@wikime-postgres:5432/wikime\n",
    "worker.env": "DOMAIN=wikime.dev\nJWT_SECRET=super_secret_jwt_value_0123456789abcdef\nPOSTGRES_URL=postgresql://wikime:dbpass@wikime-postgres:5432/wikime\n",
    "migrate.env": "POSTGRES_URL=postgresql://wikime:dbpass@wikime-postgres:5432/wikime\nQDRANT_URL=http://wikime-qdrant:6333\nQDRANT_API_KEY=qdrant_key_123\nOWNER_EMAIL=owner@wikime.dev\nOWNER_PASSWORD_HASH=$argon2id$v=19$m=65536,t=3,p=4$salt$hash\n",
    "web.env": "DOMAIN=wikime.dev\nWEB_HOST_PORT=13001\nPUBLIC_WEB_URL=https://wikime.dev\n",
    "ai.env": "DOMAIN=wikime.dev\nAI_HOST_PORT=18080\nQDRANT_URL=http://wikime-qdrant:6333\nNVIDIA_API_KEY=nvapi_test_secret_123\nAI_INTERNAL_TOKEN=internal_ai_tok_123\nQDRANT_API_KEY=qdrant_key_123\nPOSTGRES_URL=postgresql://wikime:dbpass@wikime-postgres:5432/wikime\n",
    "knowledge_worker.env": "DOMAIN=wikime.dev\nQDRANT_URL=http://wikime-qdrant:6333\nNVIDIA_API_KEY=nvapi_test_secret_123\nQDRANT_API_KEY=qdrant_key_123\nPOSTGRES_URL=postgresql://wikime:dbpass@wikime-postgres:5432/wikime\n",
    "qdrant.env": "QDRANT__SERVICE__API_KEY=qdrant_key_123\nQDRANT_API_KEY=qdrant_key_123\n",
}
for name, content in files.items():
    p = write_dir / name
    p.write_text(content, encoding="utf-8")
    os.chmod(p, 0o600)
print("Fetched 6 secret(s) from OCI Vault and wrote 8 scoped env file(s).")
EOF

  chmod +x "${bin_dir}/podman" "${bin_dir}/systemctl" "${bin_dir}/df" "${bin_dir}/curl" "${bin_dir}/mock-fetch-oci.py"
}

main() {
  TEST_DIR="$(mktemp -d)"
  local bin_dir="${TEST_DIR}/bin"
  local state_dir="${TEST_DIR}/state"
  local deploy_root="${TEST_DIR}/opt_wikime"
  local runtime_dir="${TEST_DIR}/run_user"

  mkdir -p "$bin_dir" "$state_dir" "$runtime_dir" \
    "${deploy_root}/env" "${deploy_root}/config" "${deploy_root}/releases" "${deploy_root}/logs"
  create_mocks "$bin_dir"

  printf 'BOOTSTRAP_VERSION=1\n' > "${deploy_root}/bootstrap.version"
  cat > "${deploy_root}/env/prod.env" <<'EOF'
DOMAIN=wikime.dev
WEB_HOST_PORT=13001
BACKEND_HOST_PORT=18100
AI_HOST_PORT=18080
PUBLIC_WEB_URL=https://wikime.dev
EOF
  chmod 600 "${deploy_root}/env/prod.env"
  cp "${deploy_root}/env/prod.env" "${deploy_root}/env/legacy.env"
  printf 'POSTGRES_PASSWORD=dbpass\n' >> "${deploy_root}/env/legacy.env"
  chmod 600 "${deploy_root}/env/legacy.env"

  cat > "${deploy_root}/env/oci-vault.env" <<'EOF'
OCI_VAULT_ENABLED=true
OCI_VAULT_OCID=ocid1.vault.oc1.ap-mumbai-1.testvault
OCI_REGION=ap-mumbai-1
EOF
  chmod 640 "${deploy_root}/env/oci-vault.env"
  cp "$OCI_MAP" "${deploy_root}/config/oci-secrets.json"

  export MOCK_STATE_DIR="$state_dir"
  export DEPLOY_ROOT="$deploy_root"
  export XDG_RUNTIME_DIR="$runtime_dir"
  export OCI_FETCH_SCRIPT="${bin_dir}/mock-fetch-oci.py"
  export LEGACY_ENV_FILE="${deploy_root}/env/legacy.env"
  export PATH="${bin_dir}:${PATH}"

  local web_img="ghcr.io/test/wikime-web@sha256:1111111111111111111111111111111111111111111111111111111111111111"
  local backend_img="ghcr.io/test/wikime-backend@sha256:2222222222222222222222222222222222222222222222222222222222222222"
  local migrate_img="ghcr.io/test/wikime-db-migrate@sha256:3333333333333333333333333333333333333333333333333333333333333333"
  local ai_img="ghcr.io/test/wikime-ai@sha256:4444444444444444444444444444444444444444444444444444444444444444"

  # Scenario 1: OCI Vault fetch fails -> abort BEFORE pull/rm/stop, no temp files left
  export MOCK_FETCH_MODE="fail"
  local fail_out
  if fail_out="$("$DEPLOY_SCRIPT" "$web_img" "$backend_img" "$migrate_img" "$ai_img" 2>&1)"; then
    fail "Scenario 1: expected deploy.sh to fail when OCI Vault fetch fails"
  fi
  if [[ -f "${state_dir}/podman_calls.log" ]] && grep -qE '^(pull|rm|run)' "${state_dir}/podman_calls.log"; then
    fail "Scenario 1: podman pull/rm/run must NOT execute when OCI Vault fetch fails"
  fi
  if find "$runtime_dir" -mindepth 1 | grep -q .; then
    fail "Scenario 1: temporary runtime files leaked after failure"
  fi
  pass "Scenario 1 (OCI Vault fetch failure aborts in preflight before touching containers)"

  # Scenario 2: OCI Vault fetch succeeds -> scoped env files used, web gets zero secrets, tmpfs cleaned
  rm -f "${state_dir}/podman_calls.log"
  export MOCK_FETCH_MODE="ok"
  local ok_out
  ok_out="$("$DEPLOY_SCRIPT" "$web_img" "$backend_img" "$migrate_img" "$ai_img" 2>&1)"
  if printf '%s' "$ok_out" | grep -qE "super_secret_jwt_value|nvapi_test_secret_123|internal_ai_tok_123|qdrant_key_123"; then
    fail "Scenario 2: secret value leaked into deploy.sh stdout/stderr"
  fi
  if grep -qE "JWT_SECRET|NVIDIA_API_KEY|AI_INTERNAL_TOKEN|QDRANT_API_KEY" "${state_dir}/seen_wikime-web.env"; then
    fail "Scenario 2: wikime-web received secrets"
  fi
  if ! grep -q "JWT_SECRET" "${state_dir}/seen_wikime-backend.env" || ! grep -q "AI_INTERNAL_TOKEN" "${state_dir}/seen_wikime-backend.env"; then
    fail "Scenario 2: wikime-backend did not receive JWT_SECRET or AI_INTERNAL_TOKEN"
  fi
  if grep -qE "NVIDIA_API_KEY|QDRANT_API_KEY" "${state_dir}/seen_wikime-backend.env"; then
    fail "Scenario 2: wikime-backend should not receive NVIDIA_API_KEY or QDRANT_API_KEY"
  fi
  if ! grep -q "NVIDIA_API_KEY" "${state_dir}/seen_wikime-ai.env" || ! grep -q "AI_INTERNAL_TOKEN" "${state_dir}/seen_wikime-ai.env" || ! grep -q "QDRANT_API_KEY" "${state_dir}/seen_wikime-ai.env"; then
    fail "Scenario 2: wikime-ai did not receive expected AI/Qdrant secrets"
  fi
  if grep -q "JWT_SECRET" "${state_dir}/seen_wikime-ai.env"; then
    fail "Scenario 2: wikime-ai received JWT_SECRET"
  fi
  if ! grep -q "NVIDIA_API_KEY" "${state_dir}/seen_wikime-knowledge-worker.env" || ! grep -q "QDRANT_API_KEY" "${state_dir}/seen_wikime-knowledge-worker.env"; then
    fail "Scenario 2: wikime-knowledge-worker did not receive NVIDIA_API_KEY or QDRANT_API_KEY"
  fi
  if grep -qE "AI_INTERNAL_TOKEN|JWT_SECRET" "${state_dir}/seen_wikime-knowledge-worker.env"; then
    fail "Scenario 2: wikime-knowledge-worker should not receive AI_INTERNAL_TOKEN or JWT_SECRET"
  fi
  if grep -qE "NVIDIA_API_KEY|AI_INTERNAL_TOKEN" "${state_dir}/seen_wikime-outbox-worker.env"; then
    fail "Scenario 2: wikime-outbox-worker should not receive AI secrets"
  fi
  if ! grep -q "OWNER_PASSWORD_HASH" "${state_dir}/seen_migrate_seed-owner.env"; then
    fail "Scenario 2: migrate seed-owner did not receive OWNER_PASSWORD_HASH"
  fi
  if ! grep -q "QDRANT_API_KEY" "${state_dir}/seen_migrate_ensure-qdrant.env"; then
    fail "Scenario 2: migrate ensure-qdrant did not receive QDRANT_API_KEY"
  fi
  if ! grep -q -- "-v wikime_uploads_data:/var/lib/wikime/uploads" "${state_dir}/podman_calls.log"; then
    fail "Scenario 2: uploads volume mount missing in podman calls"
  fi
  if ! grep -q "AI_IMAGE=${ai_img}" "${deploy_root}/releases/current.env"; then
    fail "Scenario 2: current.env missing AI_IMAGE"
  fi
  if find "$runtime_dir" -mindepth 1 | grep -q .; then
    fail "Scenario 2: temporary runtime files were not cleaned up after deploy"
  fi
  pass "Scenario 2 (OCI Vault deploy uses scoped tmpfs envs, omits secrets from web, mounts uploads, cleans up on exit)"

  # Scenario 3: A changed DB password is restored if migration fails.
  export MOCK_DB_PASSWORD="new_db_password" MOCK_SECRET_VERSION=2 MOCK_MIGRATE_FAIL=true
  local rotation_out
  if rotation_out="$("$DEPLOY_SCRIPT" "$web_img" "$backend_img" "$migrate_img" "$ai_img" 2>&1)"; then
    fail "Scenario 3: expected migration failure"
  fi
  if [[ "$(grep -c '^ALTER ROLE wikime PASSWORD' "${state_dir}/role_sql.log")" != "2" ]]; then
    fail "Scenario 3: database password was not changed and restored"
  fi
  if ! grep -q "dbpass" "${state_dir}/role_sql.log"; then
    fail "Scenario 3: old database password was not restored"
  fi
  if grep -q "new_db_password" <<< "$rotation_out"; then
    fail "Scenario 3: database password leaked to logs"
  fi
  unset MOCK_DB_PASSWORD MOCK_SECRET_VERSION MOCK_MIGRATE_FAIL
  pass "Scenario 3 (failed migration restores previous database password)"

  # Scenario 4: OCI_VAULT_ENABLED=false preserves prod.env fallback (and 3-arg + AI_IMAGE env compat)
  rm -f "${state_dir}/podman_calls.log" "${state_dir}"/seen_*.env
  sed -i 's/OCI_VAULT_ENABLED=true/OCI_VAULT_ENABLED=false/' "${deploy_root}/env/oci-vault.env"
  AI_IMAGE="$ai_img" "$DEPLOY_SCRIPT" "$web_img" "$backend_img" "$migrate_img" >/dev/null 2>&1
  if ! grep -q "PUBLIC_WEB_URL=https://wikime.dev" "${state_dir}/seen_wikime-backend.env"; then
    fail "Scenario 4: prod.env fallback failed"
  fi
  pass "Scenario 4 (OCI_VAULT_ENABLED=false preserves prod.env rollback behavior)"
}

main "$@"
