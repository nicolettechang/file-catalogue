#!/usr/bin/env bash
# Remote integrity check + fetch wrapper
#
# Runs scripts/check_integrity.py on a remote host where the files actually
# exist, then copies the resulting CSV back to the local machine.

set -euo pipefail

usage() {
  cat <<EOF
Usage: $0 -t user@host [-p /path/to/remote/repo] [--remote-input PATH | --remote-db PATH] [-o remote_output] [-l local_dest] [-i identity_file] [-m module_name] [-c precommand] [-P python_bin] [--deep] [--limit N]

Options:
  -t user@host        SSH target (required)
  -p /remote/repo     Path to repository on remote host (default: REPO_DIR from config/example_paths.env)
  --remote-input PATH Remote CSV snapshot to read on the remote host
  --remote-db PATH    Remote SQLite DB to read on the remote host
  -o remote_output    Remote output CSV path (default /tmp/integrity_<ts>.csv)
  -l local_dest       Local directory to store fetched CSV (default data/)
  -i identity_file    SSH identity file to use with -i
  -m module_name      Module name to load on the remote before running
  -c precommand       Arbitrary command to run before the checker (takes precedence over -m)
  -P python_bin       Remote Python executable to use (default: auto-detect python3/python)
  --deep              Pass --deep to the checker
  --limit N           Limit number of files checked (useful for testing)
  -h                  Show this help
EOF
  exit 1
}

if [ "$#" -eq 0 ]; then
  usage
fi

SSH_ID=""
SSH_TARGET=""
REMOTE_REPO=""
REMOTE_INPUT=""
REMOTE_DB=""
REMOTE_OUT=""
LOCAL_DEST="data"
MODULE_NAME=""
PRE_CMD=""
REMOTE_PYTHON=""
DEEP_FLAG=""
LIMIT_VALUE=""
DEBUG=0

TS=$(date -u +%Y%m%dT%H%M%SZ)
LOG_DIR="logs"
mkdir -p "$LOG_DIR"
LOGFILE="$LOG_DIR/remote_integrity_${TS}.log"
exec > >(tee -a "$LOGFILE") 2>&1

if [ -z "$REMOTE_OUT" ]; then
  REMOTE_OUT="/tmp/integrity_${TS}.csv"
fi

while [ "$#" -gt 0 ]; do
  case "$1" in
    -t) SSH_TARGET="$2"; shift 2;;
    -p) REMOTE_REPO="$2"; shift 2;;
    --remote-input) REMOTE_INPUT="$2"; shift 2;;
    --remote-db) REMOTE_DB="$2"; shift 2;;
    -o) REMOTE_OUT="$2"; shift 2;;
    -l) LOCAL_DEST="$2"; shift 2;;
    -i) SSH_ID="$2"; shift 2;;
    -m) MODULE_NAME="$2"; shift 2;;
    -c) PRE_CMD="$2"; shift 2;;
    -P) REMOTE_PYTHON="$2"; shift 2;;
    --deep) DEEP_FLAG="--deep"; shift 1;;
    --limit) LIMIT_VALUE="$2"; shift 2;;
    -D|--debug) DEBUG=1; shift 1;;
    -h) usage;;
    --) shift; break;;
    *) echo "Unknown arg: $1" >&2; usage;;
  esac
done

if [ -z "$SSH_TARGET" ]; then
  echo "Missing required SSH target." >&2
  usage
fi

if [ -n "$REMOTE_INPUT" ] && [ -n "$REMOTE_DB" ]; then
  echo "Use either --remote-input or --remote-db, not both." >&2
  usage
fi

echo "Reading remote repo path from config/example_paths.env if not provided via -p..."
if [ -z "$REMOTE_REPO" ] && [ -f "config/example_paths.env" ]; then
  # shellcheck disable=SC1090
  . config/example_paths.env
  if [ -n "${REPO_DIR-}" ]; then
    REMOTE_REPO="$REPO_DIR"
  fi
fi
echo "Using remote repo path: $REMOTE_REPO"

if [ -z "$REMOTE_REPO" ]; then
  echo "Missing remote repo path: pass -p or set REPO_DIR in config/example_paths.env." >&2
  usage
fi

if [ -z "$REMOTE_INPUT" ] && [ -z "$REMOTE_DB" ]; then
  REMOTE_INPUT="/tmp/scan_latest.csv"
fi

