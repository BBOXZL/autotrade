# MVP Foundation Implementation

This repository now contains a runnable local MVP foundation for the system described in `README.md` and `PRD.md`.

It is intentionally not a production trading bot yet. It supports HTTP-capable adapter boundaries for Discord notifications, AI parsing, and Binance USDT-M order submission, but the default local flow remains simulated unless real credentials and callers are configured.

## Current Scope

Implemented:

- SQLite `state_store` as the local source of truth.
- Channel-to-KOL routing with independent enable/disable, execution mode, and risk amount.
- Text signal parsing for simple KOL messages.
- Pure image signal normalization from a supplied image-analysis result.
- Text-image conflict rejection.
- `StandardSignal` persistence.
- Pre-trade risk checks with default SL, RR-template TP, quantity calculation, duplicate-position checks, max-position checks, and emergency-stop blocking.
- `TradeAction` generation before simulated execution.
- Simulated Binance USDT-M execution with order and active-position records.
- Management-message close flow with unique position matching.
- Emergency stop that closes active simulated positions and blocks new opens.
- Circuit-breaker records that block new opens through `risk_engine`, including admin approval of `REVIEW` signals, while allowing protective close and reduce actions.
- `.env` configuration loading from the current working directory, with real environment variables taking precedence and public status reporting that never returns secret values.
- Health checks for database, config, exchange adapter mode, Discord, AI, circuit breaker state, and emergency-stop state.
- Notification persistence with recursive secret redaction.
- Automatic rejection paths now persist redacted audit logs and notifications for message rejections, signal rejections, risk rejections, management-message rejections, and WebUI/manual operation rejections with structured reasons.
- KOL pause and resume operations emit redacted `KOL_PAUSED` and `KOL_RESUMED` notifications in addition to backend audit records.
- KOL enablement attempts against missing KOL configs return structured `KOL_CONFIG_NOT_FOUND` rejection responses and emit audit logs plus notifications instead of leaking backend lookup errors.
- Optional Discord webhook notification sink from `DISCORD_WEBHOOK_URL`, with payload redaction before persistence and delivery.
- Discord webhook notification delivery retries transient HTTP/network failures with configurable attempts and exponential backoff, while avoiding retries for permanent 4xx delivery errors.
- `.env` retry/backoff tuning for Binance signed requests, Discord webhook delivery, and Binance user-data stream reconnect backoff.
- Replay of stored raw messages with new replay IDs.
- Deterministic backtest simulation with fees, slippage, TP/SL trigger order, and no live trade state mutation.
- CLI file-based backtest for historical StandardSignal-like JSON arrays and exchange candle JSON grouped by symbol, with optional SQLite result persistence that does not create `TradeAction`, order, or position rows.
- KOL statistics for signals, executed actions, auto-executed actions, failed actions, active positions, notifications, Binance errors, and rejection rankings.
- Discord webhook payload adapter that normalizes message text, authors, channel IDs, and image attachments into the service chain.
- AI parser adapter boundary that normalizes provider output into image-analysis evidence without creating trade actions.
- Binance USDT-M adapter that builds signed testnet/production order requests from `TradeAction` only.
- Binance USDT-M lifecycle execution for entry orders plus TP/SL protective orders.
- Binance USDT-M close direction derived from the stored position side, including short closes with `BUY`.
- Binance USDT-M management execution for partial close, reduce position, add position, moving SL, moving TP, and canceling open entry orders.
- Management-message size parsing for explicit percentages, `half`/`quarter`, and `qty`/`quantity`/`size` values; partial close, reduce, and add actions reject missing or invalid sizes instead of guessing, and `MOVE_SL`/`MOVE_TP` reject missing prices instead of inferring one.
- Partial close and reduce actions submit reduce-only market orders and keep the local position active with the reduced quantity; add-position actions submit same-side market orders and increase the local position quantity.
- `TradeAction.details` persistence for structured management-action parameters such as moved SL/TP prices, requested size, remaining quantity, and resulting quantity.
- Unique Binance `newClientOrderId` values for the entry, TP, SL, and management child orders of a single `TradeAction`.
- Binance execution failures reject the signal/action path instead of marking the signal as executed, and emit audit plus redacted `BINANCE_ERROR` notifications.
- Binance signed requests retry transient HTTP/API failures and avoid retrying permanent 4xx trading errors.
- Binance execution engine can query exchange order status and update persisted order responses for basic reconciliation.
- Binance reconciliation records last reconciliation details on the `TradeAction` and updates active position quantity/average entry for `PARTIALLY_FILLED` order reports.
- Binance order reconciliation persists non-zero `realizedPnl` values into a local realized-PnL ledger for loss-based circuit-breaker metrics.
- Binance fill attribution can query `/fapi/v1/userTrades` for each Binance order tied to a local `TradeAction`, persist fill rows, record non-zero fill-level realized PnL, update `TradeAction.details.last_fill_attribution`, and audit the attribution result.
- Binance fill attribution has a reusable interval job wrapper that scans executed actions with persisted Binance orders, contains per-action failures, emits redacted `BINANCE_FILL_RECONCILIATION_FAILED` notifications for job failures, and relies on fill/PnL primary keys for idempotent repeated scans.
- Binance user-data stream support can create, renew, and close listen keys, build the user-data stream WebSocket URL, and expose a reusable keepalive supervisor that recreates the stream after keepalive failures.
- Binance `ORDER_TRADE_UPDATE` user-data stream events can be applied to local Binance orders, persist fill rows, record non-zero fill-level realized PnL, update `TradeAction.details.last_stream_fill_attribution`, audit attributed and unknown-order events, ignore unsupported events, and rely on fill/PnL primary keys for idempotent duplicate stream events.
- Binance user-data stream worker can connect to the listen-key WebSocket URL through a dependency-free websocket transport, consume JSON events, keep the listen key alive, reconnect with bounded backoff, close listen keys on shutdown/reconnect, redact stream secrets in state, and persist runtime observability in `system_state`.
- Health checks, `/api/ops/status`, and `/metrics` expose Binance user-data stream status, failures, processed events, and attributed events without exposing listen keys or Binance credentials.
- Binance user-data stream terminal failures persist a redacted `BINANCE_USER_DATA_STREAM_FAILED` audit log and notification so operators can see stream outages in the same alert surfaces as other Binance failures.
- Binance account-level position reconciliation can query `/fapi/v2/positionRisk`, close local active positions when Binance reports them flat, update local quantity/entry price from exchange snapshots, and audit query failures without mutating local state.
- Binance account-position reconciliation has a reusable interval job wrapper, emits redacted `ACCOUNT_POSITION_RECONCILIATION_FAILED` notifications when scheduled jobs fail, and has a one-shot CLI command for operator-triggered reconciliation.
- Account-position reconciliation can be triggered through the service/WebUI API with admin role checks, second confirmation, audit logs, and Discord notifications for drift or failure results.
- Account-position and Binance fill reconciliation attempts against unsupported execution engines now emit explicit rejected audit logs and notifications before returning WebUI/API errors.
- Emergency stop generates cancel-entry actions before market-closing active positions.
- Emergency stop counts failed cancel/close actions separately and escalates failures through `EMERGENCY_STOP_FAILURE` audit logs plus `EMERGENCY_STOP_FAILED` notifications.
- Emergency stop now treats active positions with missing KOL configuration as explicit cancel/close failures instead of silently skipping them.
- Emergency-stop recovery is an admin-only, second-confirmed operation that clears the stop flag and emits `EMERGENCY_STOP_CLEARED` audit logs plus notifications.
- Binance `exchangeInfo` symbol-rule sync plus optional rule injection for local quantity/price rounding and min-quantity/min-notional rejection before HTTP submission.
- Binance symbol-rule sync records freshness, exposes stale/missing health status, and has a reusable interval refresher for scheduled refresh jobs.
- WebUI JSON endpoints for positions, audit, stats, message ingestion, signal approval/rejection, manual position close, emergency stop, emergency-stop recovery, KOL enablement, Binance position/fill reconciliation, and audit deletion.
- Audit API output includes signals, trade actions, orders with exchange responses, active positions, notifications, audit logs, and circuit breakers.
- WebUI/API KOL configuration management for channel binding, execution mode, risk amount, default SL, RR template, confidence, and order-limit settings.
- WebUI threaded HTTP serving is covered by a real local-server smoke test; the SQLite state store allows cross-request-thread access with serialized store operations.
- Admin review flow for `REVIEW` mode signals.
- Admin approval/rejection of missing, non-review, or unconfigured `REVIEW` signal IDs returns explicit rejection results and emits audit logs plus notifications instead of leaking backend lookup errors or silently dropping rejection context.
- Admin manual rejection only mutates `PENDING_REVIEW` signals; attempts to reject executed or otherwise non-review signals return `SIGNAL_NOT_PENDING_REVIEW` with audit logs plus notifications and preserve the original signal status.
- Manual WebUI close-position flow that requires a KOL config, runs through `risk_engine`, creates `TradeAction: CLOSE_FULL`, enforces backend role checks, routes through the execution engine, and records rejected manual attempts with audit logs plus notifications.
- Manual WebUI cancel-orders flow that creates `TradeAction: CANCEL_ENTRY`, enforces backend role checks, runs through `risk_engine`, routes through the execution engine, and records rejected manual attempts with audit logs plus notifications.
- Manual WebUI close/cancel rejection handling returns explicit reasons for missing, inactive, unconfigured, or risk-rejected positions instead of leaking backend lookup errors.
- Audit-log deletion with second confirmation and a retained deletion audit record containing the reason, deletion scope, and deleted row count.
- SQLite backup, manifest generation, manifest verification, and restore helpers.
- Scheduled backup runner that creates and verifies manifest-backed SQLite backups on an interval, records skipped runs, and contains job failures for long-running operators.
- Rollback drill helper and CLI command that verify a manifest-backed backup before optional restore execution to a target database.
- HTTP client wrapper used by live-capable adapters.
- Binance USDT-M `submit_order()` path with injectable HTTP client and signed order requests.
- `BinanceExecutionEngine` that can replace the simulated engine and persist Binance responses.
- Discord webhook notification sender with recursive redaction.
- Discord webhook receiver and stdlib HTTP server at `/discord/webhook`.
- Discord REST polling client and CLI command for a long-running Discord channel listener without extra dependencies.
- Discord Gateway protocol session for HELLO/IDENTIFY/heartbeat ACK, MESSAGE_CREATE dispatch, reconnect, and resume.
- Dependency-free Discord Gateway websocket transport for `wss://gateway.discord.gg/?v=10&encoding=json&compress=zlib-stream`, including HTTP upgrade validation, JSON text-frame and zlib-stream binary receive handling, send, ping/pong, and close handling.
- Discord Gateway supervisor with bounded exponential reconnect backoff, failure containment, and token-redacted error summaries.
- Discord Gateway runtime observability persisted in `system_state`, including supervisor status, attempts, failures, heartbeat ACKs, processed messages, last sequence, and redacted errors.
- OpenAI-compatible AI parser with injectable HTTP client, normalized signal evidence, transient retry handling, and safe low-confidence failure output.
- AI provider prompt hardening that requests JSON-only chart extraction, explicitly forbids `TradeAction`/order/exchange output, and asks for schema-bound evidence notes before any `StandardSignal` creation.
- AI provider output schema validation with `schema_version=1` that rejects missing or invalid key fields before `StandardSignal` creation.
- AI provider schema migration from a supported `schema_version=2` provider shape into the internal `schema_version=1` image-analysis contract, dropping any provider-supplied trade-action intent.
- AI provider schema compatibility fixtures and `docs/AI_SCHEMA_POLICY.md` documenting supported, migrated, deprecated, and unsupported provider schema behavior.
- AI provider observability counters for requests, successes, failures, and last error, with optional health-check and Prometheus-compatible metric exposure.
- Circuit-breaker detector for account loss, KOL loss, consecutive losses, abnormal order frequency, AI confidence drop, conflict spikes, and Binance API error spikes.
- Runtime risk-metric collection from stored signals, trade actions, notifications, audit state, and realized PnL with current-UTC-day defaults plus optional rolling `metric_window_minutes`, plus service/WebUI evaluation paths that can trigger circuit breakers and block new opens.
- Persisted runtime risk settings for circuit-breaker thresholds and `metric_window_minutes`, stored in `system_state`, updated only by admin users with second confirmation, audited through `RUNTIME_RISK_SETTINGS_UPDATED`, and exposed through WebUI/API settings paths.
- Operational monitor snapshot for emergency-stop state, active circuit breakers, active positions, failed actions, Binance/reconciliation alerts, current runtime risk metrics, Discord Gateway state, Binance user-data stream state, and defensively redacted recent notifications.
- Prometheus-compatible `/metrics` export for external monitoring of safety state, circuit breakers, positions, action counts, alert counts, Discord Gateway state, Binance user-data stream state, AI provider health, runtime risk metrics, and persisted runtime risk settings without exposing notification payloads or secrets.
- CLI `backup` and `restore` commands.
- CLI `--execution-mode binance-testnet` to run the service with `BinanceExecutionEngine` when Binance keys are configured and `BINANCE_TESTNET=true`; the CLI rejects this mode when `BINANCE_TESTNET=false` to avoid running a testnet-named command against production endpoints.
- CLI `serve-discord-webhook`, `serve-discord-polling`, and `serve-discord-gateway` commands.
- CLI `reconcile-binance-positions` command for Binance testnet account-position reconciliation.
- CLI `reconcile-binance-fills` command for one action or all eligible Binance testnet trade actions.
- CLI `serve-binance-user-data-stream` command for the Binance testnet user-data stream fill worker.
- Backend role checks for sensitive admin operations.
- Functional stdlib WebUI/API console with KOL configuration, signal ingestion, review queue, positions/orders, manual controls, risk/circuit breakers, runtime risk settings and metrics, saved backtest results, Binance stream status, and operations status sections.
- Dockerfile, Docker Compose, Nginx reverse proxy sample, systemd units for the WebUI, Discord Gateway worker, and Binance user-data stream worker, `.env.example`, GitHub Actions CI, staged release workflow, and host-side release/rollback scripts.
- `docs/OPERATIONS_RUNBOOK.md` with health checks, `/api/ops/status`, `/metrics`, critical alert names, worker restart steps, Binance reconciliation catch-up, and backup/rollback drills.
- Prometheus alert rule sample at `deploy/prometheus/autotrade-alerts.yml` covering emergency stop, active circuit breakers, Discord Gateway failure, Binance user-data stream failure, reconciliation failures, Binance errors, and degraded AI provider status.
- Alertmanager receiver template at `deploy/alertmanager/autotrade-alertmanager.example.yml` for critical and warning Discord routes using environment-variable placeholders instead of committed webhook URLs.
- Unit tests for the high-risk MVP behavior.

