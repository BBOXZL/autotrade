# Shiyan Copytrade Live-Capable Integrations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add testable live-capable integration paths for Binance, Discord notifications, AI parsing, circuit-breaker metrics, and backup/restore CLI commands.

**Architecture:** Keep the local default simulated, but make external calls possible through injectable HTTP clients. Tests use fake clients so no real credentials or network calls are required. External adapter output still feeds existing service boundaries and does not bypass `StandardSignal`, `risk_engine`, `TradeAction`, or audit.

**Tech Stack:** Python 3.12 standard library, SQLite, unittest.

---

## Completed Tasks

- [x] Add failing tests for Binance HTTP submission, Discord webhook notification, OpenAI-compatible AI normalization, circuit breaker detection, and backup/restore CLI.
- [x] Add `autotrade/http_client.py`.
- [x] Extend `BinanceUSDTMAdapter` with injectable HTTP client and `submit_order()`.
- [x] Extend `autotrade.adapters.ai` with `OpenAICompatibleAIParser`.
- [x] Extend `autotrade.notifier` with `DiscordWebhookNotifier`.
- [x] Add `autotrade/monitoring.py` with `CircuitBreakerDetector`.
- [x] Extend CLI with `backup` and `restore`.
- [x] Update `docs/IMPLEMENTATION.md`.

## Verification

- [x] `python -B -m unittest discover -s tests -v`

Expected: all tests pass.
