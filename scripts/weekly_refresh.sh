#!/usr/bin/env bash
# End-to-end refresh wrapper for scheduled runs.
#
# Workflow:
# 1. Start a detached remote scan
# 2. Poll until the remote snapshot is ready
# 3. Fetch and import the snapshot into the local SQLite DB
# 4. Run remote integrity checks against that remote snapshot
# 5. Fetch and import integrity results into the same local DB
#
# Supports:
# - a single target via --db and -R
# - multiple named targets via --jobs-config

set -euo pipefail

usage() {
  cat <<EOF
Usage: $0 -t user@host [-p /path/to/remote/repo] [-R roots] [-m module_name] [--db PATH] [--jobs-config PATH] [--poll-seconds N] [--integrity-limit N] [--deep] [--follow]

Options:
  -t user@host        SSH target (required)
  -p /remote/repo     Path to repository on remote host (default: REPO_DIR from config/example_paths.env)
  -R roots            Comma-separated roots to scan
  -m module_name      Module name to load remotely
  --db PATH           Local SQLite DB path (default: data/file_catalogue.db)
  --jobs-config PATH  Bash env file defining multiple named refresh jobs
  --poll-seconds N    Seconds between detached-scan checks (default: 60)
  --integrity-limit N Optional limit passed to remote integrity checks
  --deep              Pass --deep to remote integrity checks
  --follow            Pass --follow-symlinks to the remote scan
  -h, --help          Show this help
EOF
}

SSH_TARGET=""
REMOTE_REPO=""
ROOTS=""
MODULE_NAME=""
DB_PATH="data/file_catalogue.db"
JOBS_CONFIG=""
POLL_SECONDS="60"
INTEGRITY_LIMIT=""
DEEP_FLAG=""
FOLLOW_FLAG=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    -t)
      SSH_TARGET="$2"
      shift 2
      ;;
    -p)
      REMOTE_REPO="$2"
      shift 2
      ;;
    -R)
      ROOTS="$2"
      shift 2
      ;;
    -m)
      MODULE_NAME="$2"
      shift 2
      ;;
    --db)
      DB_PATH="$2"
      shift 2
      ;;
    --jobs-config)
      JOBS_CONFIG="$2"
      shift 2
      ;;
    --poll-seconds)
      POLL_SECONDS="$2"
      shift 2
      ;;
    --integrity-limit)
      INTEGRITY_LIMIT="$2"
      shift 2
      ;;
    --deep)
      DEEP_FLAG="--deep"
      shift 1
      ;;
    --follow)
      FOLLOW_FLAG="--follow"
      shift 1
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

if [ -z "$SSH_TARGET" ]; then
  echo "Missing required SSH target." >&2
  usage >&2
  exit 1
fi

slugify() {
  printf '%s' "$1" | tr -cs '[:alnum:]' '_'
}

run_job() {
  local job_name="$1"
  local job_roots="$2"
  local job_db="$3"
  local ts remote_scan_out remote_scan_log local_scan_file
  local remote_integrity_out local_integrity_file
  local -a scan_cmd integrity_cmd

  ts=$(date -u +%Y%m%dT%H%M%SZ)
  remote_scan_out="/tmp/scan_$(slugify "$job_name")_${ts}.csv"
  remote_scan_log="/tmp/scan_$(slugify "$job_name")_${ts}.log"

  scan_cmd=(
    bash scripts/remote_scan_and_fetch.sh
    -t "$SSH_TARGET"
    -o "$remote_scan_out"
    --remote-log "$remote_scan_log"
    --detach
  )

  if [ -n "$REMOTE_REPO" ]; then
    scan_cmd+=( -p "$REMOTE_REPO" )
  fi
  if [ -n "$job_roots" ]; then
    scan_cmd+=( -R "$job_roots" )
  fi
  if [ -n "$MODULE_NAME" ]; then
    scan_cmd+=( -m "$MODULE_NAME" )
  fi
  if [ -n "$FOLLOW_FLAG" ]; then
    scan_cmd+=( "$FOLLOW_FLAG" )
  fi

  echo
  echo "=== Refresh job: $job_name ==="
  echo "Starting detached remote scan..."
  "${scan_cmd[@]}"

  echo "Waiting for remote snapshot: $remote_scan_out"
  while true; do
    if ssh "$SSH_TARGET" "test -s '$remote_scan_out'"; then
      echo "Remote snapshot is ready."
      break
    fi
    echo "Snapshot not ready yet; sleeping ${POLL_SECONDS}s"
    sleep "$POLL_SECONDS"
  done

  mkdir -p "$(dirname "$job_db")"
  mkdir -p data
  local_scan_file="data/$(basename "$remote_scan_out")"
  scp "$SSH_TARGET":"$remote_scan_out" "$local_scan_file"

  echo "Importing snapshot into $job_db"
  python3 scripts/import_snapshot.py --input "$local_scan_file" --db "$job_db"

  remote_integrity_out="/tmp/integrity_$(slugify "$job_name")_${ts}.csv"
  integrity_cmd=(
    bash scripts/remote_check_integrity_and_fetch.sh
    -t "$SSH_TARGET"
    --remote-input "$remote_scan_out"
    -o "$remote_integrity_out"
  )

  if [ -n "$REMOTE_REPO" ]; then
    integrity_cmd+=( -p "$REMOTE_REPO" )
  fi
  if [ -n "$MODULE_NAME" ]; then
    integrity_cmd+=( -m "$MODULE_NAME" )
  fi
  if [ -n "$DEEP_FLAG" ]; then
    integrity_cmd+=( "$DEEP_FLAG" )
  fi
  if [ -n "$INTEGRITY_LIMIT" ]; then
    integrity_cmd+=( --limit "$INTEGRITY_LIMIT" )
  fi

  echo "Running remote integrity checks..."
  "${integrity_cmd[@]}"

  local_integrity_file="data/$(basename "$remote_integrity_out")"
  if [ ! -f "$local_integrity_file" ]; then
    echo "Integrity CSV was not fetched into data/: $local_integrity_file" >&2
    exit 1
  fi

  echo "Importing integrity results from $local_integrity_file into $job_db"
  python3 scripts/import_integrity_issues.py --input "$local_integrity_file" --db "$job_db"

  echo "Refresh complete for $job_name."
  echo "Database ready: $job_db"
  echo "Tree browser: bash scripts/run_tree_browser.sh --db $job_db"
}

if [ -n "$JOBS_CONFIG" ]; then
  if [ ! -f "$JOBS_CONFIG" ]; then
    echo "Jobs config not found: $JOBS_CONFIG" >&2
    exit 1
  fi
  # shellcheck disable=SC1090
  . "$JOBS_CONFIG"
  if [ -z "${JOBS-}" ]; then
    echo "Jobs config must define JOBS=\"name1 name2\"" >&2
    exit 1
  fi

  for job_name in $JOBS; do
    roots_var="ROOTS_${job_name}"
    db_var="DB_${job_name}"
    job_roots="${!roots_var-}"
    job_db="${!db_var-}"
    if [ -z "$job_db" ]; then
      echo "Jobs config is missing $db_var for job $job_name" >&2
      exit 1
    fi
    run_job "$job_name" "$job_roots" "$job_db"
  done
else
  run_job "default" "$ROOTS" "$DB_PATH"
fi