SSH_OPTS=( -o BatchMode=yes -o StrictHostKeyChecking=accept-new )
if [ -n "$SSH_ID" ]; then
  SSH_OPTS+=( -i "$SSH_ID" )
fi

REMOTE_PRE=""
if [ -n "$PRE_CMD" ]; then
  REMOTE_PRE="$PRE_CMD"
elif [ -n "$MODULE_NAME" ]; then
  REMOTE_PRE="module load $MODULE_NAME"
else
  MODULES_FROM_CONFIG=""
  if [ -f "config/example_paths.env" ]; then
    # shellcheck disable=SC1090
    . config/example_paths.env
    MODULES_FROM_CONFIG="${MODULES-}"
  fi
  if [ -n "$MODULES_FROM_CONFIG" ]; then
    for m in $MODULES_FROM_CONFIG; do
      if [ -z "$REMOTE_PRE" ]; then
        REMOTE_PRE="module load $m"
      else
        REMOTE_PRE="$REMOTE_PRE && module load $m"
      fi
    done
  elif [ -f "config/example_remote_modules.env" ]; then
    # shellcheck disable=SC1090
    . config/example_remote_modules.env
    if [ -n "${MODULES-}" ]; then
      for m in $MODULES; do
        if [ -z "$REMOTE_PRE" ]; then
          REMOTE_PRE="module load $m"
        else
          REMOTE_PRE="$REMOTE_PRE && module load $m"
        fi
      done
    fi
  fi
fi
echo "Remote pre-command: ${REMOTE_PRE:-(none)}"

if [ -n "$REMOTE_PYTHON" ]; then
  PYTHON_DETECT_CMD="REMOTE_PYTHON='$REMOTE_PYTHON'"
else
  PYTHON_DETECT_CMD="if command -v python3 >/dev/null 2>&1; then REMOTE_PYTHON=python3; elif command -v python >/dev/null 2>&1; then REMOTE_PYTHON=python; else echo 'No python executable found on remote host.' >&2; exit 127; fi"
fi

CHECK_CMD="\$REMOTE_PYTHON '$REMOTE_REPO/scripts/check_integrity.py'"
if [ -n "$REMOTE_INPUT" ]; then
  CHECK_CMD="$CHECK_CMD --input '$REMOTE_INPUT'"
fi
if [ -n "$REMOTE_DB" ]; then
  CHECK_CMD="$CHECK_CMD --db '$REMOTE_DB'"
fi
CHECK_CMD="$CHECK_CMD --output-csv '$REMOTE_OUT'"
if [ -n "$DEEP_FLAG" ]; then
  CHECK_CMD="$CHECK_CMD $DEEP_FLAG"
fi
if [ -n "$LIMIT_VALUE" ]; then
  CHECK_CMD="$CHECK_CMD --limit '$LIMIT_VALUE'"
fi

if echo "$REMOTE_PRE" | grep -q "module load"; then
  REMOTE_PRE=". /etc/profile >/dev/null 2>&1 || true; . /etc/profile.d/modules.sh >/dev/null 2>&1 || true; $REMOTE_PRE"
fi

REMOTE_FULL_CMD="cd '$REMOTE_REPO' && $PYTHON_DETECT_CMD && ${REMOTE_PRE:+$REMOTE_PRE && }${CHECK_CMD}"
if [ "$DEBUG" -eq 1 ]; then
  echo "[DEBUG] Remote command:"
  echo "$REMOTE_FULL_CMD"
fi

echo "Running remote integrity check on $SSH_TARGET"
ssh "${SSH_OPTS[@]}" "$SSH_TARGET" bash -lc "$REMOTE_FULL_CMD"

echo "Remote integrity check completed; fetching $REMOTE_OUT to $LOCAL_DEST"
mkdir -p "$LOCAL_DEST"
scp "${SSH_OPTS[@]}" "$SSH_TARGET":"$REMOTE_OUT" "$LOCAL_DEST/"

LOCAL_FILE="$LOCAL_DEST/$(basename "$REMOTE_OUT")"
ROW_COUNT="unknown"
FILE_SIZE="unknown"

if [ -f "$LOCAL_FILE" ]; then
  ROW_COUNT=$(awk 'NR>1 {count++} END {print count+0}' "$LOCAL_FILE")
  FILE_SIZE=$(wc -c < "$LOCAL_FILE" | tr -d '[:space:]')
fi

echo "Fetch complete: $LOCAL_FILE"
echo "Summary: rows=$ROW_COUNT bytes=$FILE_SIZE"

exit 0
