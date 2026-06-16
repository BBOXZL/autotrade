import tempfile
import unittest
from pathlib import Path

from autotrade.kol_backtest_jobs import KOLBacktestJobManager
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


if __name__ == "__main__":
    unittest.main()
