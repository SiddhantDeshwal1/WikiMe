#!/usr/bin/env bash
# Dry-run-by-default Neon PG 18.7 -> local PG 18 dump, restore, and parity check.
# Pass DB passwords exclusively via environment variables (SOURCE_PG_PASSWORD and,
# when restoring via podman run, TARGET_PG_PASSWORD). Passwords are written strictly
# to 0600 tmpfs PGPASSFILE entries and never echoed or passed on CLI argv.

set -euo pipefail

MODE="dry-run"
CONFIRM=0
SOURCE_HOST=""
SOURCE_PORT="5432"
SOURCE_DB="wikime"
SOURCE_USER="wikime_backup"
SOURCE_SSLMODE="verify-full"
TARGET_CONTAINER="wikime-postgres"
TARGET_DB="wikime"
TARGET_USER="wikime"
PG_IMAGE="docker.io/library/postgres:18-alpine"
DUMP_FILE=""
SKIP_RESTORE=0
PODMAN_BIN="${PODMAN_BIN:-podman}"

TMP_DIR=""
SOURCE_PGPASS=""
TARGET_PGPASS=""
TEMP_DUMP_PATH=""

cleanup() {
  if [[ -n "${TMP_DIR}" && -d "${TMP_DIR}" ]]; then
    rm -rf "${TMP_DIR}"
  fi
}
trap cleanup EXIT

log() {
  printf '[%s] [cutover-local-pg18] %s\n' "$(date -u +"%Y-%m-%dT%H:%M:%SZ")" "$*"
}

err() {
  printf '[%s] [cutover-local-pg18] ERROR: %s\n' "$(date -u +"%Y-%m-%dT%H:%M:%SZ")" "$*" >&2
}

usage() {
  cat <<'EOF'
Usage:
  cutover-local-pg18.sh [OPTIONS]

Modes (default: dry-run):
  --mode dry-run|rehearse|cutover   Execution mode. Mutating operations require --confirm.
  --confirm                         Explicitly authorize pg_restore / cutover mutation.

Source (Neon PG 18) options:
  --source-host HOST                Source PostgreSQL hostname (required for rehearse/cutover)
  --source-port PORT                Source PostgreSQL port (default: 5432)
  --source-db DB                    Source database name (default: wikime)
  --source-user USER                Source role name (default: wikime_backup)
  --source-sslmode MODE             Source TLS sslmode (default: verify-full)

Target (local PG 18 container) options:
  --target-container NAME           Target Podman container name (default: wikime-postgres)
  --target-db DB                    Target database name (default: wikime)
  --target-user USER                Target role name (default: wikime)

Runtime options:
  --pg-image IMAGE                  PG 18 client container image (default: docker.io/library/postgres:18-alpine)
  --dump-file PATH                  Save custom-format dump to PATH (otherwise temp file cleaned on exit)
  --skip-restore                    Export dump and run read-only parity check only (skip pg_restore)
  -h, --help                        Show this help text and exit

Password environment variables (never passed on CLI argv or printed):
  SOURCE_PG_PASSWORD                Required for rehearse/cutover (written to 0600 tmpfs PGPASSFILE)
  TARGET_PG_PASSWORD                Required for TCP podman run pg_restore (written to 0600 tmpfs PGPASSFILE)
                                    Optional when --skip-restore is used (falls back to container unix socket)
EOF
}

pgpass_escape() {
  local raw="$1"
  raw="${raw//\\/\\\\}"
  raw="${raw//:/\\:}"
  printf '%s' "$raw"
}

