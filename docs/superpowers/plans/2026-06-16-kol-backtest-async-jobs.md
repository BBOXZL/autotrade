# KOL Backtest Async Jobs Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修复 WebUI 点击“自动拉取近 30 天 Discord 历史并回测”时出现 `Failed to fetch` 的根因，把长耗时 KOL 历史回测从浏览器同步请求改为后台任务，并让页面用中文显示任务状态。

**Architecture:** `POST /api/kol/backtest-refresh` 只负责创建后台任务并立即返回 `202`，真正的 Discord 历史拉取、图片识别、K 线拉取和回测保存都在后台线程执行。任务状态持久化到 SQLite，WebUI 通过 `GET /api/kol/backtest-job` 和 `GET /api/kol/backtest-jobs` 轮询，不再让浏览器等待一个可能持续数分钟的请求。

**Tech Stack:** Python 3.12 standard library, `ThreadingHTTPServer`, SQLite via `autotrade.state_store.StateStore`, current `KOLDiscordHistoryBacktestRunner`, browser `fetch`, `unittest`.

---

## Root Cause Summary

当前失败集中在 `POST /api/kol/backtest-refresh`：

- 前端位置：`autotrade/webui.py:2323-2334`
- 后端位置：`autotrade/webui.py:189-208`
- 回测执行链：`autotrade/kol_history.py:168-204`
- 图片识别调用：`autotrade/adapters/ai.py:172-235`

这个接口现在一次请求内同步完成：

1. 拉取 Discord 30 天历史消息。
2. 遍历消息并对图片调用识图模型。
3. 解析交易信号。
4. 为每个信号拉 Binance 历史 K 线。
5. 保存回测结果。
6. 最后才返回 HTTP 响应。

当消息和图片较多时，浏览器请求时间过长，nginx 访问日志出现 `499`，旧版本还出现过 `502 upstream prematurely closed connection`。前端的 `fetch` 在网络层拿不到正常 JSON 响应，所以统一显示 `Failed to fetch`。

## File Structure

- Create: `autotrade/kol_backtest_jobs.py`
  - 负责后台任务调度、运行状态转换、异常落库、启动后恢复陈旧任务。
- Modify: `autotrade/state_store.py`
  - 新增 `kol_backtest_jobs` 表和读写方法。
- Modify: `autotrade/webui.py`
  - 注入任务管理器；新增查询任务接口；把 `/api/kol/backtest-refresh` 改为快速创建任务并返回。
  - 改前端按钮逻辑为创建任务后轮询。
- Modify: `tests/test_adapters_and_webui.py`
  - 覆盖 WebUI 队列化接口、任务查询、失败任务状态。
- Create: `tests/test_kol_backtest_jobs.py`
  - 覆盖任务管理器和 StateStore 持久化行为。
- Optional deploy-only modify: nginx timeout 配置不作为根修复，只在上线后确认不用依赖超长 HTTP 请求。

---

### Task 1: Add Persistent KOL Backtest Job Storage

**Files:**
- Modify: `autotrade/state_store.py`
- Test: `tests/test_kol_backtest_jobs.py`

- [ ] **Step 1: Write failing storage tests**

Create `tests/test_kol_backtest_jobs.py` with this initial content:

