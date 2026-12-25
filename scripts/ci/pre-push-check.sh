#!/usr/bin/env bash
set -euo pipefail

# Path-scoped pre-push CI parity gate mirroring .github/workflows/ci-deploy.yml.
# Usage:
#   bash scripts/ci/pre-push-check.sh [--all] [--with-e2e] [--skip-python] [--skip-integration] [--python-bin <path>] [--install-hook]

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "${REPO_ROOT}"

RUN_ALL=0
WITH_E2E=0
SKIP_PYTHON=0
SKIP_INTEGRATION=0
INSTALL_HOOK=0
PYTHON_BIN="${PYTHON_BIN:-python3}"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --all) RUN_ALL=1 ;;
    --with-e2e) WITH_E2E=1 ;;
    --skip-python) SKIP_PYTHON=1 ;;
    --skip-integration) SKIP_INTEGRATION=1 ;;
    --install-hook) INSTALL_HOOK=1 ;;
    --python-bin)
      shift
      if [ "$#" -eq 0 ]; then
        echo "ERROR: --python-bin requires a path argument." >&2
        exit 2
      fi
      PYTHON_BIN="$1"
      ;;
    -h|--help)
      sed -n '3,7p' "$0"
      exit 0
      ;;
    *)
      echo "ERROR: Unknown option: $1" >&2
      exit 2
      ;;
  esac
  shift
done

if [ "${INSTALL_HOOK}" -eq 1 ]; then
  HOOK_PATH="${REPO_ROOT}/.git/hooks/pre-push"
  cat > "${HOOK_PATH}" <<'HOOK'
#!/usr/bin/env bash
set -euo pipefail
exec bash "$(git rev-parse --show-toplevel)/scripts/ci/pre-push-check.sh"
HOOK
  chmod +x "${HOOK_PATH}"
  echo "Installed opt-in pre-push hook at ${HOOK_PATH}"
  exit 0
fi

collect_changed_files() {
  local upstream_files=""
  local staged_files=""
  local unstaged_files=""
  if git rev-parse --abbrev-ref --symbolic-full-name '@{upstream}' >/dev/null 2>&1; then
    upstream_files="$(git diff --name-only '@{upstream}...HEAD' || true)"
  elif git rev-parse --verify HEAD~1 >/dev/null 2>&1; then
    upstream_files="$(git diff --name-only HEAD~1...HEAD || true)"
  fi
  staged_files="$(git diff --cached --name-only || true)"
  unstaged_files="$(git diff --name-only || true)"
  printf '%s\n%s\n%s\n' "${upstream_files}" "${staged_files}" "${unstaged_files}" | sed '/^$/d' | sort -u
}

has_prefix() {
  local prefix="$1"
  if [ "${RUN_ALL}" -eq 1 ]; then
    return 0
  fi
  printf '%s\n' "${CHANGED_FILES}" | grep -q "^${prefix}"
}

CHANGED_FILES="$(collect_changed_files)"
WARNINGS=()

echo "=== [1] Governance parity check ==="
diff -u AGENTS.md GEMINI.md
echo "PASS: AGENTS.md and GEMINI.md match byte-for-byte."

if has_prefix "infra/" || has_prefix "scripts/authentication/"; then
  echo "=== [2] Infra & OCI secret naming validation ==="
  "${PYTHON_BIN}" scripts/authentication/validate-oci-secrets-map.py
  "${PYTHON_BIN}" -m unittest scripts/authentication/test_oci_naming.py
fi

if has_prefix ".github/workflows/" || has_prefix "infra/scripts/" || has_prefix "scripts/ci/"; then
  echo "=== [3] Shell & workflow checks ==="
  if command -v shellcheck >/dev/null 2>&1; then
    shellcheck scripts/ci/pre-push-check.sh infra/scripts/deploy.sh infra/scripts/pull-deploy.sh infra/scripts/healthcheck.sh scripts/authentication/check-host-secrets.sh
  else
    WARNINGS+=("shellcheck not installed; skipped shell lint")
  fi
  if [ -f .github/workflows/ci-deploy.yml ] && "${PYTHON_BIN}" -c "import yaml" >/dev/null 2>&1; then
    "${PYTHON_BIN}" -c "import yaml; yaml.safe_load(open('.github/workflows/ci-deploy.yml', encoding='utf-8'))"
  else
    WARNINGS+=("PyYAML not installed; skipped ci-deploy.yml syntax check")
  fi
