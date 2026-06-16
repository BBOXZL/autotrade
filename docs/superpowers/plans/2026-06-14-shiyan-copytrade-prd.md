# 誓言自动跟单系统 PRD Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Create root-level `PRD.md` as an Agent-executable product requirements document for `誓言自动跟单系统`.

**Architecture:** Generate a structured Chinese PRD from the approved PRD design spec and current `README.md`. The document must be more detailed than README and encode security, feature scope, risk controls, DevOps, tests, Agent execution protocol, roadmap, acceptance criteria, and exclusions.

**Tech Stack:** Markdown, PowerShell file inspection, UTF-8 with BOM for reliable Chinese display on Windows.

---

## File Structure

- Create: `PRD.md`
  - Responsibility: Root product requirements document for future AI/Codex implementation.
- Read: `README.md`
  - Responsibility: Existing new-project blueprint; PRD must stay consistent with it.
- Read: `docs/superpowers/specs/2026-06-14-shiyan-copytrade-prd-design.md`
  - Responsibility: Approved source of truth for PRD content.
- No source code files are modified in this plan.

## Task 1: Create PRD From Approved Design

**Files:**
- Create: `PRD.md`
- Read: `README.md`
- Read: `docs/superpowers/specs/2026-06-14-shiyan-copytrade-prd-design.md`

- [x] **Step 1: Re-read README and approved PRD design spec**

Run:

```powershell
Get-Content -Path README.md -Encoding utf8 -Raw
Get-Content -Path 'docs\superpowers\specs\2026-06-14-shiyan-copytrade-prd-design.md' -Encoding utf8 -Raw
```

Expected: Commands print the current README and the approved PRD design spec.

- [x] **Step 2: Create `PRD.md` with required sections**

Create a complete Chinese PRD with these exact top-level sections:

```markdown
# 誓言自动跟单系统 PRD

## 1. 文档目的
## 2. 产品目标
## 3. 用户与使用场景
## 4. 版本路线图
## 5. 第一版功能范围
## 6. 安全与权限要求
## 7. 交易风控与熔断
## 8. AI 解析与证据安全
## 9. 核心业务流程
## 10. 模块拆分
## 11. 数据保存与审计
## 12. WebUI 功能需求
## 13. 通知系统
## 14. 回测与统计
## 15. DevOps 与运维
## 16. 测试策略
## 17. Agent 执行协议
## 18. 验收标准
## 19. 明确排除范围
## 20. 风险提示
```

Required content decisions:

- PRD is written for AI/Codex agent execution.
- First version only supports Binance USDT-M.
- cTrader/XAUUSD is excluded from first-version scope.
- Security level is trading-grade.
- Secrets are stored in `.env` for first version; WebUI never displays plaintext.
- All sensitive operations require second confirmation.
- Admin can delete audit logs, but deletion itself must be recorded.
- Emergency stop cancels all open orders, market-closes all positions, and stops all automated actions.
- Circuit breakers cover account daily loss, KOL daily loss, consecutive losses, abnormal order frequency, AI confidence drop, text-image conflict spikes, and Binance API error spikes.
- AI parsing requires minimum confidence and evidence source for key fields.
- High-risk actions do not require manual confirmation in `AUTO` mode, but must pass evidence, risk, audit, and `TradeAction` chain.
- First notification channel is Discord.
- DevOps includes CI/CD, automated tests, staged release, multi-environment, backup, recovery, monitoring, alerts, rollback, and disaster recovery.
- Testing includes unit, integration, E2E, replay, backtest consistency, and fault injection.
- Agent execution protocol is a core section.
- Roadmap uses module breakdown plus MVP/Beta/V1/V2.
- First-version exclusions and V2 extensions are explicit.

- [x] **Step 3: Save `PRD.md` as UTF-8 with BOM**

Run:

```powershell
$path = Join-Path (Get-Location) 'PRD.md'
$text = [System.IO.File]::ReadAllText($path, [System.Text.UTF8Encoding]::new($false))
[System.IO.File]::WriteAllText($path, $text, [System.Text.UTF8Encoding]::new($true))
```

Expected: No output and no error. Chinese text remains readable in Windows editors.

## Task 2: Verify PRD Content

**Files:**
- Verify: `PRD.md`

- [x] **Step 1: Inspect the first 120 lines**

Run:

```powershell
Get-Content -Path PRD.md -Encoding utf8 -TotalCount 120
```

Expected: Output starts with `# 誓言自动跟单系统 PRD` and includes the required numbered sections.

- [x] **Step 2: Check for placeholder text**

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
Select-String -Path PRD.md -Pattern $pattern
```

Expected: No matches.

- [x] **Step 3: Check required PRD decisions**

Run:

```powershell
Select-String -Path PRD.md -Pattern 'Binance USDT-M|cTrader|XAUUSD|交易级安全|紧急停止|二次确认|审计日志|熔断|AI 置信度|Discord 通知|CI/CD|故障注入|Agent 执行协议|MVP|Beta|V1|V2'
```

Expected: Matches exist for all required PRD decisions.

- [x] **Step 4: Check file metadata and encoding marker**

Run:

```powershell
Get-Item PRD.md | Select-Object FullName,Length,LastWriteTime
$bytes = [System.IO.File]::ReadAllBytes((Join-Path (Get-Location) 'PRD.md'))
if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) { 'utf8-bom=yes' } else { 'utf8-bom=no' }
```

Expected: File exists, has non-zero length, and prints `utf8-bom=yes`.

## Task 3: Report Result

**Files:**
- Report: `PRD.md`

- [x] **Step 1: Summarize the change**

Report:

```text
PRD.md has been created as the Agent-executable product requirements document for 誓言自动跟单系统. It extends README.md with security, permissions, emergency stop, circuit breakers, AI evidence rules, module scope, roadmap, DevOps, testing, Agent execution protocol, acceptance criteria, and exclusions.
```

- [x] **Step 2: Mention verification**

Report:

```text
Verified with PowerShell content inspection, placeholder scan, required-decision scan, file metadata, and UTF-8 BOM check.
```

- [x] **Step 3: Mention git limitation if still applicable**

If `git` is unavailable, report:

```text
Git commit/staging was not performed because git is not available in this environment.
```