```python
import tempfile
import unittest
from pathlib import Path

from autotrade.state_store import StateStore


class KOLBacktestJobStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "autotrade.sqlite3"
        self.store = StateStore(self.db_path)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_create_and_read_kol_backtest_job(self):
        job = self.store.create_kol_backtest_job(
            kol_id="kol-alpha",
            days=30,
            requested_by="ADMIN",
            status="QUEUED",
            progress="等待开始",
        )

        loaded = self.store.get_kol_backtest_job(job["job_id"])

        self.assertEqual(loaded["job_id"], job["job_id"])
        self.assertEqual(loaded["kol_id"], "kol-alpha")
        self.assertEqual(loaded["days"], 30)
        self.assertEqual(loaded["status"], "QUEUED")
        self.assertEqual(loaded["progress"], "等待开始")
        self.assertIsNone(loaded["error"])
        self.assertIsNone(loaded["backtest_id"])
        self.assertEqual(loaded["summary"], {})

    def test_update_kol_backtest_job_status_and_summary(self):
        job = self.store.create_kol_backtest_job(
            kol_id="kol-alpha",
            days=30,
            requested_by="ADMIN",
            status="QUEUED",
            progress="等待开始",
        )

        self.store.update_kol_backtest_job(
            job["job_id"],
            status="RUNNING",
            progress="正在拉取 Discord 历史消息",
        )
        self.store.update_kol_backtest_job(
            job["job_id"],
            status="SUCCEEDED",
            progress="回测完成",
            backtest_id="bt_discord_30d_kol_alpha",
            summary={"trades": 2, "wins": 1, "losses": 1, "net_pnl": 12.5},
        )

        loaded = self.store.get_kol_backtest_job(job["job_id"])

        self.assertEqual(loaded["status"], "SUCCEEDED")
        self.assertEqual(loaded["progress"], "回测完成")
        self.assertEqual(loaded["backtest_id"], "bt_discord_30d_kol_alpha")
        self.assertEqual(loaded["summary"]["trades"], 2)
        self.assertIsNotNone(loaded["started_at"])
        self.assertIsNotNone(loaded["finished_at"])

    def test_find_running_kol_backtest_job_for_same_kol(self):
        first = self.store.create_kol_backtest_job(
            kol_id="kol-alpha",
            days=30,
            requested_by="ADMIN",
            status="RUNNING",
            progress="正在执行",
        )
        self.store.create_kol_backtest_job(
            kol_id="kol-beta",
            days=30,
            requested_by="ADMIN",
            status="RUNNING",
            progress="正在执行",
        )

        found = self.store.find_active_kol_backtest_job("kol-alpha")

        self.assertEqual(found["job_id"], first["job_id"])
        self.assertEqual(found["kol_id"], "kol-alpha")

    def test_mark_stale_running_kol_backtest_jobs_failed(self):
        job = self.store.create_kol_backtest_job(
            kol_id="kol-alpha",
            days=30,
            requested_by="ADMIN",
            status="RUNNING",
            progress="正在执行",
        )

        updated = self.store.fail_stale_kol_backtest_jobs("服务重启，任务已中断")
        loaded = self.store.get_kol_backtest_job(job["job_id"])

        self.assertEqual(updated, 1)
        self.assertEqual(loaded["status"], "FAILED")
        self.assertEqual(loaded["error"], "服务重启，任务已中断")
        self.assertEqual(loaded["progress"], "任务已中断")


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```powershell
python -m unittest tests.test_kol_backtest_jobs -v
```

Expected: fails because `StateStore.create_kol_backtest_job` does not exist.

- [ ] **Step 3: Add table schema**

In `autotrade/state_store.py`, inside `_init_schema`, after the `backtest_results` table block, add:

```python
            CREATE TABLE IF NOT EXISTS kol_backtest_jobs (
                job_id TEXT PRIMARY KEY,
                kol_id TEXT NOT NULL,
                days INTEGER NOT NULL,
                requested_by TEXT NOT NULL,
                status TEXT NOT NULL,
                progress TEXT NOT NULL,
                error TEXT,
                backtest_id TEXT,
                summary_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT
            );
```

- [ ] **Step 4: Add StateStore methods**

In `autotrade/state_store.py`, after `iter_backtest_results`, add:

```python
    def create_kol_backtest_job(
        self,
        kol_id: str,
        days: int,
        requested_by: str,
        status: str = "QUEUED",
        progress: str = "等待开始",
    ) -> dict[str, Any]:
        created_at = utc_now_iso()
        job_id = f"kol_bt_{created_at.replace(':', '').replace('.', '').replace('+', 'Z')}_{kol_id}"
        self.conn.execute(
            """
            INSERT INTO kol_backtest_jobs (
                job_id, kol_id, days, requested_by, status, progress, error,
                backtest_id, summary_json, created_at, started_at, finished_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                kol_id,
                int(days),
                requested_by,
                status,
                progress,
                None,
                None,
                json.dumps({}),
                created_at,
                created_at if status == "RUNNING" else None,
                None,
            ),
        )
        self.conn.commit()
        return self.get_kol_backtest_job(job_id)

    def update_kol_backtest_job(
        self,
        job_id: str,
        status: str | None = None,
        progress: str | None = None,
        error: str | None = None,
        backtest_id: str | None = None,
        summary: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        current = self.get_kol_backtest_job(job_id)
        if current is None:
            raise KeyError(job_id)
        next_status = status or current["status"]
        started_at = current.get("started_at")
        finished_at = current.get("finished_at")
        if next_status == "RUNNING" and started_at is None:
            started_at = utc_now_iso()
        if next_status in {"SUCCEEDED", "FAILED"} and finished_at is None:
            finished_at = utc_now_iso()
        self.conn.execute(
            """
            UPDATE kol_backtest_jobs
            SET status = ?,
                progress = ?,
                error = ?,
                backtest_id = ?,
                summary_json = ?,
                started_at = ?,
                finished_at = ?
            WHERE job_id = ?
            """,
            (
                next_status,
                progress if progress is not None else current["progress"],
                error,
                backtest_id if backtest_id is not None else current.get("backtest_id"),
                json.dumps(summary if summary is not None else current.get("summary", {})),
                started_at,
                finished_at,
                job_id,
            ),
        )
        self.conn.commit()
        return self.get_kol_backtest_job(job_id)

    def get_kol_backtest_job(self, job_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM kol_backtest_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        return self._kol_backtest_job_to_dict(row) if row else None

    def iter_kol_backtest_jobs(self, kol_id: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        safe_limit = max(1, min(100, int(limit)))
        if kol_id:
            rows = self.conn.execute(
                """
                SELECT * FROM kol_backtest_jobs
                WHERE kol_id = ?
                ORDER BY created_at DESC, job_id DESC
                LIMIT ?
                """,
                (kol_id, safe_limit),
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT * FROM kol_backtest_jobs
                ORDER BY created_at DESC, job_id DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        return [self._kol_backtest_job_to_dict(row) for row in rows]

    def find_active_kol_backtest_job(self, kol_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT * FROM kol_backtest_jobs
            WHERE kol_id = ? AND status IN ('QUEUED', 'RUNNING')
            ORDER BY created_at DESC, job_id DESC
            LIMIT 1
            """,
            (kol_id,),
        ).fetchone()
        return self._kol_backtest_job_to_dict(row) if row else None

    def fail_stale_kol_backtest_jobs(self, error: str) -> int:
        finished_at = utc_now_iso()
        cursor = self.conn.execute(
            """
            UPDATE kol_backtest_jobs
            SET status = 'FAILED',
                progress = '任务已中断',
                error = ?,
                finished_at = ?
            WHERE status IN ('QUEUED', 'RUNNING')
            """,
            (error, finished_at),
        )
        self.conn.commit()
        return int(cursor.rowcount or 0)

    def _kol_backtest_job_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["summary"] = json.loads(data.pop("summary_json"))
        return data