Not implemented yet:

- Additional real-provider AI compatibility fixtures as new provider variants are connected.
- Production calibration of Binance and notification retry/backoff values after testnet soak runs.
- Rich browser frontend polish beyond the stdlib control console.
- Production calibration for the Binance user-data stream worker retry/backoff thresholds after live-like soak runs. The current implementation includes `.env`-configurable reconnect backoff, the in-process WebSocket consumer, listen-key lifecycle management, keepalive supervision, reconnect handling, status/metrics exposure, terminal failure notifications, a systemd unit, a runbook, and idempotent local application of `ORDER_TRADE_UPDATE` fill events, while scheduled `/fapi/v1/userTrades` attribution remains available as a polling fallback.
- Production deployment of environment-specific Alertmanager receiver secrets beyond the included placeholder template, Prometheus-compatible metrics, alert rules, staged release workflow, and host-side release/rollback scripts.

## Local Delivery Evidence

Last local verification snapshot: 2026-06-15, from Windows PowerShell in this workspace.

Verified locally:

- Full test suite: `python -B -m unittest discover -s tests -v` reports 212 tests and `OK`.
- Local `.env` loading: `python -B -m autotrade.cli --db data/autotrade.sqlite3 health` reads `.env`, reports configured secrets only, and does not print secret values.
- Binance credential check: with the current local `.env`, Binance production signed read-only `positionRisk` returns HTTP 200 and reports zero non-zero positions. No orders, listen keys, or automation workers were started for this check.
- Discord credential check: the current ROBAT/local `DISCORD_TOKEN` returns 401 Unauthorized from Discord `/users/@me`; replace or regenerate the Bot token before running Discord polling, Gateway ingestion, or notification-delivery gates.
- Plan tracking: no real unfinished implementation checkboxes remain; the remaining `- [ ]` text is instructional header text inside plan files.
- V1 scope: implemented surfaces stay focused on Binance USDT-M, one Binance account, one Discord channel per KOL, Discord notifications, and admin/readonly roles.
- Boundary posture: parser and AI adapters normalize evidence only; executable exchange operations stay behind `TradeAction`, `risk_engine`, service methods, and execution engines.
- Secret posture: `.env.example`, deploy templates, health output, metrics output, notifications, and dashboard snapshots use placeholders or redaction instead of committed secrets.
- Encoding posture: root Chinese product docs (`README.md`, `PRD.md`) are saved with UTF-8 BOM for local Windows readability.

