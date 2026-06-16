# 誓言自动跟单系统 README Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rewrite `README.md` as the new-project blueprint and AI/Codex working guide for `誓言自动跟单系统`.

**Architecture:** Replace the existing project-description README with a structured Chinese Markdown document. The README must describe the new Binance USDT-M copy-trading system, explicitly mark it as a target design rather than current implementation, and encode rules, module boundaries, development order, acceptance criteria, and prohibitions for future vibecoding.

**Tech Stack:** Markdown, PowerShell file inspection, UTF-8 with BOM for reliable Chinese display on Windows.

---

## File Structure

- Modify: `README.md`
  - Responsibility: Main new-project blueprint and future AI/Codex implementation guide.
- Read: `docs/superpowers/specs/2026-06-14-shiyan-copytrade-readme-design.md`
  - Responsibility: Approved source of truth for README content.
- No code files are modified in this plan.

## Task 1: Replace README With Approved Blueprint

**Files:**
- Modify: `README.md`
- Read: `docs/superpowers/specs/2026-06-14-shiyan-copytrade-readme-design.md`

- [x] **Step 1: Re-read the approved design spec**

Run:

```powershell
Get-Content -Path 'docs\superpowers\specs\2026-06-14-shiyan-copytrade-readme-design.md' -Encoding utf8 -Raw
```

Expected: The command prints the approved spec with sections for document purpose, project positioning, scope decisions, core flow, data models, module architecture, WebUI scope, development priority, acceptance criteria, prohibitions, and delivery standards.

- [x] **Step 2: Replace `README.md` with the new blueprint**

Write a complete Chinese README with these exact top-level sections:

```markdown
# 誓言自动跟单系统

## 文档用途
## 项目目标
## 参考来源
## 核心原则
## 第一版范围
## 核心业务流程
## 标准化数据模型
## 模块架构
## 交易执行规则
## 风控规则
## 数据保存规则
## WebUI 控制台
## 开发优先级
## 验收标准
## 明确禁止事项
## 后续开发给 AI/Codex 的要求
## 风险提示与免责声明
```

Content requirements:

- State clearly that this is a new-project target README, not a current implementation guarantee.
- Name the project `誓言自动跟单系统`.
- State that the first version supports only Binance USDT-M.
- State that cTrader/XAUUSD is out of first-version scope.
- State that one Discord channel maps to one KOL.
- State that each KOL has independent enable/disable, execution mode, and max-loss-per-trade settings.
- State that pure image signals can independently trigger trades if required fields are recognized.
- State that text-image conflicts must be rejected.
- State that market/current-price signals use market orders.
- State that missing SL uses a fixed percentage default SL.
- State that missing TP uses the system RR template.
- State that later management messages can execute close, partial close, move SL/TP, add/reduce, and cancel entry only after position matching succeeds.
- State that all trade operations must become `TradeAction`.
- State that WebUI must be a complete control console but visual polish is not required in the first version.
- Include development priority phases from data model through backtesting/reporting.
- Include explicit prohibitions.

- [x] **Step 3: Save README as UTF-8 with BOM**

Run:

```powershell
$path = Join-Path (Get-Location) 'README.md'
$text = [System.IO.File]::ReadAllText($path, [System.Text.UTF8Encoding]::new($false))
[System.IO.File]::WriteAllText($path, $text, [System.Text.UTF8Encoding]::new($true))
```

Expected: No output and no error. Chinese text remains readable in PowerShell and Windows editors.

## Task 2: Verify README Content

**Files:**
- Verify: `README.md`

- [x] **Step 1: Inspect the first 120 lines**

Run:

```powershell
Get-Content -Path README.md -Encoding utf8 -TotalCount 120
```

Expected: The output starts with `# 誓言自动跟单系统` and includes `文档用途`, `项目目标`, `参考来源`, `核心原则`, `第一版范围`, and `核心业务流程`.

- [x] **Step 2: Check for forbidden placeholders**

Run:

```powershell
$terms = @(
  ('TB' + 'D'),
  ('TO' + 'DO'),
  ('待' + '定'),
  ('以后' + '再说'),
  ('不' + '确定'),
  ('暂' + '定')
)
$pattern = ($terms -join '|')
Select-String -Path README.md -Pattern $pattern
```

Expected: No matches.

- [x] **Step 3: Check required project decisions**

Run:

```powershell
Select-String -Path README.md -Pattern 'Binance USDT-M|cTrader|XAUUSD|一个 Discord 频道对应一个 KOL|纯图片|图文冲突|TradeAction|固定百分比|RR 模板|管理员|只读访客'
```

Expected: Matches exist for all required decisions.

- [x] **Step 4: Check README file metadata**

Run:

```powershell
Get-Item README.md | Select-Object FullName,Length,LastWriteTime
```

Expected: `README.md` exists and has non-zero length.

## Task 3: Report Result

**Files:**
- Report: `README.md`

- [x] **Step 1: Summarize the change**

Report:

```text
README.md has been rewritten as the new-project blueprint for 誓言自动跟单系统. It is designed for future vibecoding and encodes the approved Binance-only scope, signal parsing rules, image handling, risk rules, WebUI scope, data persistence, development phases, acceptance criteria, and prohibitions.
```

- [x] **Step 2: Mention verification**

Report:

```text
Verified with PowerShell content inspection, placeholder scan, required-decision scan, and file metadata check.
```

- [x] **Step 3: Mention git limitation if still applicable**

If `git` is unavailable, report:

```text
Git commit/staging was not performed because git is not available in this environment.
```