```

- [ ] **Step 5: Run storage tests**

Run:

```powershell
python -m unittest tests.test_kol_backtest_jobs -v
```

Expected: all tests in `tests.test_kol_backtest_jobs` pass.

---

### Task 2: Add Background Job Manager

**Files:**
- Create: `autotrade/kol_backtest_jobs.py`
- Modify: `tests/test_kol_backtest_jobs.py`

- [ ] **Step 1: Add failing job manager tests**

Append to `tests/test_kol_backtest_jobs.py`:

```python
from autotrade.kol_backtest_jobs import KOLBacktestJobManager


class FakeSuccessfulRunner:
    def __init__(self):
        self.calls = []

    def refresh_kol_backtest(self, kol_id, days=30):
        self.calls.append({"kol_id": kol_id, "days": days})
        return {
            "backtest_id": "bt_discord_30d_kol_alpha",
            "summary": {"trades": 3, "wins": 2, "losses": 1, "net_pnl": 18.75},
            "result": {"messages_total": 15, "signals_parsed": 3},
        }


class FakeFailingRunner:
    def refresh_kol_backtest(self, kol_id, days=30):
        raise RuntimeError("AI_PROVIDER_TIMEOUT")


class KOLBacktestJobManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "autotrade.sqlite3"
        self.store = StateStore(self.db_path)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_start_refresh_runs_inline_and_saves_success(self):
        runner = FakeSuccessfulRunner()
        manager = KOLBacktestJobManager(
            store=self.store,
            runner_factory=lambda: runner,
            run_async=False,
        )

        job = manager.start_refresh("kol-alpha", days=30, requested_by="ADMIN")
        loaded = manager.get_job(job["job_id"])

        self.assertEqual(loaded["status"], "SUCCEEDED")
        self.assertEqual(loaded["progress"], "回测完成")
        self.assertEqual(loaded["backtest_id"], "bt_discord_30d_kol_alpha")
        self.assertEqual(loaded["summary"]["trades"], 3)
        self.assertEqual(runner.calls, [{"kol_id": "kol-alpha", "days": 30}])

    def test_start_refresh_records_failure(self):
        manager = KOLBacktestJobManager(
            store=self.store,
            runner_factory=lambda: FakeFailingRunner(),
            run_async=False,
        )

        job = manager.start_refresh("kol-alpha", days=30, requested_by="ADMIN")
        loaded = manager.get_job(job["job_id"])

        self.assertEqual(loaded["status"], "FAILED")
        self.assertEqual(loaded["progress"], "回测失败")
        self.assertEqual(loaded["error"], "AI_PROVIDER_TIMEOUT")

    def test_start_refresh_reuses_existing_active_job_for_same_kol(self):
        manager = KOLBacktestJobManager(
            store=self.store,
            runner_factory=lambda: FakeSuccessfulRunner(),
            run_async=True,
        )
        existing = self.store.create_kol_backtest_job(
            kol_id="kol-alpha",
            days=30,
            requested_by="ADMIN",
            status="RUNNING",
            progress="正在执行",
        )

        job = manager.start_refresh("kol-alpha", days=30, requested_by="ADMIN")

        self.assertEqual(job["job_id"], existing["job_id"])
        self.assertEqual(job["status"], "RUNNING")
