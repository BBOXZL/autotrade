# Shiyan Copytrade MVP Foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the first runnable MVP foundation for the copy-trading system described by `README.md` and `PRD.md`.

**Architecture:** Implement a local, no-secrets Python MVP that preserves the required boundaries: Discord-like messages are stored first, parsers only emit `StandardSignal`, risk checks produce `TradeAction`, execution is simulated, and every action is auditable through SQLite.

**Tech Stack:** Python 3.12 standard library, SQLite, unittest.

---

## File Structure

- Create: `autotrade/models.py`
  - Shared dataclasses and enum-like constants for KOL config, raw messages, signals, risk results, actions, orders, and positions.
- Create: `autotrade/state_store.py`
  - SQLite persistence and trace helpers.
- Create: `autotrade/kol_routes.py`
  - Channel-to-KOL routing and KOL enable/mode checks.
- Create: `autotrade/signal_parser.py`
  - Text signal parsing, image result normalization, evidence fusion, conflict rejection, and management-message parsing.
- Create: `autotrade/risk_engine.py`
  - Default SL/TP generation, position sizing, duplicate-position checks, max-position checks, emergency/circuit-breaker blocking.
- Create: `autotrade/position_matcher.py`
  - Unique active-position matching for management messages.
- Create: `autotrade/execution_engine.py`
  - Simulated execution engine that only accepts `TradeAction`.
- Create: `autotrade/service.py`
  - End-to-end orchestration for new Discord messages, management messages, emergency stop, and sensitive admin operations.
- Create: `autotrade/webui.py`
  - Minimal stdlib HTTP dashboard and JSON endpoints with backend role checks.
- Create: `autotrade/cli.py`
  - Local demo entry point.
- Create: `tests/test_mvp_pipeline.py`
  - High-risk behavior tests.
- Create: `docs/IMPLEMENTATION.md`
  - How to run, module map, and current limits.

## Task 1: Red Tests

- [x] Write unit tests for text signal to simulated execution with audit trace.
- [x] Write tests for disabled KOL rejection.
- [x] Write tests for review mode queueing.
- [x] Write tests for pure image signal execution.
- [x] Write tests for text-image conflict rejection.
- [x] Write tests for default SL/TP generation and quantity sizing.
- [x] Write tests for management close matching and ambiguity rejection.
- [x] Write tests for emergency stop blocking new opens.
- [x] Write tests for backend role enforcement on sensitive operations.
- [x] Run `python -m unittest discover -s tests -v` and confirm failure before implementation.

## Task 2: MVP Implementation

- [x] Implement dataclasses and constants.
- [x] Implement SQLite schema and persistence helpers.
- [x] Implement route lookup and KOL configuration.
- [x] Implement parser and evidence fusion.
- [x] Implement risk checks and position sizing.
- [x] Implement simulated execution and position state changes.
- [x] Implement orchestration service.
- [x] Implement minimal WebUI/API facade with backend permission checks.
- [x] Implement CLI demo.
- [x] Run tests until green.

## Task 3: Documentation and Verification

- [x] Document run commands and module boundaries in `docs/IMPLEMENTATION.md`.
- [x] Run the full unittest suite.
- [x] Run a CLI smoke test.
- [x] Report that Git commit/worktree steps were skipped because this folder is not a Git repository.
