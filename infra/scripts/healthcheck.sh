#!/usr/bin/env bash
# Reusable HTTP and JSON health probe helpers for WikiMe deployments.
# Can be sourced by deploy.sh or executed directly for ad-hoc checks.

set -euo pipefail

hc_timestamp() {
  date -u +"%Y-%m-%dT%H:%M:%SZ"
}

hc_log() {
  printf '[%s] [healthcheck] %s\n' "$(hc_timestamp)" "$*"
}

hc_err() {
  printf '[%s] [healthcheck] ERROR: %s\n' "$(hc_timestamp)" "$*" >&2
}

# Validate that a file contains a JSON object and optionally matches key/value checks.
# Usage: hc_assert_json_file <file> [required_key] [expected_value]
hc_assert_json_file() {
  local body_file="$1"
  local required_key="${2:-}"
  local expected_value="${3:-}"

  if command -v python3 >/dev/null 2>&1; then
    python3 - "$body_file" "$required_key" "$expected_value" <<'PY'
import json
import sys

body_path, req_key, exp_val = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    with open(body_path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
except Exception as exc:
    sys.stderr.write(f"Invalid JSON payload: {exc}\n")
    sys.exit(1)

if not isinstance(data, dict):
    sys.stderr.write("Expected JSON object response\n")
    sys.exit(1)

if req_key:
    if req_key not in data:
        sys.stderr.write(f"Missing expected JSON key: {req_key}\n")
        sys.exit(1)
    if exp_val and str(data[req_key]) != exp_val:
        sys.stderr.write(
            f"Unexpected JSON value for '{req_key}': got '{data[req_key]}', expected '{exp_val}'\n"
        )
        sys.exit(1)
PY
    return $?
  fi

  if command -v jq >/dev/null 2>&1; then
    if ! jq -e 'type == "object"' "$body_file" >/dev/null 2>&1; then
      return 1
    fi
    if [[ -n "$required_key" ]]; then
      if ! jq -e --arg k "$required_key" 'has($k)' "$body_file" >/dev/null 2>&1; then
        return 1
      fi
      if [[ -n "$expected_value" ]]; then
        if ! jq -e --arg k "$required_key" --arg v "$expected_value" '.[$k] | tostring == $v' "$body_file" >/dev/null 2>&1; then
          return 1
        fi
      fi
    fi
    return 0
  fi

  hc_err "Neither python3 nor jq is available to parse JSON responses."
  return 1
}

# Wait until an HTTP endpoint returns an expected status code (and optional JSON assertion).
# Usage: hc_wait_for_http <method> <url> <expected_statuses_csv> [timeout_s] [interval_s] [post_body] [json_key] [json_val]
hc_wait_for_http() {
  local method="$1"
  local url="$2"
  local expected_csv="$3"
  local timeout_s="${4:-60}"
  local interval_s="${5:-2}"
  local post_body="${6:-}"
  local json_key="${7:-}"
  local json_val="${8:-}"

  local start_ts now_ts elapsed status body_file curl_rc matched
  start_ts="$(date +%s)"
  body_file="$(mktemp)"

  while true; do
    status=""
    curl_rc=0
    if [[ "$method" == "POST" ]]; then
      status="$(curl -sS --max-time 5 -o "$body_file" -w '%{http_code}' \
        -X POST -H "Content-Type: application/json" -d "$post_body" "$url")" || curl_rc=$?
    else
      status="$(curl -sS --max-time 5 -o "$body_file" -w '%{http_code}' \
        -X "$method" "$url")" || curl_rc=$?
    fi

    matched=0
    if [[ "$curl_rc" -eq 0 ]]; then
      local IFS=','
      local code
      for code in $expected_csv; do
        if [[ "$status" == "$code" ]]; then
          matched=1
          break
        fi
      done
    fi

    if [[ "$matched" -eq 1 ]]; then
      if [[ -z "$json_key" ]] && [[ -z "$json_val" ]]; then
        rm -f "$body_file"
        hc_log "PASS $method $url -> HTTP $status"
        return 0
      fi
      if hc_assert_json_file "$body_file" "$json_key" "$json_val"; then
        rm -f "$body_file"
        hc_log "PASS $method $url -> HTTP $status (JSON verified)"
        return 0
      fi
    fi

    now_ts="$(date +%s)"
    elapsed=$((now_ts - start_ts))
    if (( elapsed >= timeout_s )); then
      hc_err "FAIL $method $url after ${elapsed}s (curl_rc=${curl_rc}, http_status=${status:-none}, expected=${expected_csv})"
      if [[ -s "$body_file" ]]; then
        hc_err "Last response body: $(head -c 500 "$body_file")"
      fi
      rm -f "$body_file"
      return 1
    fi

    sleep "$interval_s"
  done
}

# Probe Next.js frontend /api/healthz
hc_probe_web_health() {
  local base_url="$1"
  local timeout_s="${2:-60}"
  hc_wait_for_http "GET" "${base_url%/}/api/healthz" "200" "$timeout_s" 2 "" "status" "ok"
}

# Probe FastAPI backend /readyz and require {"database": "ok"}
hc_probe_backend_health() {
  local base_url="$1"
  local timeout_s="${2:-60}"
  hc_wait_for_http "GET" "${base_url%/}/readyz" "200" "$timeout_s" 2 "" "database" "ok"
}

# Probe FastAPI AI service /readyz and require {"service": "wikime-ai"} (HTTP 200 only when DB readiness passes)
hc_probe_ai_health() {
  local base_url="$1"
  local timeout_s="${2:-60}"
  hc_wait_for_http "GET" "${base_url%/}/readyz" "200" "$timeout_s" 2 "" "service" "wikime-ai"
}

# Synthetic login probe using a dedicated non-existent email so OWNER_EMAIL is never locked out.
# Expects HTTP 401 with JSON {"detail": ...}, proving FastAPI + Argon2id/auth + PostgreSQL lookup work.
hc_probe_auth_login() {
  local base_url="$1"
  local timeout_s="${2:-30}"
  local payload='{"email":"healthcheck-probe@wikime.dev","password":"ProbeInvalidPassword!123"}'
  hc_wait_for_http "POST" "${base_url%/}/api/v1/auth/login" "401" "$timeout_s" 2 "$payload" "detail" ""
}

# Probe unauthenticated protected auth endpoint (expects HTTP 401 JSON)
hc_probe_auth_unauthenticated() {
  local method="$1"
  local url="$2"
  local timeout_s="${3:-30}"
  hc_wait_for_http "$method" "$url" "401" "$timeout_s" 2 "" "detail" ""
}

# Probe public HTML page (expects HTTP 200)
hc_probe_public_page() {
  local url="$1"
  local timeout_s="${2:-30}"
  hc_wait_for_http "GET" "$url" "200" "$timeout_s" 2
}

# Probe public auth capabilities endpoint (expects HTTP 200 JSON with "email_signup" and "oauth")
hc_probe_auth_capabilities() {
  local url="$1"
  local timeout_s="${2:-30}"
  hc_wait_for_http "GET" "$url" "200" "$timeout_s" 2 "" "email_signup" ""
  hc_wait_for_http "GET" "$url" "200" "$timeout_s" 2 "" "oauth" ""
}

# Shared helper to probe a Podman Python module worker container running state and process health
_hc_probe_process_worker_health() {
  local container_name="$1"
  local module_name="$2"
  local label="$3"
  local timeout_s="${4:-30}"
  local podman_bin="${PODMAN_BIN:-podman}"
  local start_ts now_ts elapsed running has_hc
  local consecutive_passes=0

  start_ts="$(date +%s)"
  while true; do
    running="$("$podman_bin" inspect -f '{{.State.Running}}' "$container_name" 2>/dev/null || echo "false")"
    if [[ "$running" == "true" ]]; then
      has_hc="$("$podman_bin" inspect -f '{{if .Config.Healthcheck}}true{{else}}false{{end}}' "$container_name" 2>/dev/null || echo "false")"
      if [[ "$has_hc" == "true" ]]; then
        if "$podman_bin" healthcheck run "$container_name" >/dev/null 2>&1; then
          consecutive_passes=$((consecutive_passes + 1))
        else
          consecutive_passes=0
        fi
      elif "$podman_bin" exec "$container_name" python -c "import os,sys;needle=b'${module_name}';sys.exit(0 if any(needle in open(f'/proc/{d}/cmdline','rb').read() for d in os.listdir('/proc') if d.isdigit() and os.path.exists(f'/proc/{d}/cmdline')) else 1)" >/dev/null 2>&1; then
        consecutive_passes=$((consecutive_passes + 1))
      else
        consecutive_passes=0
      fi

      if (( consecutive_passes >= 2 )); then
        hc_log "PASS ${label} container '$container_name' is running and healthy"
        return 0
      fi
    else
      consecutive_passes=0
    fi

    now_ts="$(date +%s)"
    elapsed=$((now_ts - start_ts))
    if (( elapsed >= timeout_s )); then
      hc_err "FAIL ${label} container '$container_name' health check after ${elapsed}s (running=${running})"
      return 1
    fi

    sleep 2
  done
}

# Probe Podman outbox worker container running state and process health
hc_probe_worker_health() {
  local container_name="$1"
  local timeout_s="${2:-30}"
  _hc_probe_process_worker_health "$container_name" "app.auth.worker" "worker" "$timeout_s"
}

# Probe Podman knowledge worker container running state and process health
hc_probe_knowledge_worker_health() {
  local container_name="$1"
  local timeout_s="${2:-30}"
  _hc_probe_process_worker_health "$container_name" "app.worker" "knowledge worker" "$timeout_s"
}

if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
  if [[ "$#" -lt 2 ]]; then
    cat >&2 <<'EOF'
Usage:
  healthcheck.sh web <base_url> [timeout_s]
  healthcheck.sh backend <base_url> [timeout_s]
  healthcheck.sh ai <base_url> [timeout_s]
  healthcheck.sh auth-login <base_url> [timeout_s]
  healthcheck.sh page <url> [timeout_s]
  healthcheck.sh capabilities <url> [timeout_s]
  healthcheck.sh worker <container_name> [timeout_s]
  healthcheck.sh knowledge-worker <container_name> [timeout_s]
  healthcheck.sh unauth <GET|POST> <url> [timeout_s]
EOF
    exit 2
  fi

  cmd="$1"
  shift
  case "$cmd" in
    web) hc_probe_web_health "$@" ;;
    backend) hc_probe_backend_health "$@" ;;
    ai) hc_probe_ai_health "$@" ;;
    auth-login) hc_probe_auth_login "$@" ;;
    page) hc_probe_public_page "$@" ;;
    capabilities) hc_probe_auth_capabilities "$@" ;;
    worker) hc_probe_worker_health "$@" ;;
    knowledge-worker) hc_probe_knowledge_worker_health "$@" ;;
    unauth) hc_probe_auth_unauthenticated "$@" ;;
    *)
      hc_err "Unknown subcommand: $cmd"
      exit 2
      ;;
  esac
fi
