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
  info|network_exists|image_prune)
    exit 0
    ;;
  container_exists)
    if [[ "${1:-}" == "wikime-redis" && ! -f "${STATE_DIR}/redis_created" ]]; then
      exit 1
    fi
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
    elif [[ "$*" == *"redis-cli ping"* ]]; then
      printf 'PONG\n'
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
    if [[ "$name" == "wikime-redis" ]]; then
      : > "${STATE_DIR}/redis_created"
    fi
    if [[ -n "$env_file" && -f "$env_file" ]]; then
      label="${name:-oneshot}"
      if [[ -z "$name" ]]; then
        label="migrate_${args[-1]}"
      fi
      cp "$env_file" "${STATE_DIR}/seen_${label}.env"
      if [[ "$name" == "wikime-backend" ]]; then
        pg_url="$(grep -E '^POSTGRES_URL=' "$env_file" | tail -n 1 || true)"
        printf '%s|%s\n' "${args[-1]}" "$pg_url" >> "${STATE_DIR}/backend_runs.log"
      fi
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
if [[ "${MOCK_FAIL_LIVE_PUBLIC:-false}" == "true" && "$url" == https://* ]]; then
  printf '<html>unavailable</html>' > "$out_file"
  printf '503'
elif [[ "${MOCK_FAIL_CANDIDATE_AUTH:-false}" == "true" && "$url" == *":18100/api/v1/auth/login"* ]]; then
  printf '{"detail":"unavailable"}' > "$out_file"
  printf '503'
elif [[ "$url" == *"/api/healthz"* ]]; then
  printf '{"status":"ok"}' > "$out_file"
  printf '200'
elif [[ "$url" == *":18080/readyz"* || "$url" == *":8080/readyz"* ]]; then
  printf '{"status":"ready","service":"wikime-ai","postgres":"ok"}' > "$out_file"
  printf '200'
elif [[ "$url" == *"/readyz"* ]]; then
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
if os.environ.get("MOCK_NEON_CUTOVER") == "true":
    pg_url = (
        "postgresql://wikime:dbpass@wikime-postgres:5432/wikime"
        if old
        else "postgresql://neondb_owner:neonpass@ep-test.neon.tech/wikime?sslmode=require"
    )
else:
    pg_url = os.environ.get("MOCK_POSTGRES_URL", "postgresql://wikime:dbpass@wikime-postgres:5432/wikime")
if "--versions-file" in sys.argv:
    import json
    version_path = Path(sys.argv[sys.argv.index("--versions-file") + 1])
    version_path.write_text(json.dumps({"POSTGRES_PASSWORD": {"secret_name": "alpha-home-01-wikime-postgres-password", "version_number": 1 if old else int(os.environ.get("MOCK_SECRET_VERSION", "1"))}}), encoding="utf-8")
files = {
    "postgres.env": f"POSTGRES_PASSWORD={db_password}\nPOSTGRES_USER=wikime\nPOSTGRES_DB=wikime\n",
    "backend.env": f"DOMAIN=wikime.dev\nWEB_HOST_PORT=13001\nBACKEND_HOST_PORT=18100\nAI_HOST_PORT=18080\nJWT_SECRET=super_secret_jwt_value_0123456789abcdef\nAI_INTERNAL_TOKEN=internal_ai_tok_123\nPOSTGRES_URL={pg_url}\n",
    "worker.env": f"DOMAIN=wikime.dev\nJWT_SECRET=super_secret_jwt_value_0123456789abcdef\nPOSTGRES_URL={pg_url}\n",
    "migrate.env": f"POSTGRES_URL={pg_url}\nQDRANT_URL=http://wikime-qdrant:6333\nQDRANT_API_KEY=qdrant_key_123\nOWNER_EMAIL=owner@wikime.dev\nOWNER_PASSWORD_HASH=$argon2id$v=19$m=65536,t=3,p=4$salt$hash\n",
    "web.env": "DOMAIN=wikime.dev\nWEB_HOST_PORT=13001\nPUBLIC_WEB_URL=https://wikime.dev\n",
    "ai.env": f"DOMAIN=wikime.dev\nAI_HOST_PORT=18080\nQDRANT_URL=http://wikime-qdrant:6333\nNVIDIA_API_KEY=nvapi_test_secret_123\nAI_INTERNAL_TOKEN=internal_ai_tok_123\nQDRANT_API_KEY=qdrant_key_123\nPOSTGRES_URL={pg_url}\n",
    "knowledge_worker.env": f"DOMAIN=wikime.dev\nQDRANT_URL=http://wikime-qdrant:6333\nNVIDIA_API_KEY=nvapi_test_secret_123\nQDRANT_API_KEY=qdrant_key_123\nPOSTGRES_URL={pg_url}\n",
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
AI_ENABLED=true
KNOWLEDGE_RAG_ENABLED=false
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
  if grep -qi "redis" "$OCI_MAP"; then
    fail "Scenario 2: oci-secrets.json must contain zero Redis secrets"
  fi
  rm -f "${state_dir}/podman_calls.log" "${state_dir}/redis_created"
  export MOCK_FETCH_MODE="ok"
  local ok_out
  ok_out="$("$DEPLOY_SCRIPT" "$web_img" "$backend_img" "$migrate_img" "$ai_img" 2>&1)"
  if printf '%s' "$ok_out" | grep -qE "super_secret_jwt_value|nvapi_test_secret_123|internal_ai_tok_123|qdrant_key_123"; then
    fail "Scenario 2: secret value leaked into deploy.sh stdout/stderr"
  fi
  if ! grep -q -- "run -d --name wikime-redis " "${state_dir}/podman_calls.log" \
    || ! grep -q -- "redis:7.4-alpine" "${state_dir}/podman_calls.log" \
    || ! grep -q -- "--maxmemory 128mb --maxmemory-policy allkeys-lru" "${state_dir}/podman_calls.log"; then
    fail "Scenario 2: wikime-redis container startup missing expected disposable cache flags"
  fi
  if ! grep -q -- "exec wikime-redis redis-cli ping" "${state_dir}/podman_calls.log" \
    || ! printf '%s' "$ok_out" | grep -q "Redis container 'wikime-redis' is healthy."; then
    fail "Scenario 2: wikime-redis health check did not run or pass"
  fi
  if ! grep -q "^REDIS_URL=redis://wikime-redis:6379/0$" "${state_dir}/seen_wikime-backend.env"; then
    fail "Scenario 2: wikime-backend did not receive injected REDIS_URL"
  fi
  if ! grep -q "^REDIS_ENABLED=true$" "${state_dir}/seen_wikime-backend.env"; then
    fail "Scenario 2: wikime-backend did not receive injected REDIS_ENABLED"
  fi
  if ! grep -q "^REDIS_URL=redis://wikime-redis:6379/0$" "${state_dir}/seen_wikime-outbox-worker.env" \
    || ! grep -q "^REDIS_ENABLED=true$" "${state_dir}/seen_wikime-outbox-worker.env"; then
    fail "Scenario 2: wikime-outbox-worker did not receive reconciled REDIS_URL/REDIS_ENABLED"
  fi
  if ! grep -q "^REDIS_URL=redis://wikime-redis:6379/0$" "${state_dir}/seen_wikime-knowledge-worker.env" \
    || ! grep -q "^REDIS_ENABLED=true$" "${state_dir}/seen_wikime-knowledge-worker.env"; then
    fail "Scenario 2: wikime-knowledge-worker did not receive reconciled REDIS_URL/REDIS_ENABLED"
  fi
  if ! grep -q "^KNOWLEDGE_WORKER_ENABLED=true$" "${deploy_root}/releases/current.env"; then
    fail "Scenario 2: current.env did not record KNOWLEDGE_WORKER_ENABLED=true"
  fi
  if grep -qE "JWT_SECRET|NVIDIA_API_KEY|AI_INTERNAL_TOKEN|QDRANT_API_KEY|REDIS_URL" "${state_dir}/seen_wikime-web.env"; then
    fail "Scenario 2: wikime-web received unexpected secrets or REDIS_URL"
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
  if ! grep -q "^REDIS_URL=redis://wikime-redis:6379/0$" "${state_dir}/seen_wikime-backend.env"; then
    fail "Scenario 4: REDIS_URL was not injected in prod.env fallback mode"
  fi
  if ! grep -q "^REDIS_URL=redis://wikime-redis:6379/0$" "${state_dir}/seen_wikime-outbox-worker.env"; then
    fail "Scenario 4: REDIS_URL was not injected into wikime-outbox-worker in prod.env fallback mode"
  fi
  if ! grep -q "^REDIS_URL=redis://wikime-redis:6379/0$" "${state_dir}/seen_wikime-knowledge-worker.env"; then
    fail "Scenario 4: REDIS_URL was not injected into wikime-knowledge-worker in prod.env fallback mode"
  fi
  if grep -q "^REDIS_URL=" "${deploy_root}/env/prod.env"; then
    fail "Scenario 4: REDIS_URL mutated persistent prod.env on disk"
  fi
  if find "$runtime_dir" -mindepth 1 | grep -q .; then
    fail "Scenario 4: temporary runtime files leaked after prod.env fallback deploy"
  fi
  pass "Scenario 4 (OCI_VAULT_ENABLED=false preserves prod.env rollback behavior)"

  # Re-enable OCI Vault and configure POSTGRES_PROVIDER=neon for Scenarios 5-9
  sed -i 's/OCI_VAULT_ENABLED=false/OCI_VAULT_ENABLED=true/' "${deploy_root}/env/oci-vault.env"
  printf 'POSTGRES_PROVIDER=neon\n' >> "${deploy_root}/env/prod.env"

  # Scenario 5: Invalid POSTGRES_PROVIDER fails fast before touching containers or images
  rm -f "${state_dir}/podman_calls.log"
  if POSTGRES_PROVIDER="invalid" "$DEPLOY_SCRIPT" "$web_img" "$backend_img" "$migrate_img" "$ai_img" >/dev/null 2>&1; then
    fail "Scenario 5: expected deploy.sh to fail for invalid POSTGRES_PROVIDER"
  fi
  if grep -qE '^(pull|rm|run|exec|container exists wikime-postgres)' "${state_dir}/podman_calls.log"; then
    fail "Scenario 5: podman pull/rm/run/exec/postgres must NOT execute for invalid POSTGRES_PROVIDER"
  fi
  pass "Scenario 5 (invalid POSTGRES_PROVIDER fails fast before touching containers)"

  # Scenario 6: Successful POSTGRES_PROVIDER=neon deploy
  rm -f "${state_dir}/podman_calls.log" "${state_dir}/role_sql.log" "${state_dir}"/seen_*.env
  export MOCK_POSTGRES_URL="postgresql://neondb_owner:neonpass@ep-test.neon.tech/wikime?sslmode=require"
  export MOCK_DB_PASSWORD="neon_ignored_password" MOCK_SECRET_VERSION=3
  local neon_ok_out
  neon_ok_out="$("$DEPLOY_SCRIPT" "$web_img" "$backend_img" "$migrate_img" "$ai_img" 2>&1)"
  if grep -q "container exists wikime-postgres" "${state_dir}/podman_calls.log"; then
    fail "Scenario 6: wikime-postgres existence check must NOT run under POSTGRES_PROVIDER=neon"
  fi
  if grep -q " psql " "${state_dir}/podman_calls.log" || [[ -f "${state_dir}/role_sql.log" ]]; then
    fail "Scenario 6: psql role password rotation must NOT run under POSTGRES_PROVIDER=neon"
  fi
  if ! printf '%s' "$neon_ok_out" | grep -q "Skipping local PostgreSQL container wait (POSTGRES_PROVIDER=neon)"; then
    fail "Scenario 6: expected skip log for local PostgreSQL container wait"
  fi
  if ! grep -q "ep-test.neon.tech" "${state_dir}/seen_migrate_migrate.env"; then
    fail "Scenario 6: migrate did not receive Neon POSTGRES_URL"
  fi
  if ! grep -q "OWNER_PASSWORD_HASH" "${state_dir}/seen_migrate_seed-owner.env"; then
    fail "Scenario 6: seed-owner did not receive OWNER_PASSWORD_HASH"
  fi
  if ! grep -q "QDRANT_API_KEY" "${state_dir}/seen_migrate_ensure-qdrant.env"; then
    fail "Scenario 6: ensure-qdrant did not receive QDRANT_API_KEY"
  fi
  if ! grep -q "ep-test.neon.tech" "${state_dir}/seen_wikime-ai.env" || ! grep -q "ep-test.neon.tech" "${state_dir}/seen_wikime-knowledge-worker.env"; then
    fail "Scenario 6: AI or knowledge worker did not receive Neon POSTGRES_URL"
  fi
  if grep -qE "JWT_SECRET|POSTGRES_URL|OWNER_PASSWORD_HASH|NVIDIA_API_KEY|AI_INTERNAL_TOKEN|QDRANT_API_KEY" "${state_dir}/seen_wikime-web.env"; then
    fail "Scenario 6: wikime-web received unexpected secrets"
  fi
  if ! grep -q "^POSTGRES_PROVIDER=neon$" "${deploy_root}/releases/current.env"; then
    fail "Scenario 6: current.env did not record POSTGRES_PROVIDER=neon"
  fi
  if ! grep -q "^AI_IMAGE=${ai_img}$" "${deploy_root}/releases/current.env"; then
    fail "Scenario 6: current.env did not record AI_IMAGE"
  fi
  if ! grep -q "^POSTGRES_PROVIDER=neon$" "${deploy_root}/releases/previous.env"; then
    fail "Scenario 6: previous.env did not record POSTGRES_PROVIDER=neon"
  fi
  if find "$runtime_dir" -mindepth 1 | grep -q .; then
    fail "Scenario 6: temporary runtime files leaked after neon deploy"
  fi
  unset MOCK_DB_PASSWORD MOCK_SECRET_VERSION
  pass "Scenario 6 (POSTGRES_PROVIDER=neon deploy skips local postgres, runs migrate/seed/qdrant/live checks, records neon)"

  # Scenario 7: Migration failure under POSTGRES_PROVIDER=neon aborts cleanly without touching local Postgres
  rm -f "${state_dir}/podman_calls.log" "${state_dir}/role_sql.log" "${state_dir}"/seen_*.env
  export MOCK_MIGRATE_FAIL=true
  if "$DEPLOY_SCRIPT" "$web_img" "$backend_img" "$migrate_img" "$ai_img" >/dev/null 2>&1; then
    fail "Scenario 7: expected migration failure under neon"
  fi
  unset MOCK_MIGRATE_FAIL
  if grep -q "container exists wikime-postgres" "${state_dir}/podman_calls.log"; then
    fail "Scenario 7: wikime-postgres was touched under neon migration failure"
  fi
  if grep -q " psql " "${state_dir}/podman_calls.log" || [[ -f "${state_dir}/role_sql.log" ]]; then
    fail "Scenario 7: psql was called under neon migration failure"
  fi
  if grep -qE "wikime-backend-cand|wikime-ai-cand" "${state_dir}/podman_calls.log"; then
    fail "Scenario 7: candidate containers should not start after migration failure"
  fi
  if find "$runtime_dir" -mindepth 1 | grep -q .; then
    fail "Scenario 7: temporary runtime files leaked after neon migration failure"
  fi
  pass "Scenario 7 (migration failure under neon aborts cleanly without touching local postgres)"

  # Scenario 8: Candidate health failure under POSTGRES_PROVIDER=neon cleans up candidates and aborts cleanly
  rm -f "${state_dir}/podman_calls.log" "${state_dir}/role_sql.log" "${state_dir}"/seen_*.env
  export MOCK_FAIL_CANDIDATE_AUTH=true
  if "$DEPLOY_SCRIPT" "$web_img" "$backend_img" "$migrate_img" "$ai_img" >/dev/null 2>&1; then
    fail "Scenario 8: expected candidate health failure under neon"
  fi
  unset MOCK_FAIL_CANDIDATE_AUTH
  if [[ "$(grep -c 'rm -f wikime-backend-cand wikime-web-cand wikime-ai-cand' "${state_dir}/podman_calls.log")" -lt 2 ]]; then
    fail "Scenario 8: candidate containers were not cleaned up on health failure"
  fi
  if grep -q "container exists wikime-postgres" "${state_dir}/podman_calls.log" || grep -q " psql " "${state_dir}/podman_calls.log"; then
    fail "Scenario 8: local postgres was touched under neon candidate health failure"
  fi
  if grep -q -- "--name wikime-backend " "${state_dir}/podman_calls.log"; then
    fail "Scenario 8: active containers should not be replaced on candidate health failure"
  fi
  if find "$runtime_dir" -mindepth 1 | grep -q .; then
    fail "Scenario 8: temporary runtime files leaked after candidate health failure"
  fi
  pass "Scenario 8 (candidate health failure under neon cleans up candidates and aborts cleanly)"

  # Scenario 9: Live activation failure under neon after rollback armed keeps neon env files across local->neon boundary
  rm -f "${state_dir}/podman_calls.log" "${state_dir}/role_sql.log" "${state_dir}/backend_runs.log" "${state_dir}"/seen_*.env
  local prev_web_img="ghcr.io/test/wikime-web@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  local prev_backend_img="ghcr.io/test/wikime-backend@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
  local prev_migrate_img="ghcr.io/test/wikime-db-migrate@sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
  local prev_ai_img="ghcr.io/test/wikime-ai@sha256:dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd"
  cat > "${deploy_root}/releases/current.env" <<EOF
WEB_IMAGE=${prev_web_img}
BACKEND_IMAGE=${prev_backend_img}
MIGRATE_IMAGE=${prev_migrate_img}
AI_IMAGE=${prev_ai_img}
POSTGRES_PROVIDER=local
OCI_VAULT_ENABLED=true
DEPLOYED_AT=2026-12-01T00:00:00Z
EOF
  chmod 600 "${deploy_root}/releases/current.env"
  printf '{"POSTGRES_PASSWORD": {"secret_name": "alpha-home-01-wikime-postgres-password", "version_number": 1}}\n' > "${deploy_root}/releases/current-secrets.json"
  chmod 600 "${deploy_root}/releases/current-secrets.json"

  export MOCK_NEON_CUTOVER=true MOCK_SECRET_VERSION=2 MOCK_FAIL_LIVE_PUBLIC=true
  local neon_rb_out
  if neon_rb_out="$("$DEPLOY_SCRIPT" "$web_img" "$backend_img" "$migrate_img" "$ai_img" 2>&1)"; then
    fail "Scenario 9: expected live activation failure under neon"
  fi
  unset MOCK_NEON_CUTOVER MOCK_SECRET_VERSION MOCK_FAIL_LIVE_PUBLIC MOCK_POSTGRES_URL

  if ! printf '%s' "$neon_rb_out" | grep -q "Refusing to restore local-provider env files"; then
    fail "Scenario 9: expected rollback safety guard warning across local->neon boundary"
  fi
  if ! printf '%s' "$neon_rb_out" | grep -q "Automatic rollback succeeded and previous services are healthy"; then
    fail "Scenario 9: expected automatic rollback to succeed with neon env files"
  fi
  if [[ "$(wc -l < "${state_dir}/backend_runs.log" | tr -d '[:space:]')" != "2" ]]; then
    fail "Scenario 9: expected 2 wikime-backend runs (activation + rollback)"
  fi
  if grep -q "wikime-postgres" "${state_dir}/backend_runs.log"; then
    fail "Scenario 9: rollback switched back to local wikime-postgres env file!"
  fi
  if ! grep -q "^${prev_backend_img}|POSTGRES_URL=postgresql://neondb_owner:neonpass@ep-test.neon.tech/wikime?sslmode=require$" "${state_dir}/backend_runs.log"; then
    fail "Scenario 9: rollback did not restore previous backend image with neon POSTGRES_URL"
  fi
  if grep -q "wikime-postgres" "${state_dir}/seen_wikime-ai.env" || ! grep -q "ep-test.neon.tech" "${state_dir}/seen_wikime-ai.env"; then
    fail "Scenario 9: rollback switched wikime-ai back to local wikime-postgres env file!"
  fi
  if grep -q "wikime-postgres" "${state_dir}/seen_wikime-knowledge-worker.env" || ! grep -q "ep-test.neon.tech" "${state_dir}/seen_wikime-knowledge-worker.env"; then
    fail "Scenario 9: rollback switched wikime-knowledge-worker back to local wikime-postgres env file!"
  fi
  if grep -q "container exists wikime-postgres" "${state_dir}/podman_calls.log" || grep -q " psql " "${state_dir}/podman_calls.log" || [[ -f "${state_dir}/role_sql.log" ]]; then
    fail "Scenario 9: local postgres was touched during neon rollback"
  fi
  if ! grep -q "^POSTGRES_PROVIDER=local$" "${deploy_root}/releases/current.env"; then
    fail "Scenario 9: failed deploy unexpectedly overwrote current.env"
  fi
  if find "$runtime_dir" -mindepth 1 | grep -q .; then
    fail "Scenario 9: temporary runtime files leaked after neon rollback"
  fi
  pass "Scenario 9 (live activation failure under neon rolls back images using neon env without reverting to local)"

  # Scenario 10: REDIS_ENABLED=false skips wikime-redis startup/healthcheck and omits REDIS_URL
  rm -f "${state_dir}/podman_calls.log" "${state_dir}/redis_created" "${state_dir}"/seen_*.env
  export MOCK_POSTGRES_URL="postgresql://neondb_owner:neonpass@ep-test.neon.tech/wikime?sslmode=require"
  local redis_off_out
  redis_off_out="$(REDIS_ENABLED=false "$DEPLOY_SCRIPT" "$web_img" "$backend_img" "$migrate_img" "$ai_img" 2>&1)"
  unset MOCK_POSTGRES_URL
  if ! printf '%s' "$redis_off_out" | grep -q "Skipping Redis container startup (REDIS_ENABLED=false)."; then
    fail "Scenario 10: expected skip log when REDIS_ENABLED=false"
  fi
  if grep -q "wikime-redis" "${state_dir}/podman_calls.log"; then
    fail "Scenario 10: wikime-redis should not be touched when REDIS_ENABLED=false"
  fi
  if grep -q "^REDIS_URL=" "${state_dir}/seen_wikime-backend.env"; then
    fail "Scenario 10: REDIS_URL should not be injected when REDIS_ENABLED=false"
  fi
  if find "$runtime_dir" -mindepth 1 | grep -q .; then
    fail "Scenario 10: temporary runtime files leaked when REDIS_ENABLED=false"
  fi
  pass "Scenario 10 (REDIS_ENABLED=false skips wikime-redis startup/healthcheck and omits REDIS_URL)"

  # Scenario 11: QDRANT_PROVIDER=cloud skips wikime-qdrant wait while still running ensure-qdrant
  rm -f "${state_dir}/podman_calls.log" "${state_dir}"/seen_*.env
  if QDRANT_PROVIDER="invalid" "$DEPLOY_SCRIPT" "$web_img" "$backend_img" "$migrate_img" "$ai_img" >/dev/null 2>&1; then
    fail "Scenario 11: expected deploy.sh to fail for invalid QDRANT_PROVIDER"
  fi
  if grep -qE '^(pull|rm|run|exec|container exists)' "${state_dir}/podman_calls.log"; then
    fail "Scenario 11: podman must NOT execute for invalid QDRANT_PROVIDER"
  fi

  rm -f "${state_dir}/podman_calls.log" "${state_dir}"/seen_*.env
  printf 'QDRANT_ENABLED=true\nQDRANT_PROVIDER=cloud\nQDRANT_URL=https://80f72bc9-d7d3-4801-a148-8d0f9b1136fa.ap-northeast-2-0.aws.cloud.qdrant.io\n' >> "${deploy_root}/env/prod.env"
  export MOCK_POSTGRES_URL="postgresql://neondb_owner:neonpass@ep-test.neon.tech/wikime?sslmode=require"
  local qdrant_cloud_out
  qdrant_cloud_out="$("$DEPLOY_SCRIPT" "$web_img" "$backend_img" "$migrate_img" "$ai_img" 2>&1)"
  unset MOCK_POSTGRES_URL
  if ! printf '%s' "$qdrant_cloud_out" | grep -q "skipping local Qdrant container wait (QDRANT_PROVIDER=cloud)"; then
    fail "Scenario 11: expected skip log for local Qdrant container wait under QDRANT_PROVIDER=cloud"
  fi
  if grep -q "wikime-qdrant" "${state_dir}/podman_calls.log"; then
    fail "Scenario 11: local wikime-qdrant container should not be inspected or started when QDRANT_PROVIDER=cloud"
  fi
  if ! grep -q "QDRANT_API_KEY" "${state_dir}/seen_migrate_ensure-qdrant.env"; then
    fail "Scenario 11: ensure-qdrant did not receive QDRANT_API_KEY under QDRANT_PROVIDER=cloud"
  fi
  if ! grep -q "^QDRANT_PROVIDER=cloud$" "${deploy_root}/releases/current.env"; then
    fail "Scenario 11: current.env did not record QDRANT_PROVIDER=cloud"
  fi
  pass "Scenario 11 (QDRANT_PROVIDER=cloud skips local wikime-qdrant wait while running ensure-qdrant)"

  # Scenario 12: AI_ENABLED=false & KNOWLEDGE_RAG_ENABLED=false skips wikime-knowledge-worker while reconciling Redis for outbox worker
  rm -f "${state_dir}/podman_calls.log" "${state_dir}"/seen_*.env
  sed -i 's/^AI_ENABLED=true$/AI_ENABLED=false/' "${deploy_root}/env/prod.env"
  export MOCK_POSTGRES_URL="postgresql://neondb_owner:neonpass@ep-test.neon.tech/wikime?sslmode=require"
  local ai_off_out
  ai_off_out="$("$DEPLOY_SCRIPT" "$web_img" "$backend_img" "$migrate_img" "$ai_img" 2>&1)"
  unset MOCK_POSTGRES_URL
  if ! printf '%s' "$ai_off_out" | grep -q "Skipping knowledge worker container 'wikime-knowledge-worker'"; then
    fail "Scenario 12: expected skip log for wikime-knowledge-worker when AI/RAG disabled"
  fi
  if grep -q -- "--name wikime-knowledge-worker" "${state_dir}/podman_calls.log"; then
    fail "Scenario 12: wikime-knowledge-worker must NOT be started when AI_ENABLED=false and KNOWLEDGE_RAG_ENABLED=false"
  fi
  if [[ -f "${state_dir}/seen_wikime-knowledge-worker.env" ]]; then
    fail "Scenario 12: wikime-knowledge-worker should not have been run"
  fi
  if ! grep -q "^REDIS_URL=redis://wikime-redis:6379/0$" "${state_dir}/seen_wikime-outbox-worker.env"; then
    fail "Scenario 12: wikime-outbox-worker did not receive REDIS_URL when AI/RAG disabled"
  fi
  if ! grep -q "^KNOWLEDGE_WORKER_ENABLED=false$" "${deploy_root}/releases/current.env"; then
    fail "Scenario 12: current.env did not record KNOWLEDGE_WORKER_ENABLED=false"
  fi

  # Scenario 12b: KNOWLEDGE_RAG_ENABLED=true with AI_ENABLED=false DOES start & probe wikime-knowledge-worker
  rm -f "${state_dir}/podman_calls.log" "${state_dir}"/seen_*.env
  export MOCK_POSTGRES_URL="postgresql://neondb_owner:neonpass@ep-test.neon.tech/wikime?sslmode=require"
  KNOWLEDGE_RAG_ENABLED=true "$DEPLOY_SCRIPT" "$web_img" "$backend_img" "$migrate_img" "$ai_img" >/dev/null 2>&1
  unset MOCK_POSTGRES_URL
  if ! grep -q -- "--name wikime-knowledge-worker" "${state_dir}/podman_calls.log"; then
    fail "Scenario 12b: wikime-knowledge-worker should start when KNOWLEDGE_RAG_ENABLED=true"
  fi
  if ! grep -q "^REDIS_URL=redis://wikime-redis:6379/0$" "${state_dir}/seen_wikime-knowledge-worker.env"; then
    fail "Scenario 12b: wikime-knowledge-worker did not receive REDIS_URL when KNOWLEDGE_RAG_ENABLED=true"
  fi
  if ! grep -q "^KNOWLEDGE_WORKER_ENABLED=true$" "${deploy_root}/releases/current.env"; then
    fail "Scenario 12b: current.env did not record KNOWLEDGE_WORKER_ENABLED=true"
  fi

  # Scenario 12c: Live rollback with AI_ENABLED=false skips wikime-knowledge-worker on rollback
  rm -f "${state_dir}/podman_calls.log" "${state_dir}"/seen_*.env
  export MOCK_POSTGRES_URL="postgresql://neondb_owner:neonpass@ep-test.neon.tech/wikime?sslmode=require"
  export MOCK_FAIL_LIVE_PUBLIC=true
  if "$DEPLOY_SCRIPT" "$web_img" "$backend_img" "$migrate_img" "$ai_img" >/dev/null 2>&1; then
    fail "Scenario 12c: expected live failure to trigger rollback"
  fi
  unset MOCK_POSTGRES_URL MOCK_FAIL_LIVE_PUBLIC
  if grep -q -- "--name wikime-knowledge-worker" "${state_dir}/podman_calls.log"; then
    fail "Scenario 12c: rollback must NOT start wikime-knowledge-worker when AI/RAG disabled"
  fi
  pass "Scenario 12 (AI_ENABLED=false/KNOWLEDGE_RAG_ENABLED=false skips wikime-knowledge-worker on deploy and rollback while reconciling Redis)"
}

main "$@"
