# Operations Runbook

This runbook covers the V1 local/server deployment shape for the autotrade service, Discord Gateway worker, and Binance user-data stream worker. It assumes the application is installed at `/opt/autotrade`, secrets live only in `/opt/autotrade/.env`, and the WebUI listens on `127.0.0.1:8765` behind Nginx.

## Services

Install and enable the units in `deploy/systemd/`:

```bash
sudo cp deploy/systemd/autotrade*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now autotrade
sudo systemctl enable --now autotrade-discord-gateway
sudo systemctl enable --now autotrade-binance-user-data-stream
```

Expected long-running processes:

- `autotrade.service`: WebUI and API.
- `autotrade-discord-gateway.service`: Discord realtime ingestion through `serve-discord-gateway`.
- `autotrade-binance-user-data-stream.service`: Binance fill and PnL attribution through `serve-binance-user-data-stream`.

## Health Checks

Check the service after deploy, restart, credential rotation, and incident recovery:

```bash
curl -fsS http://127.0.0.1:8765/health
curl -fsS -H 'X-Role: READONLY' http://127.0.0.1:8765/api/ops/status
curl -fsS http://127.0.0.1:8765/metrics
```

Required signals:

- `/health` reports database, config, Discord, AI, exchange, symbol rules, emergency stop, and Binance stream state.
- `/api/ops/status` includes `discord_gateway`, `binance_user_data_stream`, recent redacted notifications, active positions, failed actions, and runtime risk metrics.
- `/metrics` exposes Prometheus-compatible counters and gauges without secrets.

## Alerts

Route these events and metrics to the operator alert channel:

- `BINANCE_USER_DATA_STREAM_FAILED`: user-data stream exhausted reconnects or hit a terminal worker failure.
- `EMERGENCY_STOP_FAILED`: emergency stop could not cancel or close one or more positions.
- `BINANCE_ERROR`: Binance returned an execution or reconciliation error.
- `autotrade_binance_user_data_stream_failures`: alert when greater than zero for a fresh worker window.
- `autotrade_binance_user_data_stream_status{status="failed"}`: page immediately.
- Discord Gateway health: alert when `/api/ops/status` shows `discord_gateway.status` is `failed` or messages stop advancing during market hours.

Notification payloads and dashboard snapshots must remain redacted. Do not paste API keys, Binance secrets, Discord tokens, listen keys, or AI keys into incident notes.

### Prometheus And Alertmanager

Load the sample rules from `deploy/prometheus/autotrade-alerts.yml` into the Prometheus server that scrapes `http://127.0.0.1:8765/metrics`. Validate the file before reload:

```bash
promtool check rules deploy/prometheus/autotrade-alerts.yml
sudo systemctl reload prometheus
```

Alertmanager routing is environment-specific. Route at least `severity=critical` alerts to the primary operator channel and `severity=warning` alerts to the regular operations channel. Keep Alertmanager receiver configuration outside this repository when it contains webhook URLs or credentials.

Use `deploy/alertmanager/autotrade-alertmanager.example.yml` as the receiver template for Discord-backed V1 operations. It routes critical alerts to `autotrade-critical-discord` and warnings to `autotrade-warning-discord` with placeholder environment variables only. Validate any rendered production file before reload:

```bash
amtool check-config deploy/alertmanager/autotrade-alertmanager.example.yml
sudo systemctl reload alertmanager
```

Set `DISCORD_CRITICAL_WEBHOOK_URL` and `DISCORD_WARNING_WEBHOOK_URL` through the host's secret mechanism or Alertmanager deployment environment. Do not commit rendered webhook URLs.

## Restart Steps

Use restarts for transient network failures after checking health and logs:

```bash
sudo systemctl restart autotrade-discord-gateway
sudo systemctl restart autotrade-binance-user-data-stream
sudo systemctl restart autotrade
```

Then re-check:

```bash
systemctl status autotrade-discord-gateway --no-pager
systemctl status autotrade-binance-user-data-stream --no-pager
curl -fsS -H 'X-Role: READONLY' http://127.0.0.1:8765/api/ops/status
```

If the Binance stream was down in testnet mode, first confirm the target `.env` has `BINANCE_TESTNET=true`, then run a fill reconciliation catch-up:

```bash
python -m autotrade.cli --execution-mode binance-testnet --db data/autotrade.sqlite3 reconcile-binance-fills
python -m autotrade.cli --execution-mode binance-testnet --db data/autotrade.sqlite3 reconcile-binance-positions
```

## Admin API Confirmation

State-changing WebUI/API calls require both `X-Role: ADMIN` and an explicit JSON `confirmed: true` field. Calls that omit confirmation must fail with `SECOND_CONFIRMATION_REQUIRED`; do not rely on default confirmation for emergency stop, emergency-stop recovery, KOL enablement changes, signal approval/rejection, manual close/cancel, reconciliation, audit deletion, or runtime risk setting updates.

