# Shiyan Copytrade V1 Adapters and Admin Controls Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add integration boundaries and administrator control flows required by the PRD while preserving the service safety chain.

**Architecture:** Discord and AI adapters normalize external payloads into existing service/parser inputs. Binance adapter builds signed order requests from `TradeAction` only and does not send live orders. WebUI JSON endpoints call service methods that enforce role checks, second-confirmation semantics, audit, and `TradeAction` generation.

**Tech Stack:** Python 3.12 standard library, SQLite, unittest.

---

## Completed Tasks

- [x] Add failing tests for Discord payload normalization, AI image-analysis normalization, Binance request signing, WebUI audit/position/stats endpoints, admin review approval/rejection, manual close, audit deletion, and backup restore.
- [x] Create `autotrade/adapters/discord.py`.
- [x] Create `autotrade/adapters/ai.py`.
- [x] Create `autotrade/adapters/binance.py`.
- [x] Extend `autotrade/webui.py` with JSON endpoints for audit, positions, stats, signal approval/rejection, manual close, and audit deletion.
- [x] Extend `CopyTradeService` with review approval, manual rejection, manual close, and audit deletion.
- [x] Extend `StateStore` with signal lookup, position lookup, audit log iteration/deletion, and context-manager support.
- [x] Add `autotrade/backup.py`.
- [x] Update `docs/IMPLEMENTATION.md`.

## Verification

- [x] `python -B -m unittest discover -s tests -v`

Expected: all tests pass.