```

- [ ] **Step 2: Run tests to verify failure**

Run:

```powershell
python -m unittest tests.test_kol_backtest_jobs -v
```

Expected: fails because `autotrade.kol_backtest_jobs` does not exist.

- [ ] **Step 3: Create job manager module**

Create `autotrade/kol_backtest_jobs.py`:

```python
from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from .state_store import StateStore


class KOLBacktestJobManager:
    def __init__(
        self,
        store: StateStore,
        runner_factory: Callable[[], Any],
        run_async: bool = True,
    ):
        self.store = store
        self.runner_factory = runner_factory
        self.run_async = run_async
        self._lock = threading.RLock()
        self.store.fail_stale_kol_backtest_jobs("服务重启，任务已中断")

    def start_refresh(self, kol_id: str, days: int = 30, requested_by: str = "ADMIN") -> dict[str, Any]:
        safe_kol_id = str(kol_id).strip()
        if not safe_kol_id:
            raise ValueError("KOL_ID_REQUIRED")
        safe_days = max(1, min(90, int(days)))
        with self._lock:
            active = self.store.find_active_kol_backtest_job(safe_kol_id)
            if active is not None:
                return active
            job = self.store.create_kol_backtest_job(
                kol_id=safe_kol_id,
                days=safe_days,
                requested_by=requested_by,
                status="QUEUED",
                progress="已加入后台队列",
            )
            if self.run_async:
                thread = threading.Thread(
                    target=self._run_job,
                    args=(job["job_id"], safe_kol_id, safe_days),
                    name=f"kol-backtest-{safe_kol_id}",
                    daemon=True,
                )
                thread.start()
            else:
                self._run_job(job["job_id"], safe_kol_id, safe_days)
            return self.store.get_kol_backtest_job(job["job_id"])

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        return self.store.get_kol_backtest_job(job_id)

    def list_jobs(self, kol_id: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        return self.store.iter_kol_backtest_jobs(kol_id=kol_id, limit=limit)

    def _run_job(self, job_id: str, kol_id: str, days: int) -> None:
        try:
            self.store.update_kol_backtest_job(
                job_id,
                status="RUNNING",
                progress="正在拉取 Discord 历史消息并回测",
            )
            runner = self.runner_factory()
            saved = runner.refresh_kol_backtest(kol_id, days=days)
            self.store.update_kol_backtest_job(
                job_id,
                status="SUCCEEDED",
                progress="回测完成",
                backtest_id=str(saved.get("backtest_id", "")),
                summary=dict(saved.get("summary", {})),
            )
        except Exception as exc:
            self.store.update_kol_backtest_job(
                job_id,
                status="FAILED",
                progress="回测失败",
                error=str(exc)[:300],
            )
```

- [ ] **Step 4: Run job manager tests**

Run:

```powershell
python -m unittest tests.test_kol_backtest_jobs -v
```

Expected: all tests in `tests.test_kol_backtest_jobs` pass.

---

### Task 3: Queue WebUI Backtest Refresh Instead Of Running It Inline

**Files:**
- Modify: `autotrade/webui.py`
- Modify: `tests/test_adapters_and_webui.py`

- [ ] **Step 1: Add failing WebUI tests**

In `tests/test_adapters_and_webui.py`, replace `test_webui_admin_can_refresh_kol_discord_history_backtest` with:

```python
    def test_webui_admin_can_queue_kol_discord_history_backtest(self):
        fake_runner = FakeHistoryBacktestRunner()
        handler = WebUI(
            self.store,
            self.service,
            config=AppConfig(discord_token="discord-token"),
            history_backtest_runner_factory=lambda store, config: fake_runner,
            history_backtest_jobs_run_async=False,
        ).make_handler()

        denied = FakeHTTPHandler(
            handler,
            "POST",
            "/api/kol/backtest-refresh",
            {"kol_id": "kol-alpha", "days": 30, "confirmed": True},
            headers={"X-Role": Role.READONLY},
        )
        needs_confirm = FakeHTTPHandler(
            handler,
            "POST",
            "/api/kol/backtest-refresh",
            {"kol_id": "kol-alpha", "days": 30, "confirmed": False},
            headers={"X-Role": Role.ADMIN},
        )
        queued = FakeHTTPHandler(
            handler,
            "POST",
            "/api/kol/backtest-refresh",
            {"kol_id": "kol-alpha", "days": 30, "confirmed": True},
            headers={"X-Role": Role.ADMIN},
        )

        self.assertEqual(denied.status, 403)
        self.assertEqual(denied.json["error"], "ADMIN_REQUIRED")
        self.assertEqual(needs_confirm.status, 403)
        self.assertEqual(needs_confirm.json["error"], "SECOND_CONFIRMATION_REQUIRED")
        self.assertEqual(queued.status, 202)
        self.assertEqual(queued.json["status"], "queued")
        self.assertEqual(queued.json["job"]["status"], "SUCCEEDED")
        self.assertEqual(queued.json["job"]["summary"]["trades"], 1)
        self.assertEqual(fake_runner.calls, [{"kol_id": "kol-alpha", "days": 30}])

    def test_webui_can_read_kol_backtest_job_status(self):
        job = self.store.create_kol_backtest_job(
            kol_id="kol-alpha",
            days=30,
            requested_by="ADMIN",
            status="RUNNING",
            progress="正在执行",
        )
        handler = WebUI(self.store, self.service).make_handler()

        response = FakeHTTPHandler(
            handler,
            "GET",
            f"/api/kol/backtest-job?job_id={job['job_id']}",
            headers={"X-Role": Role.READONLY},
        )

        self.assertEqual(response.status, 200)
        self.assertEqual(response.json["job"]["job_id"], job["job_id"])
        self.assertEqual(response.json["job"]["status"], "RUNNING")

    def test_webui_lists_recent_kol_backtest_jobs(self):
        self.store.create_kol_backtest_job(
            kol_id="kol-alpha",
            days=30,
            requested_by="ADMIN",
            status="SUCCEEDED",
            progress="回测完成",
        )
        self.store.create_kol_backtest_job(
            kol_id="kol-beta",
            days=30,
            requested_by="ADMIN",
            status="FAILED",
            progress="回测失败",
        )
        handler = WebUI(self.store, self.service).make_handler()

        response = FakeHTTPHandler(
            handler,
            "GET",
            "/api/kol/backtest-jobs?kol_id=kol-alpha",
            headers={"X-Role": Role.READONLY},
        )

        self.assertEqual(response.status, 200)
        self.assertEqual(len(response.json["jobs"]), 1)
        self.assertEqual(response.json["jobs"][0]["kol_id"], "kol-alpha")
```

- [ ] **Step 2: Run WebUI tests to verify failure**

Run:

```powershell
python -m unittest tests.test_adapters_and_webui.AdapterAndWebUITests.test_webui_admin_can_queue_kol_discord_history_backtest tests.test_adapters_and_webui.AdapterAndWebUITests.test_webui_can_read_kol_backtest_job_status tests.test_adapters_and_webui.AdapterAndWebUITests.test_webui_lists_recent_kol_backtest_jobs -v
```

Expected: fails because WebUI has no job endpoints and constructor argument.

- [ ] **Step 3: Import job manager**

In `autotrade/webui.py`, add:

```python
from .kol_backtest_jobs import KOLBacktestJobManager
```

- [ ] **Step 4: Extend WebUI constructor**

Change `WebUI.__init__` signature and body to:

```python
    def __init__(
        self,
        store: StateStore,
        service: CopyTradeService,
        config: AppConfig | None = None,
        env_path: Path | str = Path(".env"),
        history_backtest_runner_factory=None,
        history_backtest_job_manager=None,
        history_backtest_jobs_run_async: bool = True,
    ):
        self.store = store
        self.service = service
        self.config = config or AppConfig()
        self.env_path = Path(env_path)
        self.history_backtest_runner_factory = history_backtest_runner_factory or (
            lambda store, config: KOLDiscordHistoryBacktestRunner(
                store,
                config.discord_token,
                image_parser=_build_webui_image_parser(config),
            )
        )
        self.history_backtest_job_manager = history_backtest_job_manager or KOLBacktestJobManager(
            store=self.store,
            runner_factory=lambda: self.history_backtest_runner_factory(self.store, self.config),
            run_async=history_backtest_jobs_run_async,
        )
```

- [ ] **Step 5: Add GET endpoints**

In `Handler.do_GET`, after `/api/kol/backtest-summary`, add:

```python
                if parsed.path == "/api/kol/backtest-job":
                    query = parse_qs(parsed.query)
                    job_id = query.get("job_id", [""])[0]
                    if not job_id:
                        self._json({"error": "JOB_ID_REQUIRED"}, status=400)
                        return
                    job = outer.history_backtest_job_manager.get_job(job_id)
                    if job is None:
                        self._json({"error": "JOB_NOT_FOUND"}, status=404)
                        return
                    self._json({"job": job})
                    return
                if parsed.path == "/api/kol/backtest-jobs":
                    query = parse_qs(parsed.query)
                    kol_id = query.get("kol_id", [None])[0]
                    limit = int(query.get("limit", ["20"])[0])
                    self._json({"jobs": outer.history_backtest_job_manager.list_jobs(kol_id=kol_id, limit=limit)})
                    return
```

- [ ] **Step 6: Replace synchronous POST behavior**

In `Handler.do_POST`, replace the success path inside `/api/kol/backtest-refresh` with:

```python
                    try:
                        job = outer.history_backtest_job_manager.start_refresh(
                            str(payload["kol_id"]),
                            days=int(payload.get("days", 30)),
                            requested_by=role,
                        )
                    except KeyError as exc:
                        self._json({"error": str(exc)}, status=400)
                        return
                    except (RuntimeError, ValueError) as exc:
                        self._json({"error": str(exc)}, status=400)
                        return
                    self._json({"status": "queued", "job": job}, status=202)
                    return
```

- [ ] **Step 7: Run WebUI tests**

Run:

```powershell
python -m unittest tests.test_adapters_and_webui -v
```

Expected: all `tests.test_adapters_and_webui` tests pass.

---

### Task 4: Update Chinese Frontend To Poll Job Status

**Files:**
- Modify: `autotrade/webui.py`
- Modify: `tests/test_execution_gateway_dashboard.py`

- [ ] **Step 1: Add dashboard HTML assertions**

In `tests/test_execution_gateway_dashboard.py`, add a test near the existing WebUI dashboard tests:

```python
    def test_dashboard_has_kol_backtest_job_polling_ui(self):
        html = WebUI(self.store, self.service)._dashboard_html()

        self.assertIn("/api/kol/backtest-job?job_id=", html)
        self.assertIn("/api/kol/backtest-jobs?kol_id=", html)
        self.assertIn("pollKOLBacktestJob", html)
        self.assertIn("后台任务", html)
        self.assertIn("回测状态", html)
```

- [ ] **Step 2: Run dashboard test to verify failure**

Run:

```powershell
python -m unittest tests.test_execution_gateway_dashboard.ExecutionGatewayDashboardTests.test_dashboard_has_kol_backtest_job_polling_ui -v
```

Expected: fails because frontend still waits for the old synchronous response.

- [ ] **Step 3: Add job status helpers to dashboard JS**

In the JavaScript section of `autotrade/webui.py`, after `apiPost`, add:

```javascript
    function kolBacktestJobStatusText(status) {
      const labels = {
        QUEUED: "排队中",
        RUNNING: "正在执行",
        SUCCEEDED: "已完成",
        FAILED: "失败"
      };
      return labels[status] || status || "未知";
    }

    function updateKOLBacktestJobStatus(job) {
      const node = document.querySelector("[data-kol-backtest-job-status]");
      if (!node || !job) return;
      const summary = job.summary || {};
      const parts = [
        "回测状态：" + kolBacktestJobStatusText(job.status),
        job.progress || "",
        summary.trades !== undefined ? "交易 " + summary.trades + " 笔" : "",
        summary.wins !== undefined ? "胜 " + summary.wins + " 笔" : "",
        summary.net_pnl !== undefined ? "净收益 " + valueText(summary.net_pnl) : "",
        job.error ? "错误：" + job.error : ""
      ].filter(Boolean);
      node.textContent = parts.join("，");
      node.dataset.status = job.status || "UNKNOWN";
    }

    async function pollKOLBacktestJob(jobId, kolId) {
      let latest = null;
      for (let attempt = 0; attempt < 180; attempt += 1) {
        const result = await apiGet("/api/kol/backtest-job?job_id=" + encodeURIComponent(jobId));
        latest = result.job;
        updateKOLBacktestJobStatus(latest);
        if (latest.status === "SUCCEEDED") {
          await Promise.all([
            loadKOLBacktestSummary(kolId),
            refreshDashboard()
          ]);
          const summary = latest.summary || {};
          setToast("KOL 历史回测已完成：交易 " + (summary.trades || 0) + " 笔，胜 " + (summary.wins || 0) + " 笔。", "ok");
          return latest;
        }
        if (latest.status === "FAILED") {
          throw new Error(latest.error || "KOL 历史回测失败");
        }
        await new Promise((resolve) => setTimeout(resolve, 2000));
      }
      throw new Error("KOL 历史回测仍在后台执行，请稍后刷新统计页面查看结果");
    }
```

- [ ] **Step 4: Replace refresh button function**

Replace `refreshKOLHistoryBacktest` with:

```javascript
    async function refreshKOLHistoryBacktest() {
      const kolId = document.querySelector("#stats-kol-id").value.trim() || "demo-kol";
      if (!confirm("确认拉取这个 KOL 近 30 天 Discord 历史消息并保存回测结果？这个操作只做历史统计，不会下单。")) return;
      setToast("已创建后台任务，正在拉取 Discord 历史消息并回测。页面可以继续使用。", "info");
      updateKOLBacktestJobStatus({status: "QUEUED", progress: "后台任务已创建"});
      const result = await apiPost("/api/kol/backtest-refresh", {kol_id: kolId, days: 30, confirmed: true});
      const job = result.job || {};
      updateKOLBacktestJobStatus(job);
      if (!job.job_id) throw new Error("后台任务创建失败");
      await pollKOLBacktestJob(job.job_id, kolId);
    }
```

- [ ] **Step 5: Add visible Chinese status node**

In the KOL statistics/backtest panel markup, add this element near the refresh button:

```html
<div class="inline-status" data-kol-backtest-job-status data-status="IDLE">回测状态：暂无后台任务</div>
```

- [ ] **Step 6: Add recent job rows during refresh**

In `refreshKOLStats`, include:

```javascript
      const jobs = await apiGet("/api/kol/backtest-jobs?kol_id=" + encodeURIComponent(kolId) + "&limit=5");
```

Then render a small table or list with `jobs.jobs`. The table columns must be Chinese:

```javascript
      renderRows('[data-table="kol-backtest-jobs"]', (jobs.jobs || []).map((job) => ({
        created_at: job.created_at || "-",
        status: kolBacktestJobStatusText(job.status),
        progress: job.progress || "-",
        trades: (job.summary || {}).trades ?? "-",
        error: job.error || "-"
      })), ["created_at", "status", "progress", "trades", "error"], "暂无后台任务记录");
```

Add the table body:

```html
<tbody data-table="kol-backtest-jobs"></tbody>
```

- [ ] **Step 7: Run dashboard tests**

Run:

```powershell
python -m unittest tests.test_execution_gateway_dashboard -v
```

Expected: dashboard tests pass and HTML contains the new polling endpoints.

---

### Task 5: Harden Fetch Error Messages Without Hiding Root Causes

**Files:**
- Modify: `autotrade/webui.py`
- Modify: `tests/test_execution_gateway_dashboard.py`

- [ ] **Step 1: Add HTML assertion for Chinese fetch error helper**

Add to the dashboard polling test:

```python
        self.assertIn("responseText", html)
        self.assertIn("请求失败", html)
```

- [ ] **Step 2: Replace `apiGet` and `apiPost` with shared parser**

In the dashboard JS, replace `apiGet` and `apiPost` with:

```javascript
    async function parseApiResponse(response) {
      const responseText = await response.text();
      let data = {};
      if (responseText) {
        try {
          data = JSON.parse(responseText);
        } catch (error) {
          throw new Error("请求失败：服务器返回了非 JSON 内容");
        }
      }
      if (!response.ok) {
        throw new Error(data.error || ("请求失败：" + response.status));
      }
      return data;
    }

    async function apiGet(path) {
      const response = await fetch(path, {headers: JSON_HEADERS});
      return parseApiResponse(response);
    }

    async function apiPost(path, payload, admin = true) {
      const response = await fetch(path, {
        method: "POST",
        headers: admin ? ADMIN_HEADERS : JSON_HEADERS,
        body: JSON.stringify(payload || {})
      });
      return parseApiResponse(response);
    }
```

- [ ] **Step 3: Keep global click handler in Chinese**

Replace the catch block text with:

```javascript
      } catch (error) {
        setToast("操作失败：" + (error.message || "请求没有完成"), "error");
      } finally {
```

- [ ] **Step 4: Run frontend HTML tests**

Run:

```powershell
python -m unittest tests.test_execution_gateway_dashboard -v
```

Expected: tests pass.

---

### Task 6: Full Local Verification

**Files:**
- No code changes in this task.

- [ ] **Step 1: Run all Python tests**

Run:

```powershell
python -m unittest discover -s tests
```

Expected: all tests pass.

- [ ] **Step 2: Start local WebUI**

Run:

```powershell
python -m autotrade.cli --db data/autotrade.sqlite3 serve --host 127.0.0.1 --port 8765
```

Expected: process starts and prints no traceback.

- [ ] **Step 3: Browser QA**

Open:

```text
http://127.0.0.1:8765/
```

Verify:

- 页面中文显示正常。
- 点击“自动拉取近 30 天 Discord 历史并回测”后，按钮不再等待一个长请求完成。
- 页面出现“回测状态：排队中/正在执行/已完成/失败”。
- 浏览器 Network 面板中 `POST /api/kol/backtest-refresh` 返回 `202`。
- 后续轮询 `GET /api/kol/backtest-job?job_id=...` 返回 `200`。
- 如果后台任务失败，页面显示中文错误原因，而不是只显示 `Failed to fetch`。

---

### Task 7: Server Deployment Plan

**Files:**
- No local code changes in this task unless deployment scripts are created by a separate request.

- [ ] **Step 1: Backup server app and database**

Run:

```powershell
ssh -o BatchMode=yes my-vps "ts=$(date +%Y%m%d%H%M%S); mkdir -p /root/deploy-backups; cp -a /opt/autotrade /root/deploy-backups/autotrade-async-kol-backtest-$ts"
```

Expected: backup directory created under `/root/deploy-backups/`.

- [ ] **Step 2: Upload changed files**

Run after implementation:

```powershell
scp autotrade/state_store.py autotrade/kol_backtest_jobs.py autotrade/webui.py my-vps:/opt/autotrade/autotrade/
scp tests/test_kol_backtest_jobs.py tests/test_adapters_and_webui.py tests/test_execution_gateway_dashboard.py my-vps:/opt/autotrade/tests/
```

Expected: files copied without error.

- [ ] **Step 3: Run remote tests**

Run:

```powershell
ssh -o BatchMode=yes my-vps "cd /opt/autotrade && .venv/bin/python -m unittest discover -s tests"
```

Expected: all tests pass.

- [ ] **Step 4: Restart services**

Run:

```powershell
ssh -o BatchMode=yes my-vps "systemctl restart autotrade.service autotrade-discord-gateway.service && systemctl is-active autotrade.service && systemctl is-active autotrade-discord-gateway.service"
```

Expected: both services print `active`.

- [ ] **Step 5: Verify production health**

Run:

```powershell
ssh -o BatchMode=yes my-vps "curl -k -sS -o /dev/null -w 'health=%{http_code} time=%{time_total}\n' https://auto.tradetool.top/health && curl -k -sS -o /dev/null -w 'home=%{http_code} time=%{time_total}\n' https://auto.tradetool.top/"
```

Expected:

```text
health=200 time=<under 2 seconds>
home=200 time=<under 2 seconds>
```

- [ ] **Step 6: Verify job endpoint behavior without running a full 30-day job**

Run a missing job read:

```powershell
ssh -o BatchMode=yes my-vps "curl -k -sS -w '\nhttp=%{http_code}\n' 'https://auto.tradetool.top/api/kol/backtest-job?job_id=missing'"
```

Expected:

```json
{"error":"JOB_NOT_FOUND"}
```

HTTP code should be `404`.

---

### Task 8: Production Acceptance Criteria

**Files:**
- No code changes in this task.

- [ ] **Step 1: Confirm the original symptom is removed**

In production WebUI:

1. Open `https://auto.tradetool.top/`.
2. Go to KOL statistics/backtest section.
3. Select one configured KOL.
4. Click the 30-day Discord history backtest button.

Expected:

- `POST /api/kol/backtest-refresh` returns `202` quickly.
- Browser does not show `Failed to fetch`.
- UI shows a Chinese status line for the background job.
- Job eventually reaches `SUCCEEDED` or `FAILED`.
- If failed, UI shows the actual backend error in Chinese context.

- [ ] **Step 2: Check nginx logs after manual test**

Run:

```powershell
ssh -o BatchMode=yes my-vps "tail -n 200 /var/log/nginx/access.log | grep 'POST /api/kol/backtest-refresh' | tail -n 20"
```

Expected: latest records for `/api/kol/backtest-refresh` are `202`, not `499` or `502`.

- [ ] **Step 3: Check app logs after manual test**

Run:

```powershell
ssh -o BatchMode=yes my-vps "journalctl -u autotrade.service --since '20 minutes ago' --no-pager | grep -iE 'Traceback|Exception|JSONDecodeError|BrokenPipe|Killed|OOM|error' || true"
```

Expected: no traceback related to `/api/kol/backtest-refresh`.

---

## Why This Fix Is Preferred

- It fixes the actual root cause: the browser should not hold a single HTTP request open while the server performs a long Discord plus AI plus Binance workflow.
- It preserves the existing backtest runner and saved backtest format.
- It gives the user useful Chinese progress and failure messages.
- It keeps the system observable: each refresh attempt has a persisted job record.
- It avoids treating nginx timeout increases as the main solution.

## Deferred Improvements

These are not required to remove `Failed to fetch`:

- Add per-job progress counters for `messages_total`, `images_processed`, and `signals_parsed`.
- Add a cancel button for running jobs.
- Move long jobs into a dedicated worker service instead of a WebUI background thread.
- Add configurable image-analysis limits per KOL.
- Add webhook/Discord notification when a backtest job finishes.

The current plan is the smallest safe architecture change that directly addresses the production symptom.
