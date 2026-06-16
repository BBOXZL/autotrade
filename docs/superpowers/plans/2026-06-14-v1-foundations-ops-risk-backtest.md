# Shiyan Copytrade V1 Foundations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Extend the local MVP toward first-version requirements with configuration safety, health checks, circuit breakers, notifications, replay, statistics, backtesting, CLI commands, and DevOps scaffolding.

**Architecture:** Keep the existing safety chain intact. New modules hang off the current service and state store: config and health are read-only, notifications are persisted with redaction, circuit breakers are stored and enforced before new opens, replay reuses the normal service path, and backtesting is side-effect-free.

**Tech Stack:** Python 3.12 standard library, SQLite, unittest, Docker Compose, Nginx, systemd, GitHub Actions.

---

## Completed Tasks

- [x] Add failing tests for redacted config, health checks, circuit breaker behavior, notifications, replay, statistics, backtesting, CLI commands, and DevOps files.
- [x] Implement `autotrade/config.py` with `.env` loading and secret-safe public status.
- [x] Implement `autotrade/health.py` for database/config/adapter status.
- [x] Implement `autotrade/notifier.py` with recursive secret redaction.
- [x] Extend `state_store` with circuit breakers, notification lookup, and iteration helpers.
- [x] Extend `CopyTradeService` to record/enforce circuit breakers while preserving protective close actions.
- [x] Implement `autotrade/replay.py`, `autotrade/statistics.py`, and `autotrade/backtest.py`.
- [x] Extend CLI with `health`, `stats`, `replay`, and `backtest-demo`.
- [x] Add `.env.example`, `Dockerfile`, `docker-compose.yml`, Nginx sample, systemd unit, and CI workflow.
- [x] Update `docs/IMPLEMENTATION.md`.

## Verification

- [x] `python -B -m unittest discover -s tests -v`

Expected: all tests pass.