is_tmpfs_path() {
  local path="$1"
  local resolved best_mount="" best_fs=""
  local line mp fs
  local -a fields

  [[ -d "$path" && -w "$path" && -x "$path" ]] || return 1
  [[ -r /proc/mounts ]] || return 1
  resolved="$(realpath "$path" 2>/dev/null || printf '%s' "$path")"

  while IFS= read -r line; do
    read -r -a fields <<< "$line"
    (( ${#fields[@]} >= 3 )) || continue
    mp="${fields[1]}"
    fs="${fields[2]}"
    mp="${mp//\\040/ }"
    mp="${mp//\\011/$'\t'}"
    mp="${mp//\\012/$'\n'}"
    mp="${mp//\\134/\\}"
    if [[ "$mp" == "/" || "$resolved" == "$mp" || "$resolved" == "${mp}/"* ]]; then
      if (( ${#mp} >= ${#best_mount} )); then
        best_mount="$mp"
        best_fs="$fs"
      fi
    fi
  done < /proc/mounts

  [[ "$best_fs" == "tmpfs" ]]
}

pick_tmpfs_dir() {
  local uid candidate
  uid="$(id -u)"
  for candidate in "${XDG_RUNTIME_DIR:-}" "/run/user/${uid}" "/dev/shm"; do
    [[ -n "$candidate" ]] || continue
    if is_tmpfs_path "$candidate"; then
      printf '%s' "$candidate"
      return 0
    fi
  done
  err "No writable tmpfs directory found (checked XDG_RUNTIME_DIR, /run/user/${uid}, /dev/shm)."
  return 1
}

init_tmpfs_workspace() {
  local base_dir
  base_dir="$(pick_tmpfs_dir)"
  TMP_DIR="$(mktemp -d "${base_dir%/}/wikime-pg18-cutover.XXXXXX")"
  chmod 700 "$TMP_DIR"
}

write_pgpass_file() {
  local path="$1"
  local host="$2"
  local port="$3"
  local db="$4"
  local user="$5"
  local password="$6"
  local esc_host esc_db esc_user esc_pw

  esc_host="$(pgpass_escape "$host")"
  esc_db="$(pgpass_escape "$db")"
  esc_user="$(pgpass_escape "$user")"
  esc_pw="$(pgpass_escape "$password")"

  (
    umask 077
    printf '%s:%s:%s:%s:%s\n' "$esc_host" "$port" "$esc_db" "$esc_user" "$esc_pw" > "$path"
  )
  chmod 600 "$path"
}

validate_identifier() {
  local label="$1"
  local value="$2"
  if [[ -z "$value" || ! "$value" =~ ^[A-Za-z0-9._-]+$ ]]; then
    err "Invalid ${label}: '${value}'"
    return 1
  fi
}

validate_port() {
  local value="$1"
  if [[ ! "$value" =~ ^[0-9]+$ ]] || (( value < 1 || value > 65535 )); then
    err "Invalid --source-port: '${value}' (must be 1..65535)"
    return 1
  fi
}

validate_sslmode() {
  case "$1" in
    require|verify-ca|verify-full) return 0 ;;
    *)
      err "Invalid --source-sslmode '${1}' (must be require, verify-ca, or verify-full)."
      return 1
      ;;
  esac
}

quote_sql_ident() {
  local ident="$1"
  printf '"%s"' "${ident//\"/\"\"}"
}

psql_source() {
  local sql="$1"
  "$PODMAN_BIN" run --rm --userns=keep-id \
    -e "PGPASSFILE=/run/secrets/pgpass" \
    -e "PGSSLMODE=${SOURCE_SSLMODE}" \
    -e "PGSSLROOTCERT=system" \
    -v "${SOURCE_PGPASS}:/run/secrets/pgpass:ro,Z" \
    "$PG_IMAGE" \
    psql -h "$SOURCE_HOST" -p "$SOURCE_PORT" -U "$SOURCE_USER" -d "$SOURCE_DB" \
      -Atq -v ON_ERROR_STOP=1 -c "$sql"
}

psql_target() {
  local sql="$1"
  if [[ -n "$TARGET_PGPASS" ]]; then
    "$PODMAN_BIN" run --rm --userns=keep-id \
      --network "container:${TARGET_CONTAINER}" \
      -e "PGPASSFILE=/run/secrets/pgpass" \
      -e "PGSSLMODE=disable" \
      -v "${TARGET_PGPASS}:/run/secrets/pgpass:ro,Z" \
      "$PG_IMAGE" \
      psql -h "127.0.0.1" -p "5432" -U "$TARGET_USER" -d "$TARGET_DB" \
        -Atq -v ON_ERROR_STOP=1 -c "$sql"
  else
    "$PODMAN_BIN" exec "$TARGET_CONTAINER" \
      psql -U "$TARGET_USER" -d "$TARGET_DB" \
        -Atq -v ON_ERROR_STOP=1 -c "$sql"
  fi
}

collect_row_counts() {
  local side="$1"
  local tables_raw tbl qtbl cnt
  if [[ "$side" == "source" ]]; then
    tables_raw="$(psql_source "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename;")"
  else
    tables_raw="$(psql_target "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename;")"
  fi
  if [[ -z "$tables_raw" ]]; then
    return 0
  fi
  while IFS= read -r tbl; do
    [[ -n "$tbl" ]] || continue
    qtbl="$(quote_sql_ident "$tbl")"
    if [[ "$side" == "source" ]]; then
      cnt="$(psql_source "SELECT count(*) FROM public.${qtbl};")"
    else
      cnt="$(psql_target "SELECT count(*) FROM public.${qtbl};")"
    fi
    printf '%s=%s\n' "$tbl" "$cnt"
  done <<< "$tables_raw"
}

collect_migrations() {
  local side="$1"
  local exists sql
  sql="SELECT to_regclass('public.schema_migrations') IS NOT NULL;"
  if [[ "$side" == "source" ]]; then
    exists="$(psql_source "$sql")"
  else
    exists="$(psql_target "$sql")"
  fi
  if [[ "$exists" != "t" ]]; then
    printf 'MISSING_TABLE\n'
    return 0
  fi
  sql="SELECT version || ':' || checksum FROM public.schema_migrations ORDER BY version;"
  if [[ "$side" == "source" ]]; then
    psql_source "$sql"
  else
    psql_target "$sql"
  fi
}

run_parity_check() {
  local mismatches=0
  local src_ver tgt_ver src_major tgt_major
  local src_tables tgt_tables src_idx tgt_idx src_con tgt_con
  local src_rows_file tgt_rows_file src_mig_file tgt_mig_file
  local src_mig_cnt tgt_mig_cnt

  log "Running read-only parity check (source vs target)..."

  src_ver="$(psql_source "SHOW server_version;")"
  tgt_ver="$(psql_target "SHOW server_version;")"
  src_major="${src_ver%%.*}"
  src_major="${src_major%% *}"
  tgt_major="${tgt_ver%%.*}"
  tgt_major="${tgt_major%% *}"
  log "server_version: source='${src_ver}' target='${tgt_ver}'"
  if [[ "$src_major" != "$tgt_major" ]]; then
    err "PARITY MISMATCH: PostgreSQL major version differs (source=${src_major}, target=${tgt_major})."
    mismatches=$((mismatches + 1))
  fi

  src_tables="$(psql_source "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE';")"
  tgt_tables="$(psql_target "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE';")"
  log "public table count: source=${src_tables} target=${tgt_tables}"
  if [[ "$src_tables" != "$tgt_tables" ]]; then
    err "PARITY MISMATCH: public table count differs (source=${src_tables}, target=${tgt_tables})."
    mismatches=$((mismatches + 1))
  fi

  src_idx="$(psql_source "SELECT count(*) FROM pg_indexes WHERE schemaname = 'public';")"
  tgt_idx="$(psql_target "SELECT count(*) FROM pg_indexes WHERE schemaname = 'public';")"
  log "public index count: source=${src_idx} target=${tgt_idx}"
  if [[ "$src_idx" != "$tgt_idx" ]]; then
    err "PARITY MISMATCH: public index count differs (source=${src_idx}, target=${tgt_idx})."
    mismatches=$((mismatches + 1))
  fi

  src_con="$(psql_source "SELECT count(*) FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace WHERE n.nspname = 'public';")"
  tgt_con="$(psql_target "SELECT count(*) FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace WHERE n.nspname = 'public';")"
  log "public constraint count: source=${src_con} target=${tgt_con}"
  if [[ "$src_con" != "$tgt_con" ]]; then
    err "PARITY MISMATCH: public constraint count differs (source=${src_con}, target=${tgt_con})."
    mismatches=$((mismatches + 1))
  fi

  src_rows_file="${TMP_DIR}/source_rows.txt"
  tgt_rows_file="${TMP_DIR}/target_rows.txt"
  collect_row_counts "source" > "$src_rows_file"
  collect_row_counts "target" > "$tgt_rows_file"
  if ! diff -u "$src_rows_file" "$tgt_rows_file"; then
    err "PARITY MISMATCH: per-table row counts differ."
    mismatches=$((mismatches + 1))
  else
    log "per-table row counts: MATCH ($(wc -l < "$src_rows_file") table(s))"
  fi

  src_mig_file="${TMP_DIR}/source_migrations.txt"
  tgt_mig_file="${TMP_DIR}/target_migrations.txt"
  collect_migrations "source" > "$src_mig_file"
  collect_migrations "target" > "$tgt_mig_file"
  src_mig_cnt="$(wc -l < "$src_mig_file")"
  tgt_mig_cnt="$(wc -l < "$tgt_mig_file")"
  log "schema_migrations count: source=${src_mig_cnt} target=${tgt_mig_cnt}"
  if ! diff -u "$src_mig_file" "$tgt_mig_file"; then
    err "PARITY MISMATCH: schema_migrations count or checksums differ."
    mismatches=$((mismatches + 1))
  else
    log "schema_migrations checksums: MATCH"
  fi

  if (( mismatches > 0 )); then
    err "Parity check FAILED with ${mismatches} mismatch group(s)."
    return 1
  fi
  log "Parity check PASSED (all 6 metrics match)."
}

print_dry_run_plan() {
  local display_host="${SOURCE_HOST:-<SOURCE_HOST>}"
  local display_dump="${DUMP_FILE:-<tmpfs>/wikime-neon-pg18.dump}"
  log "MODE=dry-run (no secrets read into subprocesses, no containers launched, no mutations)"
  log "Plan:"
  log "  1. Create 0600 tmpfs PGPASSFILE from SOURCE_PG_PASSWORD (cleanup via EXIT trap)."
  log "  2. Dump Neon PG 18 source:"
  log "     ${PODMAN_BIN} run --rm --userns=keep-id -e PGPASSFILE=/run/secrets/pgpass -e PGSSLMODE=${SOURCE_SSLMODE} -v <tmpfs-pgpass>:/run/secrets/pgpass:ro,Z ${PG_IMAGE} pg_dump -h ${display_host} -p ${SOURCE_PORT} -U ${SOURCE_USER} -d ${SOURCE_DB} -Fc --no-owner --no-privileges > ${display_dump}"
  if (( SKIP_RESTORE == 1 )); then
    log "  3. Restore SKIPPED (--skip-restore)."
  else
    log "  3. Restore into target container '${TARGET_CONTAINER}' (requires --confirm and TARGET_PG_PASSWORD):"
    log "     ${PODMAN_BIN} run --rm -i --userns=keep-id --network container:${TARGET_CONTAINER} -e PGPASSFILE=/run/secrets/pgpass -e PGSSLMODE=disable -v <tmpfs-target-pgpass>:/run/secrets/pgpass:ro,Z ${PG_IMAGE} pg_restore -h 127.0.0.1 -p 5432 -U ${TARGET_USER} -d ${TARGET_DB} --clean --if-exists --no-owner --no-privileges --single-transaction --exit-on-error < ${display_dump}"
  fi
  log "  4. Read-only parity check: server_version major, public table count, exact per-table row counts, index count, constraint count, schema_migrations count & checksums."
  log "To execute mutations, rerun with --mode rehearse|cutover --confirm --source-host <HOST>."
}

parse_args() {
  while (( $# > 0 )); do
    case "$1" in
      --mode)
        (( $# >= 2 )) || { err "--mode requires a value"; return 1; }
        MODE="$2"
        shift 2
        ;;
      --confirm)
        CONFIRM=1
        shift
        ;;
      --source-host)
        (( $# >= 2 )) || { err "--source-host requires a value"; return 1; }
        SOURCE_HOST="$2"
        shift 2
        ;;
      --source-port)
        (( $# >= 2 )) || { err "--source-port requires a value"; return 1; }
        SOURCE_PORT="$2"
        shift 2
        ;;
      --source-db)
        (( $# >= 2 )) || { err "--source-db requires a value"; return 1; }
        SOURCE_DB="$2"
        shift 2
        ;;
      --source-user)
        (( $# >= 2 )) || { err "--source-user requires a value"; return 1; }
        SOURCE_USER="$2"
        shift 2
        ;;
      --source-sslmode)
        (( $# >= 2 )) || { err "--source-sslmode requires a value"; return 1; }
        SOURCE_SSLMODE="$2"
        shift 2
        ;;
      --target-container)
        (( $# >= 2 )) || { err "--target-container requires a value"; return 1; }
        TARGET_CONTAINER="$2"
        shift 2
        ;;
      --target-db)
        (( $# >= 2 )) || { err "--target-db requires a value"; return 1; }
        TARGET_DB="$2"
        shift 2
        ;;
      --target-user)
        (( $# >= 2 )) || { err "--target-user requires a value"; return 1; }
        TARGET_USER="$2"
        shift 2
        ;;
      --pg-image)
        (( $# >= 2 )) || { err "--pg-image requires a value"; return 1; }
        PG_IMAGE="$2"
        shift 2
        ;;
      --dump-file)
        (( $# >= 2 )) || { err "--dump-file requires a value"; return 1; }
        DUMP_FILE="$2"
        shift 2
        ;;
      --skip-restore)
        SKIP_RESTORE=1
        shift
        ;;
      -h|--help)
        usage
        exit 0
        ;;
      *)
        err "Unknown option: $1"
        usage >&2
        return 1
        ;;
    esac
  done
}

main() {
  parse_args "$@"

  case "$MODE" in
    dry-run|rehearse|cutover) ;;
    *)
      err "Invalid --mode '${MODE}': must be dry-run, rehearse, or cutover."
      return 1
      ;;
  esac

  validate_port "$SOURCE_PORT"
  validate_sslmode "$SOURCE_SSLMODE"
  validate_identifier "--source-db" "$SOURCE_DB"
  validate_identifier "--source-user" "$SOURCE_USER"
  validate_identifier "--target-container" "$TARGET_CONTAINER"
  validate_identifier "--target-db" "$TARGET_DB"
  validate_identifier "--target-user" "$TARGET_USER"

  if [[ -n "$SOURCE_HOST" ]]; then
    validate_identifier "--source-host" "$SOURCE_HOST"
  fi

  if [[ "$MODE" == "dry-run" ]]; then
    print_dry_run_plan
    return 0
  fi

  if [[ "$MODE" == "cutover" && "$CONFIRM" -ne 1 ]]; then
    err "Refusing --mode cutover without explicit --confirm."
    return 1
  fi

  if [[ "$MODE" == "rehearse" && "$SKIP_RESTORE" -ne 1 && "$CONFIRM" -ne 1 ]]; then
    err "Refusing --mode rehearse restore without explicit --confirm (or pass --skip-restore for read-only export + parity check)."
    return 1
  fi

  if [[ -z "$SOURCE_HOST" ]]; then
    err "--source-host is required for --mode ${MODE}."
    return 1
  fi

  if [[ -z "${SOURCE_PG_PASSWORD:-}" ]]; then
    err "SOURCE_PG_PASSWORD environment variable is required for --mode ${MODE}."
    return 1
  fi

  if (( SKIP_RESTORE == 0 )) && [[ -z "${TARGET_PG_PASSWORD:-}" ]]; then
    err "TARGET_PG_PASSWORD environment variable is required for pg_restore via podman run (or pass --skip-restore)."
    return 1
  fi

  command -v "$PODMAN_BIN" >/dev/null 2>&1 || { err "Required binary not found: ${PODMAN_BIN}"; return 1; }

  init_tmpfs_workspace

  SOURCE_PGPASS="${TMP_DIR}/source.pgpass"
  write_pgpass_file "$SOURCE_PGPASS" "$SOURCE_HOST" "$SOURCE_PORT" "$SOURCE_DB" "$SOURCE_USER" "$SOURCE_PG_PASSWORD"
  unset SOURCE_PG_PASSWORD

  if [[ -n "${TARGET_PG_PASSWORD:-}" ]]; then
    TARGET_PGPASS="${TMP_DIR}/target.pgpass"
    write_pgpass_file "$TARGET_PGPASS" "127.0.0.1" "5432" "$TARGET_DB" "$TARGET_USER" "$TARGET_PG_PASSWORD"
    unset TARGET_PG_PASSWORD
  fi

  local active_dump="$DUMP_FILE"
  if [[ -z "$active_dump" ]]; then
    TEMP_DUMP_PATH="${TMP_DIR}/wikime-neon-pg18.dump"
    active_dump="$TEMP_DUMP_PATH"
  else
    mkdir -p "$(dirname "$active_dump")"
  fi

  log "Exporting custom-format PG 18 dump from ${SOURCE_HOST}:${SOURCE_PORT}/${SOURCE_DB} (role ${SOURCE_USER}, sslmode=${SOURCE_SSLMODE})..."
  (
    umask 077
    "$PODMAN_BIN" run --rm --userns=keep-id \
      -e "PGPASSFILE=/run/secrets/pgpass" \
      -e "PGSSLMODE=${SOURCE_SSLMODE}" \
      -e "PGSSLROOTCERT=system" \
      -v "${SOURCE_PGPASS}:/run/secrets/pgpass:ro,Z" \
      "$PG_IMAGE" \
      pg_dump -h "$SOURCE_HOST" -p "$SOURCE_PORT" -U "$SOURCE_USER" -d "$SOURCE_DB" \
        -Fc --no-owner --no-privileges > "$active_dump"
  )
  chmod 600 "$active_dump"
  log "Dump completed ($(wc -c < "$active_dump") bytes)."

  if (( SKIP_RESTORE == 0 )); then
    log "Restoring dump into target container '${TARGET_CONTAINER}' database '${TARGET_DB}' (single transaction)..."
    "$PODMAN_BIN" run --rm -i --userns=keep-id \
      --network "container:${TARGET_CONTAINER}" \
      -e "PGPASSFILE=/run/secrets/pgpass" \
      -e "PGSSLMODE=disable" \
      -v "${TARGET_PGPASS}:/run/secrets/pgpass:ro,Z" \
      "$PG_IMAGE" \
      pg_restore -h "127.0.0.1" -p "5432" -U "$TARGET_USER" -d "$TARGET_DB" \
        --clean --if-exists --no-owner --no-privileges --single-transaction --exit-on-error < "$active_dump"
    log "Restore completed."
  else
    log "Skipping pg_restore (--skip-restore)."
  fi

  run_parity_check
  log "Completed --mode ${MODE} cleanly."
}

main "$@"