External gates before production:

- Configure real Discord, Binance, and AI secrets outside the repository and re-run redaction checks against live configuration output. The current Binance key is production-scoped, so keep `BINANCE_TESTNET=false` for read-only production checks and do not use `--execution-mode binance-testnet` until a testnet key is configured.
- Replace or regenerate the Discord Bot token; the current ROBAT/local token is configured but fails Discord authentication with 401 Unauthorized.
- Verify real Discord notification delivery for open, close, rejection, circuit-breaker, emergency-stop, Binance-error, and reconciliation-failure events.
- Run Binance testnet order execution, user-data stream, fill attribution, account-position reconciliation, emergency-stop, and rollback drills with soak evidence.
- Calibrate Binance signed-request, Discord webhook, and Binance stream retry/backoff values after testnet or live-like soak runs.
- Deploy environment-specific Alertmanager receivers through the target host or environment secret mechanism, then validate alert delivery.
- Run a production-host backup, restore, and rollback drill before enabling live automation.

## Run Tests

```powershell
python -m unittest discover -s tests -v
```

## Run a Local Demo Message

```powershell
python -m autotrade.cli --db data/autotrade.sqlite3 demo-message --content "BTC long entry 100 sl 95 tp 110 5x"
```

Expected result shape:

```text
{'accepted': True, 'reject_reason': None, 'signal_id': 'sig_...', 'action_id': 'act_...', 'status': 'EXECUTED'}
```

