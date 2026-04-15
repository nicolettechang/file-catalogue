#!/usr/bin/env bash
# Prepare remote scan + integrity outputs without requiring the local machine.
#
# Intended to run on the remote host via cron or a scheduler. It writes scan CSVs,
# integrity CSVs, and a manifest file that a local sync step can fetch later.

set -euo pipefail

usage() {
  cat <<EOF
Usage: $0 --jobs-config PATH [--output-dir PATH] [--integrity-limit N] [--deep] [--follow]

Options:
  --jobs-config PATH  Bash env file defining named jobs (required)
  --output-dir PATH   Remote output directory (default: refresh_exports)
  --integrity-limit N Optional limit passed to integrity checks
  --deep              Pass --deep to integrity checks
  --follow            Pass --follow-symlinks to the scanner
  -h, --help          Show this help
EOF
}

JOBS_CONFIG=""
OUTPUT_DIR="refresh_exports"
INTEGRITY_LIMIT=""
DEEP_FLAG=""
FOLLOW_FLAG=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    --jobs-config)
      JOBS_CONFIG="$2"
      shift 2
      ;;
    --output-dir)
      OUTPUT_DIR="$2"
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
      FOLLOW_FLAG="--follow-symlinks"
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

if [ -z "$JOBS_CONFIG" ] || [ ! -f "$JOBS_CONFIG" ]; then
  echo "A valid --jobs-config file is required." >&2
  exit 1
fi

# shellcheck disable=SC1090
. "$JOBS_CONFIG"
if [ -z "${JOBS-}" ]; then
  echo "Jobs config must define JOBS=\"name1 name2\"" >&2
  exit 1
fi

mkdir -p "$OUTPUT_DIR"
TS=$(date -u +%Y%m%dT%H%M%SZ)
MANIFEST="$OUTPUT_DIR/manifest_${TS}.csv"
LATEST_MANIFEST="$OUTPUT_DIR/latest_manifest.csv"

echo "job_name,scan_csv,integrity_csv,scan_time_utc" > "$MANIFEST"

for job_name in $JOBS; do
  roots_var="ROOTS_${job_name}"
  job_roots="${!roots_var-}"
  if [ -z "$job_roots" ]; then
    echo "Jobs config is missing $roots_var for job $job_name" >&2
    exit 1
  fi

  scan_csv="$OUTPUT_DIR/scan_${job_name}_${TS}.csv"
  integrity_csv="$OUTPUT_DIR/integrity_${job_name}_${TS}.csv"

  echo "=== Remote job: $job_name ==="
  python3 scripts/scan_remote_files.py \
    --roots "$job_roots" \
    --output "$scan_csv" \
    ${FOLLOW_FLAG:+$FOLLOW_FLAG}

  python3 scripts/check_integrity.py \
    --input "$scan_csv" \
    --output-csv "$integrity_csv" \
    ${DEEP_FLAG:+$DEEP_FLAG} \
    ${INTEGRITY_LIMIT:+--limit "$INTEGRITY_LIMIT"}

  echo "${job_name},${scan_csv},${integrity_csv},${TS}" >> "$MANIFEST"
done

cp "$MANIFEST" "$LATEST_MANIFEST"
echo "Remote prepare complete."
echo "Manifest: $MANIFEST"
echo "Latest manifest: $LATEST_MANIFEST"
