#!/usr/bin/env bash
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/autotrade}"
BACKUP_PATH="${1:-${BACKUP_PATH:-}}"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8765/health}"
DB_PATH="$APP_DIR/data/autotrade.sqlite3"

if [[ -z "$BACKUP_PATH" ]]; then
  echo "usage: deploy/scripts/rollback-host.sh <backup.sqlite3>" >&2
  exit 2
fi

if [[ ! -f "$BACKUP_PATH" ]]; then
  echo "backup not found: $BACKUP_PATH" >&2
  exit 2
fi

systemctl stop autotrade-binance-user-data-stream autotrade-discord-gateway autotrade

python -m autotrade.cli rollback-drill --input "$BACKUP_PATH" --target "$DB_PATH" --execute

systemctl start autotrade autotrade-discord-gateway autotrade-binance-user-data-stream

curl -fsS "$HEALTH_URL"