To use the live-capable Binance testnet execution path, configure `BINANCE_API_KEY`, `BINANCE_API_SECRET`, and `BINANCE_TESTNET=true` in `.env`, then run:

```powershell
python -m autotrade.cli --execution-mode binance-testnet --db data/autotrade.sqlite3 demo-message --content "BTC long entry 100 sl 95 tp 110"
```

The Binance testnet service initialization calls `exchangeInfo` once to load local symbol filters. The adapter records the last successful symbol-rule sync time, and `HealthChecker` can report whether those rules are fresh, stale, or missing when an exchange adapter is available. `autotrade.ops.BinanceSymbolRuleRefresher` provides the reusable interval gate for long-running scheduled refresh loops.

If `BINANCE_TESTNET=false`, the CLI rejects `--execution-mode binance-testnet` before creating the Binance adapter. Use production credentials only for explicit read-only verification until production evidence and operator approval are complete.

Production retry/backoff tuning is read from `.env` through `AppConfig`:

```powershell
BINANCE_MAX_ATTEMPTS=1
BINANCE_BACKOFF_SECONDS=0
DISCORD_WEBHOOK_MAX_ATTEMPTS=1
DISCORD_WEBHOOK_BACKOFF_SECONDS=0
BINANCE_STREAM_INITIAL_BACKOFF_SECONDS=1
BINANCE_STREAM_MAX_BACKOFF_SECONDS=60
```

