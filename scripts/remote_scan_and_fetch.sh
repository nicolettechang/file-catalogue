#!/usr/bin/env bash
# Remote scan + fetch wrapper
#
# Runs `scripts/scan_remote_files.py` on a remote host (assumes repo is present there),
# then copies the produced CSV snapshot back to the local machine.
# Uses system `ssh` and `scp` so no extra Python deps are required.

set -euo pipefail

usage() {
  cat <<EOF
Usage: $0 -t user@host [-p /path/to/remote/repo] [-R roots] [-e excludes] [-o remote_output] [-l local_dest] [-i identity_file] [-m module_name] [-c precommand] [-P python_bin] [--follow] [--detach] [--remote-log PATH]

Options:
  -t user@host        SSH target (required)
  -p /remote/repo     Path to repository on remote host (required)
  -R roots             Comma-separated roots to pass to scanner (overrides remote config)
  -e excludes          Comma-separated paths to exclude
  -o remote_output     Remote output path for CSV (default /tmp/scan_<ts>.csv)
  -l local_dest        Local directory to store fetched CSV (default data/)
  -i identity_file     SSH identity file to use with -i
  -m module_name       Module name to load on the remote before running (e.g. python/3.9)
  -c precommand        Arbitrary command to run before the scanner (takes precedence over -m)
  -P python_bin        Remote Python executable to use (default: auto-detect python3/python)
  --follow             Pass --follow-symlinks to scanner
  --detach             Start the remote scan in the background and return immediately
  --remote-log PATH    Remote log path for detached mode (default /tmp/scan_<ts>.log)
  -h                   Show this help
EOF
  exit 1
}

if [ "$#" -eq 0 ]; then
  usage
fi

SSH_ID=""
SSH_TARGET=""
REMOTE_REPO=""
ROOTS=""
EXCLUDES=""
REMOTE_OUT=""
REMOTE_LOG=""
LOCAL_DEST="data"
FOLLOW_FLAG=""
MODULE_NAME=""
PRE_CMD=""
REMOTE_PYTHON=""
DETACH_MODE=0
DEBUG=0

# generate timestamp and prepare logging early so initial messages are captured
TS=$(date -u +%Y%m%dT%H%M%SZ)
LOG_DIR="logs"
mkdir -p "$LOG_DIR"
LOGFILE="$LOG_DIR/remote_scan_${TS}.log"
# tee all subsequent output to logfile so runs (including ssh/scp output) are persisted
exec > >(tee -a "$LOGFILE") 2>&1

if [ -z "$REMOTE_OUT" ]; then
  REMOTE_OUT="/tmp/scan_${TS}.csv"
fi
if [ -z "$REMOTE_LOG" ]; then
  REMOTE_LOG="/tmp/scan_${TS}.log"
fi

while [ "$#" -gt 0 ]; do
  case "$1" in
    -t) SSH_TARGET="$2"; shift 2;;
    -p) REMOTE_REPO="$2"; shift 2;;
    -R) ROOTS="$2"; shift 2;;
    -e) EXCLUDES="$2"; shift 2;;
    -o) REMOTE_OUT="$2"; shift 2;;
    -l) LOCAL_DEST="$2"; shift 2;;
    -i) SSH_ID="$2"; shift 2;;
    -m) MODULE_NAME="$2"; shift 2;;
    -c) PRE_CMD="$2"; shift 2;;
    -P) REMOTE_PYTHON="$2"; shift 2;;
    --remote-log) REMOTE_LOG="$2"; shift 2;;
    -D|--debug) DEBUG=1; shift 1;;
    --follow) FOLLOW_FLAG="--follow-symlinks"; shift 1;;
    --detach) DETACH_MODE=1; shift 1;;
    -h) usage;;
    --) shift; break;;
    *) echo "Unknown arg: $1" >&2; usage;;
  esac
done

if [ -z "$SSH_TARGET" ]; then
  echo "Missing required arguments." >&2
  usage
fi

# If REMOTE_REPO was not provided, try to read a default from local config/example_paths.env
echo "Reading remote repo path from config/example_paths.env if not provided via -p..."
if [ -z "$REMOTE_REPO" ]; then
  if [ -f "config/example_paths.env" ]; then
    # shellcheck disable=SC1090
    . config/example_paths.env
    if [ -n "${REPO_DIR-}" ]; then
      REMOTE_REPO="$REPO_DIR"
    fi
  fi
fi
echo "Using remote repo path: $REMOTE_REPO"
# final check
if [ -z "$REMOTE_REPO" ]; then
  echo "Missing remote repo path: pass -p or set REPO_DIR in config/example_paths.env." >&2
  usage
fi

SSH_OPTS=( -o BatchMode=yes -o StrictHostKeyChecking=accept-new )
if [ -n "$SSH_ID" ]; then
  SSH_OPTS+=( -i "$SSH_ID" )
fi

# prepare remote pre-command: use explicit PRE_CMD if provided, else module load if given
REMOTE_PRE=""
if [ -n "$PRE_CMD" ]; then
  REMOTE_PRE="$PRE_CMD"
