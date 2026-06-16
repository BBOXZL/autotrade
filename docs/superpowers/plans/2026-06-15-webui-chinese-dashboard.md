# WebUI Chinese Dashboard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the existing WebUI into a Chinese management dashboard for configuration, signal review, positions, risk, operations, and summary statistics.

**Architecture:** Keep the current stdlib `ThreadingHTTPServer` WebUI and existing service APIs. Rework only the HTML/CSS/JavaScript in `autotrade/webui.py`, preserving role checks and second-confirmation backend behavior.

**Tech Stack:** Python stdlib HTTP server, SQLite-backed `StateStore`, existing `CopyTradeService`, unittest, in-app browser verification.

---

### Task 1: Add Dashboard Contract Tests

**Files:**
- Modify: `tests/test_execution_gateway_dashboard.py`

- [ ] Add tests asserting Chinese title, dashboard modules, summary statistics, and API-backed JavaScript actions.
- [ ] Run `python -B -m unittest tests.test_execution_gateway_dashboard.ExecutionGatewayDashboardTests -v` and confirm the new tests fail before implementation.

### Task 2: Rebuild WebUI HTML As Chinese Dashboard

**Files:**
- Modify: `autotrade/webui.py`

- [ ] Replace English-first dashboard copy with Chinese labels.
- [ ] Add dense management layout: overview, config, signals, review queue, positions/orders, risk, statistics, operations.
- [ ] Add small JavaScript helpers for GET/POST API calls and visible Chinese result messages.
- [ ] Preserve all existing backend endpoints and safety checks.

### Task 3: Verify Locally And In Browser

**Files:**
- No source changes unless verification finds bugs.

- [ ] Run targeted WebUI tests.
- [ ] Run full unittest suite.
- [ ] Start local WebUI on `127.0.0.1:8765`.
- [ ] Use the in-app browser to verify the page is Chinese, key sections render, data APIs work, and safe buttons show expected feedback.

### Self-Review

- No new frontend framework.
- No trading worker startup.
- No secret display.
- Existing API boundaries stay intact.