These values are non-secret and are not printed in health output as credentials.

To reconcile local active positions against the Binance testnet account snapshot, run:

```powershell
python -m autotrade.cli --execution-mode binance-testnet --db data/autotrade.sqlite3 reconcile-binance-positions
```

This uses Binance `/fapi/v2/positionRisk` through the execution engine. It closes local positions that Binance reports as flat, updates local quantity and entry price drift, and audits query failures without changing local positions. `autotrade.ops.BinanceAccountPositionReconciler` provides the reusable interval gate for long-running scheduled reconciliation loops.

To reconcile Binance user-trade fills for all eligible executed actions, run:

```powershell
python -m autotrade.cli --execution-mode binance-testnet --db data/autotrade.sqlite3 reconcile-binance-fills
```

To reconcile a single action, pass `--action-id`:

```powershell
python -m autotrade.cli --execution-mode binance-testnet --db data/autotrade.sqlite3 reconcile-binance-fills --action-id act_example
```

This uses Binance `/fapi/v1/userTrades` through the execution engine. `autotrade.ops.BinanceActionFillReconciler` provides the reusable interval gate for long-running scheduled fill attribution. Repeated runs are expected; local fill IDs and realized-PnL IDs keep persisted attribution idempotent.

For Binance user-data stream integration, `BinanceUSDTMAdapter` can create/renew/close listen keys and build the `/private/ws/<listenKey>` stream URL. `autotrade.ops.BinanceUserDataStreamSupervisor` provides the reusable keepalive gate, `autotrade.ops.BinanceUserDataStreamWorker` owns the WebSocket receive loop and reconnect handling, and `BinanceExecutionEngine.apply_user_data_stream_event()` applies `ORDER_TRADE_UPDATE` events to local orders and persists fills/PnL idempotently.