## Emergency Stop Recovery

Only clear emergency stop after the cause is understood, active positions and orders are reconciled, and the operator has confirmed automation can resume. Recovery is an admin-only API operation with second confirmation:

```bash
curl -fsS -X POST -H 'Content-Type: application/json' -H 'X-Role: ADMIN' \
  --data '{"reason":"post-incident recovery","confirmed":true}' \
  http://127.0.0.1:8765/api/emergency-stop/resume
```

The response must report `EMERGENCY_STOP_CLEARED`, and `/api/ops/status`, `/health`, and `/metrics` should show emergency stop as cleared. The recovery event is retained in audit logs and notifications as `EMERGENCY_STOP_CLEARED`.

## Backup And Rollback

Create and verify a backup before production deploys, schema-risk changes, and rollback drills:

```bash
python -m autotrade.cli --db data/autotrade.sqlite3 backup --output backups/autotrade.sqlite3
python -m autotrade.cli verify-backup --input backups/autotrade.sqlite3
python -m autotrade.cli rollback-drill --input backups/autotrade.sqlite3 --target data/rollback-drill.sqlite3
```

Only execute a restore after stopping workers and confirming the target database path:

```bash
sudo systemctl stop autotrade-binance-user-data-stream autotrade-discord-gateway autotrade
python -m autotrade.cli rollback-drill --input backups/autotrade.sqlite3 --target data/autotrade.sqlite3 --execute
sudo systemctl start autotrade autotrade-discord-gateway autotrade-binance-user-data-stream
```

After rollback, run `/health`, `/api/ops/status`, `/metrics`, `reconcile-binance-positions`, and `reconcile-binance-fills`.

## Production Go/No-Go Gate

Production is **NO-GO** until every item below has current evidence from the target environment. Do not treat local unit tests or simulated execution as a substitute for these gates.

Record the evidence in `docs/PRODUCTION_EVIDENCE_TEMPLATE.md` or an environment-specific copy stored with the release artifacts. Keep live secrets out of the evidence record.

- Secrets: real Discord, Binance, AI, and Alertmanager receiver secrets are configured outside the repository, and `/health`, `/api/ops/status`, `/metrics`, notifications, and dashboard snapshots remain redacted.
- Discord notification delivery: open, close, rejection, circuit-breaker, emergency-stop, Binance-error, and reconciliation-failure notifications reach the intended Discord operator channel.
- Binance testnet soak: order execution, TP/SL placement, user-data stream attribution, scheduled fill attribution, account-position reconciliation, emergency stop, and restart recovery have passed a live-like Binance testnet soak.
- Alertmanager receiver: rendered production Alertmanager config passes validation and delivers both critical and warning alerts to the expected Discord receiver channels.
- Retry/backoff: Binance signed-request, Discord webhook, and Binance user-data stream retry/backoff values have been calibrated from soak evidence and written into the target `.env`.
- Rollback: a production-host rollback drill has created a fresh backup, verified the manifest, performed a dry-run rollback check, and documented the exact backup path for emergency restore.
- Approval: an operator has reviewed the evidence, confirmed no active circuit breakers or emergency stop state, and explicitly approved live automation.

If any item is missing, stale, or ambiguous, keep the release in NO-GO and continue operating in testnet or simulated mode.

## Staged Release

Use `.github/workflows/release.yml` for staged release checks. The workflow is manually triggered with `workflow_dispatch` and a `target_environment` of `testnet` or `production`.

Release order:

1. Run tests and Prometheus rule validation.
2. Deploy to testnet.
3. Verify testnet health with `curl -fsS http://127.0.0.1:8765/health`, `/api/ops/status`, and `/metrics`.
4. For production, require GitHub environment manual approval before the `production` job runs.
5. Before production restart, create a fresh backup and run `rollback-drill`.
6. On the target host, run the host-side release script from the unpacked repository:

```bash
APP_DIR=/opt/autotrade deploy/scripts/release-host.sh autotrade-release.tgz
sudo systemctl restart autotrade
sudo systemctl restart autotrade-discord-gateway
sudo systemctl restart autotrade-binance-user-data-stream
curl -fsS http://127.0.0.1:8765/health
```

Production rollback uses the same manifest-backed restore process in the Backup And Rollback section. The host helper wraps the required stop, verified restore, restart, and health-check sequence:

```bash
APP_DIR=/opt/autotrade deploy/scripts/rollback-host.sh backups/autotrade-YYYYMMDDTHHMMSSZ.sqlite3
```

Do not store production host keys, webhook URLs, or exchange credentials in the workflow file; use the GitHub `testnet` and `production` environment secret stores or an approved self-hosted runner.
