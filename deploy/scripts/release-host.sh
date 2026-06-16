#!/usr/bin/env bash
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/autotrade}"
ARTIFACT="${1:-${RELEASE_ARTIFACT:-autotrade-release.tgz}}"
BACKUP_DIR="${BACKUP_DIR:-$APP_DIR/backups}"
DB_PATH="$APP_DIR/data/autotrade.sqlite3"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8765/health}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_PATH="$BACKUP_DIR/autotrade-$STAMP.sqlite3"

if [[ ! -f "$ARTIFACT" ]]; then
  echo "release artifact not found: $ARTIFACT" >&2
  exit 2
fi

mkdir -p "$APP_DIR" "$APP_DIR/data" "$BACKUP_DIR"

if [[ -f "$DB_PATH" ]]; then
  python -m autotrade.cli --db "$APP_DIR/data/autotrade.sqlite3" backup --output "$BACKUP_PATH"
  python -m autotrade.cli verify-backup --input "$BACKUP_PATH"
  python -m autotrade.cli rollback-drill --input "$BACKUP_PATH" --target "$APP_DIR/data/rollback-drill.sqlite3"
fi

tar -xzf "$ARTIFACT" -C "$APP_DIR"

systemctl restart autotrade
systemctl restart autotrade-discord-gateway
systemctl restart autotrade-binance-user-data-stream

curl -fsS "$HEALTH_URL"
