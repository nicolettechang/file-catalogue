#!/usr/bin/env bash
# Launch the lightweight tree browser for the local SQLite catalogue.

set -euo pipefail

DB_PATH="data/file_catalogue.db"
HOST="127.0.0.1"
PORT="8003"

usage() {
  cat <<EOF
Usage: $0 [--db PATH] [--host HOST] [--port PORT]

Options:
  --db PATH     SQLite database to open (default: data/file_catalogue.db)
  --host HOST   Bind host (default: 127.0.0.1)
  --port PORT   Bind port (default: 8003)
  -h, --help    Show this help
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --db)
      DB_PATH="$2"
      shift 2
      ;;
    --host)
      HOST="$2"
      shift 2
      ;;
    --port)
      PORT="$2"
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

case "$DB_PATH" in
  "~/"*)
    DB_PATH="${HOME}/${DB_PATH#~/}"
    ;;
esac

if [ ! -f "$DB_PATH" ]; then
  echo "SQLite database not found: $DB_PATH" >&2
  exit 1
fi

exec python3 scripts/tree_browser.py --db "$DB_PATH" --host "$HOST" --port "$PORT"
