#!/usr/bin/env bash
# Offline verification tests for infra/scripts/cutover-local-pg18.sh.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_SCRIPT="${SCRIPT_DIR}/cutover-local-pg18.sh"

PASS_COUNT=0
FAIL_COUNT=0

pass() {
  PASS_COUNT=$((PASS_COUNT + 1))
  printf 'PASS: %s\n' "$1"
}

fail() {
  FAIL_COUNT=$((FAIL_COUNT + 1))
  printf 'FAIL: %s\n' "$1" >&2
}

# 1. Syntax check
if bash -n "$TARGET_SCRIPT"; then
  pass "bash -n syntax check"
else
  fail "bash -n syntax check"
fi

# 2. --help exits 0 and documents key flags
if help_out="$("$TARGET_SCRIPT" --help 2>&1)" && [[ "$help_out" == *"--mode dry-run|rehearse|cutover"* ]] && [[ "$help_out" == *"--confirm"* ]] && [[ "$help_out" == *"SOURCE_PG_PASSWORD"* ]]; then
  pass "--help outputs usage with expected flags"
else
  fail "--help did not return expected usage output"
fi

# 3. Invalid --mode is rejected non-zero
if "$TARGET_SCRIPT" --mode invalid-mode >/dev/null 2>&1; then
  fail "invalid --mode was unexpectedly accepted"
else
  pass "invalid --mode rejected non-zero"
fi

# 4. --mode cutover without --confirm is refused non-zero
if out="$(SOURCE_PG_PASSWORD="dummy-secret-value-123" TARGET_PG_PASSWORD="dummy-target-value-456" "$TARGET_SCRIPT" --mode cutover --source-host "example.neon.tech" 2>&1)"; then
  fail "--mode cutover without --confirm unexpectedly succeeded"
elif [[ "$out" == *"Refusing --mode cutover without explicit --confirm"* && "$out" != *"dummy-secret-value-123"* && "$out" != *"dummy-target-value-456"* ]]; then
  pass "--mode cutover refused without --confirm and leaked zero secrets"
else
  fail "--mode cutover refusal message unexpected or leaked secrets"
fi

# 5. --mode rehearse without --confirm (and without --skip-restore) is refused non-zero
if out="$(SOURCE_PG_PASSWORD="dummy-secret-value-789" "$TARGET_SCRIPT" --mode rehearse --source-host "example.neon.tech" 2>&1)"; then
  fail "--mode rehearse restore without --confirm unexpectedly succeeded"
elif [[ "$out" == *"Refusing --mode rehearse restore without explicit --confirm"* && "$out" != *"dummy-secret-value-789"* ]]; then
  pass "--mode rehearse restore refused without --confirm and leaked zero secrets"
else
  fail "--mode rehearse refusal message unexpected or leaked secrets"
fi

# 6. Default dry-run leaks zero secrets even when SOURCE_PG_PASSWORD / TARGET_PG_PASSWORD are set
secret_sentinel="ULTRA_SECRET_CANARY_9f8e7d6c5b4a"
target_sentinel="TARGET_SECRET_CANARY_1a2b3c4d5e6f"
if out="$(SOURCE_PG_PASSWORD="$secret_sentinel" TARGET_PG_PASSWORD="$target_sentinel" "$TARGET_SCRIPT" --source-host "example.neon.tech" 2>&1)"; then
  if [[ "$out" == *"MODE=dry-run"* && "$out" != *"$secret_sentinel"* && "$out" != *"$target_sentinel"* ]]; then
    pass "default dry-run succeeds and leaks zero secret values"
  else
    fail "default dry-run output unexpected or leaked secrets"
  fi
else
  fail "default dry-run exited non-zero"
fi

# 7. --source-sslmode disable is rejected
if "$TARGET_SCRIPT" --mode dry-run --source-sslmode disable >/dev/null 2>&1; then
  fail "insecure --source-sslmode disable was unexpectedly accepted"
else
  pass "insecure --source-sslmode disable rejected non-zero"
fi

# 8. Unknown option rejected
if "$TARGET_SCRIPT" --bogus-flag >/dev/null 2>&1; then
  fail "unknown option was unexpectedly accepted"
else
  pass "unknown option rejected non-zero"
fi

printf 'Summary: %d passed, %d failed\n' "$PASS_COUNT" "$FAIL_COUNT"
(( FAIL_COUNT == 0 ))