elif [ -n "$MODULE_NAME" ]; then
  REMOTE_PRE="module load $MODULE_NAME"
else
  # prefer MODULES from config/example_paths.env, then fall back to example_remote_modules.env
  MODULES_FROM_CONFIG=""
  if [ -f "config/example_paths.env" ]; then
    # shellcheck disable=SC1090
    . config/example_paths.env
    MODULES_FROM_CONFIG="${MODULES-}"
  fi
  if [ -n "$MODULES_FROM_CONFIG" ]; then
    REMOTE_PRE=""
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
      # split MODULES on spaces and build module load commands
      REMOTE_PRE=""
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

echo "Running remote scan on $SSH_TARGET (remote repo: $REMOTE_REPO)"

# choose a usable Python executable on the remote side
if [ -n "$REMOTE_PYTHON" ]; then
  PYTHON_DETECT_CMD="REMOTE_PYTHON='$REMOTE_PYTHON'"
else
  PYTHON_DETECT_CMD="if command -v python3 >/dev/null 2>&1; then REMOTE_PYTHON=python3; elif command -v python >/dev/null 2>&1; then REMOTE_PYTHON=python; else echo 'No python executable found on remote host.' >&2; exit 127; fi"
fi

# Build scanner command with full paths so it still works even if the remote
# shell does not start where we expect.
SCAN_CMD="\$REMOTE_PYTHON '$REMOTE_REPO/scripts/scan_remote_files.py' --output '$REMOTE_OUT' --config '$REMOTE_REPO/config/example_paths.env'"
if [ -n "$ROOTS" ]; then
  SCAN_CMD="$SCAN_CMD --roots '$ROOTS'"
fi
if [ -n "$EXCLUDES" ]; then
  SCAN_CMD="$SCAN_CMD --excludes '$EXCLUDES'"
fi
if [ -n "$FOLLOW_FLAG" ]; then
  SCAN_CMD="$SCAN_CMD $FOLLOW_FLAG"
fi

# run remote scan
# Use bash -lc on remote. If REMOTE_PRE contains `module load` attempts to source
# common profile scripts so the `module` command is available in non-login shells.
if echo "$REMOTE_PRE" | grep -q "module load"; then
  # try common locations to initialize environment-modules
  REMOTE_PRE=". /etc/profile >/dev/null 2>&1 || true; . /etc/profile.d/modules.sh >/dev/null 2>&1 || true; $REMOTE_PRE"
fi
REMOTE_FULL_CMD="cd '$REMOTE_REPO' && $PYTHON_DETECT_CMD && ${REMOTE_PRE:+$REMOTE_PRE && }${SCAN_CMD}"
if [ "$DEBUG" -eq 1 ]; then
  echo "[DEBUG] Remote command:" >&2
  echo "$REMOTE_FULL_CMD" >&2
fi

if [ "$DETACH_MODE" -eq 1 ]; then
  REMOTE_DETACH_CMD="nohup bash -lc \"$REMOTE_FULL_CMD\" > '$REMOTE_LOG' 2>&1 < /dev/null & echo \$!"
  if [ "$DEBUG" -eq 1 ]; then
    echo "[DEBUG] Remote detached launcher:" >&2
    echo "$REMOTE_DETACH_CMD" >&2
  fi
  REMOTE_PID=$(ssh "${SSH_OPTS[@]}" "$SSH_TARGET" bash -lc "$REMOTE_DETACH_CMD")
  echo "Detached remote scan started on $SSH_TARGET"
  echo "Remote PID: ${REMOTE_PID:-unknown}"
  echo "Remote output: $REMOTE_OUT"
  echo "Remote log: $REMOTE_LOG"
  echo "When it finishes, fetch manually with:"
  echo "scp ${SSH_TARGET}:$REMOTE_OUT $LOCAL_DEST/"
  echo "You can tail the remote log with:"
  echo "ssh ${SSH_TARGET} \"tail -f '$REMOTE_LOG'\""
  exit 0
fi

ssh "${SSH_OPTS[@]}" "$SSH_TARGET" bash -lc "$REMOTE_FULL_CMD"

echo "Remote scan completed; fetching $REMOTE_OUT to $LOCAL_DEST"
mkdir -p "$LOCAL_DEST"
scp "${SSH_OPTS[@]}" "$SSH_TARGET":"$REMOTE_OUT" "$LOCAL_DEST/"

LOCAL_FILE="$LOCAL_DEST/$(basename "$REMOTE_OUT")"
ROW_COUNT="unknown"
FILE_SIZE="unknown"

if [ -f "$LOCAL_FILE" ]; then
  ROW_COUNT=$(awk 'NR>1 {count++} END {print count+0}' "$LOCAL_FILE")
  if command -v wc >/dev/null 2>&1; then
    FILE_SIZE=$(wc -c < "$LOCAL_FILE" | tr -d '[:space:]')
  fi
fi

echo "Fetch complete: $LOCAL_FILE"
echo "Summary: rows=$ROW_COUNT bytes=$FILE_SIZE"

exit 0