fi

if has_prefix "services/wikime-web/"; then
  echo "=== [4] Web CI parity checks ==="
  if git grep -n "next/font/google" -- services/wikime-web/ ':!services/wikime-web/vitest.setup.ts'; then
    echo "ERROR: Forbidden runtime next/font/google import found. Self-host .woff2 fonts under services/wikime-web/app/fonts/." >&2
    exit 1
  fi
  pnpm --dir services/wikime-web format:check
  pnpm --dir services/wikime-web lint
  pnpm --dir services/wikime-web typecheck
  pnpm --dir services/wikime-web test
  pnpm --dir services/wikime-web build

  if [ "${WITH_E2E}" -eq 1 ]; then
    echo "=== [4b] Web Playwright E2E (isolated fresh server) ==="
    E2E_PORT="${PLAYWRIGHT_PORT:-3099}"
    PLAYWRIGHT_PORT="${E2E_PORT}" PLAYWRIGHT_REUSE_SERVER=0 pnpm --dir services/wikime-web test:e2e
  else
    WARNINGS+=("Playwright E2E skipped (pass --with-e2e for chat/routing/upload/E2E changes)")
  fi
fi

run_python_service() {
  local svc_dir="$1"
  local label="$2"
  local needs_pg="$3"
  local needs_qdrant="$4"

  echo "=== [${label}] Python syntax & tests ==="
  local py_files
  py_files="$(printf '%s\n' "${CHANGED_FILES}" | grep "^${svc_dir}/.*\.py$" || true)"
  if [ -n "${py_files}" ]; then
    while IFS= read -r f; do
      [ -f "${f}" ] && "${PYTHON_BIN}" -m py_compile "${f}"
    done <<< "${py_files}"
  fi

  if [ "${SKIP_PYTHON}" -eq 1 ]; then
    WARNINGS+=("${label} pytest skipped (--skip-python)")
    return 0
  fi

  if ! "${PYTHON_BIN}" -m pytest --version >/dev/null 2>&1; then
    WARNINGS+=("${label} pytest not installed for ${PYTHON_BIN}")
    return 0
  fi

  if [ "${needs_pg}" -eq 1 ] && [ -z "${POSTGRES_URL:-}${TEST_POSTGRES_URL:-}" ]; then
    if [ "${SKIP_INTEGRATION}" -eq 1 ]; then
      WARNINGS+=("${label} pytest skipped (POSTGRES_URL unset and --skip-integration passed)")
      return 0
    fi
    echo "ERROR: ${label} tests require POSTGRES_URL (or pass --skip-integration explicitly)." >&2
    exit 1
  fi

  if [ "${needs_qdrant}" -eq 1 ] && [ -z "${QDRANT_URL:-}${TEST_QDRANT_URL:-}" ]; then
    if [ "${SKIP_INTEGRATION}" -eq 1 ]; then
      WARNINGS+=("${label} pytest skipped (QDRANT_URL unset and --skip-integration passed)")
      return 0
    fi
    echo "ERROR: ${label} tests require QDRANT_URL (or pass --skip-integration explicitly)." >&2
    exit 1
  fi

  # Match CI's clean environment: never leak WIKIME_ALLOW_FAKE_EMBEDDER from caller shell.
  env -u WIKIME_ALLOW_FAKE_EMBEDDER "${PYTHON_BIN}" -m pytest "${svc_dir}/tests"
}

if has_prefix "services/wikime-db/"; then
  run_python_service "services/wikime-db" "wikime-db" 1 0
fi

if has_prefix "services/wikime-backend/"; then
  run_python_service "services/wikime-backend" "wikime-backend" 1 0
fi

if has_prefix "services/wikime-ai/"; then
  run_python_service "services/wikime-ai" "wikime-ai" 1 1
fi

echo "=== Summary ==="
if [ "${#WARNINGS[@]}" -gt 0 ]; then
  for w in "${WARNINGS[@]}"; do
    echo "WARN (unrun/skipped): ${w}"
  done
fi
echo "PASS: pre-push CI parity checks completed."