To run the testnet user-data stream worker, configure Binance credentials and run:

```powershell
python -m autotrade.cli --execution-mode binance-testnet --db data/autotrade.sqlite3 serve-binance-user-data-stream
```

The worker records runtime state for `/health`, `/api/ops/status`, and `/metrics`. `deploy/systemd/autotrade-binance-user-data-stream.service` supervises the long-running worker, and `docs/OPERATIONS_RUNBOOK.md` documents restart, alert, reconciliation catch-up, and rollback checks.

## Health and Redacted Config

```powershell
python -m autotrade.cli --db data/autotrade.sqlite3 health
```

The health output only reports whether secrets are configured. It must not print API keys, secrets, Discord tokens, or AI keys.

## Replay, Stats, and Backtest

```powershell
python -m autotrade.cli --db data/autotrade.sqlite3 stats --kol-id demo-kol
python -m autotrade.cli --db data/autotrade.sqlite3 replay --channel-id demo-channel
python -m autotrade.cli --db data/autotrade.sqlite3 backtest-demo
python -m autotrade.cli --db data/autotrade.sqlite3 backtest-file --signals data/signals.json --candles data/candles.json
python -m autotrade.cli --db data/autotrade.sqlite3 backtest-file --signals data/signals.json --candles data/candles.json --save-result --name "kol-alpha June replay"
```

`backtest-file` expects `--signals` to contain a JSON array of `StandardSignal`-like objects with `signal_id`, `symbol`, `side`, `entry_prices`, `stop_loss`, and `take_profits`. `--candles` must contain a JSON object keyed by symbol, where each value is a list of candles with `open`, `high`, `low`, and `close`. The command only reads files and emits a deterministic result; it does not create `TradeAction`, order, or position rows. Passing `--save-result` stores the run summary and full result payload in SQLite for WebUI/API review.

## Backup and Restore

```powershell
python -m autotrade.cli --db data/autotrade.sqlite3 backup --output backups/autotrade.sqlite3
python -m autotrade.cli verify-backup --input backups/autotrade.sqlite3
python -m autotrade.cli rollback-drill --input backups/autotrade.sqlite3 --target data/rollback-drill.sqlite3
python -m autotrade.cli rollback-drill --input backups/autotrade.sqlite3 --target data/rollback-drill.sqlite3 --execute
python -m autotrade.cli --db data/restored.sqlite3 restore --input backups/autotrade.sqlite3
```

`backup` writes the SQLite backup and a sidecar `.manifest.json` containing SHA256, file size, creation time, source path, and table counts. `verify-backup` checks the manifest, hash, size, SQLite readability, and table counts before restore or rollback drills.
`rollback-drill` defaults to dry-run verification and only writes the target database when `--execute` is supplied.

## Adapter Boundaries

- `autotrade.adapters.discord.DiscordWebhookAdapter` accepts Discord-like payloads and calls `CopyTradeService`.
- `autotrade.adapters.ai.DeterministicAIParser` normalizes AI/vision provider results into the parser evidence shape. It does not generate `TradeAction`.
- `autotrade.adapters.ai.OpenAICompatibleAIParser` calls an OpenAI-compatible HTTP endpoint and normalizes the response into image-analysis evidence.
- `OpenAICompatibleAIParser` validates provider JSON before normalization and exposes `provider_health()` metrics for runtime health surfaces.
- `autotrade.adapters.binance.BinanceUSDTMAdapter` builds signed Binance USDT-M requests from `TradeAction` objects and can submit them through an injectable HTTP client.
- `autotrade.notifier.DiscordWebhookNotifier` sends redacted Discord webhook notifications.
- `autotrade.monitoring.CircuitBreakerDetector` evaluates metrics and records active circuit breakers.

## Admin Controls

Implemented backend/WebUI API paths:

