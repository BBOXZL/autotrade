# Shiyan Copytrade Binance Engine, Discord Webhook, and Dashboard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace hardwired simulated execution with injectable execution engines, add a Binance testnet execution engine, expose a Discord webhook receiver, and make the WebUI home page operationally useful.

**Architecture:** `CopyTradeService` accepts an execution engine, preserving the existing risk and `TradeAction` chain. The Binance execution engine persists exchange responses and positions through `StateStore`. The Discord webhook server reuses the existing Discord adapter. The dashboard reads current state from SQLite and does not perform direct trading.

**Tech Stack:** Python 3.12 standard library, SQLite, unittest.

---

## Completed Tasks

- [x] Add failing tests for execution-engine injection, Binance execution persistence, Discord webhook receiver, dashboard sections, and CLI engine selection.
- [x] Update `CopyTradeService` to accept an injectable execution engine.
- [x] Add `BinanceExecutionEngine`.
- [x] Add Binance lifecycle execution for entry + TP + SL child orders.
- [x] Fix short-position close direction to use `BUY`.
- [x] Route management `MOVE_SL`, `MOVE_TP`, and `CANCEL_ENTRY` through the Binance execution engine.
- [x] Persist structured `TradeAction.details` for management-action prices.
- [x] Generate unique Binance client order IDs for child orders under one `TradeAction`.
- [x] Reject the signal/action path and notify `BINANCE_ERROR` when Binance execution fails.
- [x] Have emergency stop cancel open orders before market-closing positions.
- [x] Escalate emergency-stop cancel/close failures with failure counts, audit logs, and notifications.
- [x] Add admin/WebUI cancel-orders flow that creates `TradeAction: CANCEL_ENTRY`.
- [x] Add optional Binance symbol-rule injection for local quantity/price rounding and filter rejection before HTTP requests.
- [x] Add Binance `exchangeInfo` symbol-rule sync and parser for price, lot size, and min notional filters.
- [x] Add scheduled Binance filter refresh support and stale-filter health reporting.
- [x] Add basic partial-fill reconciliation that updates persisted orders, action details, and active position quantity.
- [x] Add account-level Binance position reconciliation through `/fapi/v2/positionRisk` that closes flat local positions, updates quantity/entry price drift, and audits query failures.
- [x] Add reusable interval wrapper and CLI command for Binance account-position reconciliation.
- [x] Add `autotrade/discord_gateway.py` with receiver and stdlib webhook server.
- [x] Extend CLI with `--execution-mode binance-testnet` and `serve-discord-webhook`.
- [x] Expand WebUI dashboard with risk, positions, signals, and audit sections.
- [x] Update `docs/IMPLEMENTATION.md`.

## Verification

- [x] `python -B -m unittest discover -s tests -v`

Expected: all tests pass.

## Remaining Hardening

- [x] Add retry/backoff and permanent-error classification for Binance responses.
- [x] Add reconciliation alert delivery before production use.
- [x] Expand WebUI from minimal stdlib dashboard to the full PRD control console.
