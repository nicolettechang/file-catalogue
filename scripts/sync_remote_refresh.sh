#!/usr/bin/env bash
# Fetch remote-prepared scan/integrity CSVs and import them into local DBs.

set -euo pipefail

usage() {
  cat <<EOF
Usage: $0 -t user@host --jobs-config PATH [--remote-output-dir PATH] [--manifest PATH]

Options:
  -t user@host          SSH target (required)
  --jobs-config PATH    Bash env file defining named jobs (required)
  --remote-output-dir   Remote output directory (default: refresh_exports)
  --manifest PATH       Remote manifest path (default: <output-dir>/latest_manifest.csv)
  -h, --help            Show this help
EOF
}

SSH_TARGET=""
JOBS_CONFIG=""
REMOTE_OUTPUT_DIR="refresh_exports"
REMOTE_MANIFEST=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    -t)
      SSH_TARGET="$2"
      shift 2
      ;;
    --jobs-config)
      JOBS_CONFIG="$2"
      shift 2
      ;;
    --remote-output-dir)
      REMOTE_OUTPUT_DIR="$2"
      shift 2
      ;;
    --manifest)
      REMOTE_MANIFEST="$2"
      shift 2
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

if [ -z "$SSH_TARGET" ] || [ -z "$JOBS_CONFIG" ] || [ ! -f "$JOBS_CONFIG" ]; then
  echo "Both -t and a valid --jobs-config are required." >&2
  exit 1
fi

if [ -z "$REMOTE_MANIFEST" ]; then
  REMOTE_MANIFEST="$REMOTE_OUTPUT_DIR/latest_manifest.csv"
fi

# shellcheck disable=SC1090
. "$JOBS_CONFIG"
if [ -z "${JOBS-}" ]; then
  echo "Jobs config must define JOBS=\"name1 name2\"" >&2
  exit 1
fi

mkdir -p data
LOCAL_MANIFEST="data/$(basename "$REMOTE_MANIFEST")"
scp "$SSH_TARGET":"$REMOTE_MANIFEST" "$LOCAL_MANIFEST"

tail -n +2 "$LOCAL_MANIFEST" | while IFS=, read -r job_name scan_csv integrity_csv scan_time_utc; do
  db_var="DB_${job_name}"
  job_db="${!db_var-}"
  if [ -z "$job_db" ]; then
    echo "Jobs config is missing $db_var for job $job_name" >&2
    exit 1
  fi

  local_scan="data/$(basename "$scan_csv")"
  local_integrity="data/$(basename "$integrity_csv")"

  echo "=== Sync job: $job_name ==="
  scp "$SSH_TARGET":"$scan_csv" "$local_scan"
  scp "$SSH_TARGET":"$integrity_csv" "$local_integrity"

  mkdir -p "$(dirname "$job_db")"
  python3 scripts/import_snapshot.py --input "$local_scan" --db "$job_db"
  python3 scripts/import_integrity_issues.py --input "$local_integrity" --db "$job_db"

  echo "Imported into $job_db"
done

echo "Sync complete."