- `POST /api/message`
- `POST /api/signals/approve`
- `POST /api/signals/reject`
- `POST /api/positions/close`
- `POST /api/positions/cancel-orders`
- `POST /api/audit/delete`
- `POST /api/emergency-stop`
- `POST /api/emergency-stop/resume`
- `POST /api/kol/enabled`
- `GET /api/kol/configs`
- `POST /api/kol/config`
- `GET /api/backtests`
- `POST /api/risk/evaluate`
- `GET /api/risk/settings`
- `POST /api/risk/settings`
- `POST /api/reconcile/binance-positions`
- `POST /api/reconcile/binance-fills`
- `GET /api/ops/status`
- `GET /metrics`

All sensitive paths require `X-Role: ADMIN`, service-level permission checks, and explicit second confirmation (`confirmed: true`) for state-changing operations. The WebUI `/api/message` endpoint is a manual/admin signal-injection path; live Discord webhook, polling, and Gateway ingestion continue through the Discord adapter/service chain instead of this admin API.

## Run the Minimal WebUI

```powershell
python -m autotrade.cli --db data/autotrade.sqlite3 serve --host 127.0.0.1 --port 8765
```

Open:

```text
http://127.0.0.1:8765/
```

Health endpoint:

```text
http://127.0.0.1:8765/health
```

Prometheus-compatible metrics endpoint:

```text
http://127.0.0.1:8765/metrics
```

Admin-only API calls must send:

```text
X-Role: ADMIN
```

Read-only users cannot trigger sensitive operations through the backend API.

The homepage is a functional stdlib control console with panels for KOL configuration, signal ingestion, review queue, positions/orders, manual controls, risk/circuit breakers, saved backtest results, and operations status. It is still intentionally utilitarian rather than a polished SPA.

## Run the Discord Webhook Receiver

```powershell
python -m autotrade.cli --db data/autotrade.sqlite3 serve-discord-webhook --host 127.0.0.1 --port 8770
```

Endpoint:

```text
POST http://127.0.0.1:8770/discord/webhook
```

## Run the Discord REST Polling Listener

Configure `DISCORD_TOKEN` in `.env`, then run:

```powershell
python -m autotrade.cli --db data/autotrade.sqlite3 serve-discord-polling --channel-id demo-channel --interval 5 --limit 50
```

The polling listener calls Discord's channel messages REST API, tracks the latest message ID per channel during the process lifetime, and feeds each new message through the same `DiscordWebhookAdapter` and `CopyTradeService` chain as webhook ingestion. It does not print the token, and startup fails clearly when `DISCORD_TOKEN` is missing.

## Run the Discord Gateway Session

The gateway path supports Discord `HELLO`, `IDENTIFY`, heartbeat ACKs, `MESSAGE_CREATE`, reconnect, resume, and a dependency-free websocket transport for JSON gateway frames:

```powershell
python -m autotrade.cli --db data/autotrade.sqlite3 serve-discord-gateway
```

`DISCORD_TOKEN` is required. The transport does not print or persist the token. The gateway supervisor retries reconnects with bounded backoff and redacted error summaries. It also persists runtime status under `system_state` for `/health`, `/api/ops/status`, and `/metrics`, including attempts, failures, heartbeat ACKs, processed messages, and last sequence. `deploy/systemd/autotrade-discord-gateway.service` supervises the long-running listener, and `docs/OPERATIONS_RUNBOOK.md` documents restart and dashboard checks.

## Module Boundaries

- `signal_parser` only returns `StandardSignal` or rejection reasons. It never talks to an exchange.
- `risk_engine` is required before any executable `TradeAction`.
- `execution_engine` only accepts `TradeAction` objects and can run simulated or Binance USDT-M execution.
- Binance lifecycle requests persist every exchange response through `state_store.save_order()`.
- Execution failures are surfaced back to the service layer so signals are not marked executed unless the trade action executed.
- `webui` cannot directly operate on an exchange. It calls service methods that enforce role checks, audit, risk, and action generation.
- `state_store` stores raw messages, signals, actions, orders, positions, audit logs, notifications, and system state.

## Next Implementation Phases

1. Harden live-account PnL attribution, daily metric windows, and consecutive-loss definitions against real Binance account/user-data streams.
2. Add additional real-provider AI schema fixtures as new provider variants are connected.
3. Add externally managed Alertmanager receivers and richer operator visibility.
4. Build a richer browser frontend while preserving the current backend permission and service boundaries.
5. Expand reporting around historical Discord exports and exchange K-line backtests.
6. Add environment-specific monitoring receiver secret deployment beyond the included Prometheus-compatible metrics, alert rules, Alertmanager template, staged release workflow, host release/rollback scripts, and runbook checks.
