#!/usr/bin/env bash
# Launch a local Datasette instance for browsing the catalogue database.

set -euo pipefail

usage() {
  cat <<EOF
Usage: $0 [--db PATH] [--host HOST] [--port PORT]

Options:
  --db PATH     SQLite database to open (default: data/file_catalogue.db)
  --host HOST   Bind host (default: 127.0.0.1)
  --port PORT   Bind port (default: 8001)
  -h, --help    Show this help
EOF
}

DB_PATH="data/file_catalogue.db"
HOST="127.0.0.1"
PORT="8001"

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

if ! command -v datasette >/dev/null 2>&1; then
  echo "datasette is not installed in the current environment." >&2
  echo "Install dependencies with: pip install -r requirements.txt" >&2
  exit 1
fi

if [ ! -f "$DB_PATH" ]; then
  echo "SQLite database not found: $DB_PATH" >&2
  echo "Create or import a catalogue first, or pass --db /path/to/file_catalogue.db" >&2
  exit 1
fi

echo "Starting Datasette for: $DB_PATH"
echo "Open: http://${HOST}:${PORT}/"

exec datasette "$DB_PATH" \
  --host "$HOST" \
  --port "$PORT" \
  --setting default_page_size 50 \
  --setting max_returned_rows 1000
