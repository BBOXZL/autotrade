import json
import threading
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO
from urllib.request import urlopen
from pathlib import Path

from autotrade.adapters.ai import DeterministicAIParser
from autotrade.adapters.binance import BinanceUSDTMAdapter
from autotrade.adapters.discord import DiscordWebhookAdapter
from autotrade.config import AppConfig
from autotrade.models import ExecutionMode, KOLConfig, Role, TradeAction
from autotrade.service import CopyTradeService
from autotrade.state_store import StateStore
from autotrade.webui import WebUI


class FakeHTTPHandler:
    def __init__(self, handler_cls, method, path, body=None, headers=None):
        self.__class__ = type("BoundFakeHTTPHandler", (self.__class__, handler_cls), {})
        self.path = path
        encoded_body = json.dumps(body or {}).encode("utf-8")
        self.headers = dict(headers or {})
        self.headers["Content-Length"] = str(len(encoded_body))
        self.rfile = BytesIO(encoded_body)
        self.wfile = BytesIO()
        self.status = None
        self.response_headers = {}
        handler_cls.do_GET(self) if method == "GET" else handler_cls.do_POST(self)

    def send_response(self, status):
        self.status = status

    def send_header(self, key, value):
        self.response_headers[key] = value

    def end_headers(self):
        return None

    def send_error(self, status):
        self.status = status

    @property
    def json(self):
        return json.loads(self.wfile.getvalue().decode("utf-8"))


class FakeRawHTTPHandler:
    def __init__(self, handler_cls, method, path, raw_body, headers=None):
        self.__class__ = type("BoundFakeRawHTTPHandler", (self.__class__, handler_cls), {})
        self.path = path
        encoded_body = raw_body.encode("utf-8")
        self.headers = dict(headers or {})
        self.headers["Content-Length"] = str(len(encoded_body))
        self.rfile = BytesIO(encoded_body)
        self.wfile = BytesIO()
        self.status = None
        self.response_headers = {}
        handler_cls.do_GET(self) if method == "GET" else handler_cls.do_POST(self)

    def send_response(self, status):
        self.status = status

    def send_header(self, key, value):
        self.response_headers[key] = value

    def end_headers(self):
        return None

    def send_error(self, status):
        self.status = status

    @property
    def json(self):
        return json.loads(self.wfile.getvalue().decode("utf-8"))


class ReconciliationEngine:
    def __init__(self):
        self.calls = 0

    def reconcile_account_positions(self):
        self.calls += 1
        return {"updated": 0, "closed": 1, "failed": 0}


class FillReconciliationEngine:
    def __init__(self):
        self.calls = []

    def reconcile_action_fills(self, action_id):
        self.calls.append(action_id)
        return {"orders_checked": 1, "fills": 2, "failed": 0, "realized_pnl": 8.5, "commission": 0.045}


class MissingFillActionEngine:
    def reconcile_action_fills(self, action_id):
        raise KeyError(action_id)


class FakeHistoryBacktestRunner:
    def __init__(self):
        self.calls = []

    def refresh_kol_backtest(self, kol_id, days=30):
        self.calls.append({"kol_id": kol_id, "days": days})
        return {
            "backtest_id": "bt_discord_30d_kol_alpha",
            "name": "Alpha KOL Discord 30天历史回测",
            "source": "discord://channel/channel-alpha?days=30",
            "fee_rate": 0.0004,
            "slippage_rate": 0.0002,
            "summary": {"trades": 1, "wins": 1, "losses": 0, "net_pnl": 9.5},
            "result": {
                "kol_id": kol_id,
                "channel_id": "channel-alpha",
                "messages_total": 2,
                "signals_parsed": 1,
                "trades": [
                    {
                        "signal_id": "sig-history-1",
                        "kol_id": kol_id,
                        "symbol": "BTCUSDT",
                        "side": "LONG",
                        "exit_reason": "TAKE_PROFIT",
                        "net_pnl": 9.5,
                    }
                ],
            },
            "created_at": "2026-06-16T00:00:00+00:00",
        }


class AdapterAndWebUITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "autotrade.sqlite3"
        self.store = StateStore(self.db_path)
        self.service = CopyTradeService(self.store)
        self.store.upsert_kol_config(
            KOLConfig(
                kol_id="kol-alpha",
                channel_id="channel-alpha",
                name="Alpha KOL",
                enabled=True,
                execution_mode=ExecutionMode.AUTO,
                max_loss_per_trade=50.0,
            )
        )

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_discord_webhook_adapter_normalizes_payload_and_uses_service_chain(self):
        adapter = DiscordWebhookAdapter(self.service)
        result = adapter.handle_payload(
            {
                "id": "discord-msg-1",
                "channel_id": "channel-alpha",
                "author": {"username": "kol"},
                "content": "BTC long entry 100 sl 95 tp 110",
                "attachments": [{"url": "https://cdn.example/chart.png", "content_type": "image/png"}],
            }
        )

        self.assertTrue(result.accepted)
        self.assertEqual(result.raw_message.image_urls, ["https://cdn.example/chart.png"])
        self.assertEqual(result.trade_action.action_type, "OPEN")

    def test_ai_parser_returns_image_analysis_without_trade_action(self):
        parser = DeterministicAIParser()
        analysis = parser.parse_image(
            "https://cdn.example/chart.png",
            {
                "schema_version": 1,
                "symbol": "ETH",
                "side": "long",
                "entry": 2000,
                "sl": 1900,
                "tp": [2100, 2200],
                "confidence": 0.88,
            },
        )

        self.assertEqual(analysis["symbol"], "ETHUSDT")
        self.assertEqual(analysis["schema_version"], 1)
        self.assertEqual(analysis["side"], "LONG")
        self.assertEqual(analysis["entry_prices"], [2000.0])
        self.assertNotIn("trade_action", analysis)

    def test_binance_adapter_builds_signed_request_from_trade_action_only(self):
        adapter = BinanceUSDTMAdapter(api_key="key", api_secret="secret", testnet=True)
        action = TradeAction(
            action_id="act-1",
            signal_id="sig-1",
            raw_message_id="msg-1",
            kol_id="kol-alpha",
            symbol="BTCUSDT",
            action_type="OPEN",
            requested_by="SIGNAL",
            risk_amount=50.0,
            calculated_quantity=0.01,
        )

        request = adapter.build_order_request(action, side="BUY", order_type="MARKET")

        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["url"], "https://testnet.binancefuture.com/fapi/v1/order")
        self.assertEqual(request["headers"]["X-MBX-APIKEY"], "key")
        self.assertIn("signature=", request["body"])
        self.assertIn("symbol=BTCUSDT", request["body"])
        self.assertNotIn("secret", repr(request))

    def test_webui_exposes_audit_positions_stats_and_enforces_readonly_post(self):
        self.service.process_discord_message(
            message_id="msg-webui",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        handler = WebUI(self.store, self.service).make_handler()

        positions = FakeHTTPHandler(handler, "GET", "/api/positions")
        stats = FakeHTTPHandler(handler, "GET", "/api/stats?kol_id=kol-alpha")
        trace = FakeHTTPHandler(handler, "GET", "/api/audit")
        denied = FakeHTTPHandler(
            handler,
            "POST",
            "/api/emergency-stop",
            {"reason": "readonly should fail"},
            headers={"X-Role": Role.READONLY, "Content-Length": "34"},
        )

        self.assertEqual(positions.status, 200)
        self.assertEqual(len(positions.json["positions"]), 1)
        self.assertEqual(stats.json["kol_id"], "kol-alpha")
        self.assertIn("actions", trace.json)
        self.assertEqual(denied.status, 403)

    def test_webui_exposes_kol_backtest_summary_api(self):
        signal = self.service.process_discord_message(
            message_id="msg-webui-kol-backtest",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        ).signal
        self.store.save_backtest_result(
            name="alpha history",
            source="tests/fixtures/alpha.json",
            fee_rate=0.001,
            slippage_rate=0.0005,
            result={
                "summary": {"trades": 1, "wins": 1, "losses": 0, "net_pnl": 9.5},
                "trades": [
                    {
                        "signal_id": signal.signal_id,
                        "symbol": "BTCUSDT",
                        "side": "LONG",
                        "exit_reason": "TAKE_PROFIT",
                        "net_pnl": 9.5,
                    }
                ],
            },
        )
        handler = WebUI(self.store, self.service).make_handler()

        response = FakeHTTPHandler(handler, "GET", "/api/kol/backtest-summary?kol_id=kol-alpha")

        self.assertEqual(response.status, 200)
        self.assertEqual(response.json["kol_id"], "kol-alpha")
        self.assertEqual(response.json["backtests"][0]["name"], "alpha history")
        self.assertEqual(response.json["backtests"][0]["win_rate"], 100.0)

    def test_webui_readonly_cannot_inject_discord_message(self):
        handler = WebUI(self.store, self.service).make_handler()

        denied = FakeHTTPHandler(
            handler,
            "POST",
            "/api/message",
            {
                "message_id": "msg-webui-readonly-inject",
                "channel_id": "channel-alpha",
                "content": "BTC long entry 100 sl 95 tp 110",
            },
            headers={"X-Role": Role.READONLY},
        )

        self.assertEqual(denied.status, 403)
        self.assertEqual(denied.json["error"], "ADMIN_REQUIRED")
        self.assertEqual(self.store.count_trade_actions(), 0)
        self.assertEqual(self.store.get_active_positions(), [])

    def test_webui_admin_message_injection_requires_confirmation(self):
        handler = WebUI(self.store, self.service).make_handler()
        payload = {
            "message_id": "msg-webui-admin-inject-confirm",
            "channel_id": "channel-alpha",
            "content": "BTC long entry 100 sl 95 tp 110",
        }

        unconfirmed = FakeHTTPHandler(
            handler,
            "POST",
            "/api/message",
            payload,
            headers={"X-Role": Role.ADMIN},
        )
        accepted = FakeHTTPHandler(
            handler,
            "POST",
            "/api/message",
            {**payload, "confirmed": True},
            headers={"X-Role": Role.ADMIN},
        )

        self.assertEqual(unconfirmed.status, 403)
        self.assertEqual(unconfirmed.json["error"], "SECOND_CONFIRMATION_REQUIRED")
        self.assertEqual(accepted.status, 200)
        self.assertTrue(accepted.json["accepted"])
        self.assertEqual(self.store.count_trade_actions(), 1)

    def test_webui_audit_includes_orders_notifications_and_audit_logs(self):
        self.service.process_discord_message(
            message_id="msg-webui-audit-full",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        handler = WebUI(self.store, self.service).make_handler()

        trace = FakeHTTPHandler(handler, "GET", "/api/audit")

        self.assertEqual(trace.status, 200)
        self.assertIn("orders", trace.json)
        self.assertIn("notifications", trace.json)
        self.assertIn("audit_logs", trace.json)
        self.assertEqual(trace.json["orders"][0]["order_type"], "SIMULATED_OPEN")
        self.assertEqual(trace.json["orders"][0]["response"]["mode"], "SIMULATED")
        self.assertTrue(any(row["event_type"] == "TRADE_ACTION_EXECUTED" for row in trace.json["audit_logs"]))
        self.assertTrue(any(row["event_type"] == "TRADE_ACTION_EXECUTED" for row in trace.json["notifications"]))

    def test_webui_admin_review_and_manual_close_endpoints(self):
        self.store.upsert_kol_config(
            KOLConfig(
                kol_id="kol-alpha",
                channel_id="channel-alpha",
                name="Alpha KOL",
                enabled=True,
                execution_mode=ExecutionMode.REVIEW,
                max_loss_per_trade=50.0,
            )
        )
        pending = self.service.process_discord_message(
            message_id="msg-webui-review",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        handler = WebUI(self.store, self.service).make_handler()

        approve = FakeHTTPHandler(
            handler,
            "POST",
            "/api/signals/approve",
            {"signal_id": pending.signal.signal_id, "confirmed": True},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )
        position_id = approve.json["action"]["position_id"]
        cancel = FakeHTTPHandler(
            handler,
            "POST",
            "/api/positions/cancel-orders",
            {"position_id": position_id, "confirmed": True},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )
        close = FakeHTTPHandler(
            handler,
            "POST",
            "/api/positions/close",
            {"position_id": position_id, "confirmed": True},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )
        delete_audit = FakeHTTPHandler(
            handler,
            "POST",
            "/api/audit/delete",
            {"reason": "test cleanup", "confirmed": True},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )

        self.assertEqual(approve.status, 200)
        self.assertEqual(approve.json["action"]["requested_by"], "WEBUI")
        self.assertEqual(close.status, 200)
        self.assertEqual(close.json["action"]["action_type"], "CLOSE_FULL")
        self.assertEqual(cancel.status, 200)
        self.assertEqual(cancel.json["action"]["action_type"], "CANCEL_ENTRY")
        self.assertEqual(delete_audit.status, 200)
        self.assertGreater(delete_audit.json["deleted_count"], 0)

    def test_webui_sensitive_operations_require_explicit_confirmation(self):
        handler = WebUI(self.store, self.service).make_handler()
        opened = self.service.process_discord_message(
            message_id="msg-webui-confirmation-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        position_id = opened.trade_action.position_id
        actions_before = self.store.count_trade_actions()

        close = FakeHTTPHandler(
            handler,
            "POST",
            "/api/positions/close",
            {"position_id": position_id},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )
        cancel = FakeHTTPHandler(
            handler,
            "POST",
            "/api/positions/cancel-orders",
            {"position_id": position_id},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )
        disable = FakeHTTPHandler(
            handler,
            "POST",
            "/api/kol/enabled",
            {"kol_id": "kol-alpha", "enabled": False},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )
        emergency = FakeHTTPHandler(
            handler,
            "POST",
            "/api/emergency-stop",
            {"reason": "missing explicit confirmation"},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )
        resume = FakeHTTPHandler(
            handler,
            "POST",
            "/api/emergency-stop/resume",
            {"reason": "missing explicit confirmation"},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )

        self.assertEqual(close.status, 403)
        self.assertEqual(cancel.status, 403)
        self.assertEqual(disable.status, 403)
        self.assertEqual(emergency.status, 403)
        self.assertEqual(resume.status, 403)
        self.assertEqual(close.json["error"], "SECOND_CONFIRMATION_REQUIRED")
        self.assertEqual(cancel.json["error"], "SECOND_CONFIRMATION_REQUIRED")
        self.assertEqual(disable.json["error"], "SECOND_CONFIRMATION_REQUIRED")
        self.assertEqual(emergency.json["error"], "SECOND_CONFIRMATION_REQUIRED")
        self.assertEqual(resume.json["error"], "SECOND_CONFIRMATION_REQUIRED")
        self.assertEqual(self.store.count_trade_actions(), actions_before)
        self.assertEqual(self.store.count_active_positions("kol-alpha", "BTCUSDT"), 1)
        self.assertTrue(self.store.get_kol_config("kol-alpha").enabled)
        self.assertEqual(self.store.get_system_state("emergency_stop", "false"), "false")

    def test_webui_admin_can_resume_emergency_stop_and_readonly_cannot(self):
        self.store.set_system_state("emergency_stop", "true")
        handler = WebUI(self.store, self.service).make_handler()

        denied = FakeHTTPHandler(
            handler,
            "POST",
            "/api/emergency-stop/resume",
            {"reason": "readonly resume", "confirmed": True},
            headers={"X-Role": Role.READONLY, "Content-Length": "2"},
        )
        resumed = FakeHTTPHandler(
            handler,
            "POST",
            "/api/emergency-stop/resume",
            {"reason": "post-drill recovery", "confirmed": True},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )

        self.assertEqual(denied.status, 403)
        self.assertEqual(denied.json["error"], "ADMIN_REQUIRED")
        self.assertEqual(resumed.status, 200)
        self.assertEqual(resumed.json["status"], "EMERGENCY_STOP_CLEARED")
        self.assertEqual(self.store.get_system_state("emergency_stop", "false"), "false")
        self.assertTrue(any(row["event_type"] == "EMERGENCY_STOP_CLEARED" for row in self.store.iter_audit_logs()))
        self.assertTrue(any(row["event_type"] == "EMERGENCY_STOP_CLEARED" for row in self.store.iter_notifications()))

    def test_webui_admin_can_manage_kol_config_and_readonly_cannot(self):
        handler = WebUI(self.store, self.service).make_handler()
        payload = {
            "kol_id": "kol-gamma",
            "channel_id": "channel-gamma",
            "name": "Gamma KOL",
            "enabled": True,
            "execution_mode": ExecutionMode.REVIEW,
            "max_loss_per_trade": 75,
            "default_sl_percent": 0.04,
            "rr_template": [1.25, 2.5],
            "min_confidence": 0.82,
            "max_active_positions": 3,
            "min_quantity": 0.001,
            "min_notional": 20,
            "confirmed": True,
        }

        denied = FakeHTTPHandler(
            handler,
            "POST",
            "/api/kol/config",
            payload,
            headers={"X-Role": Role.READONLY, "Content-Length": "2"},
        )
        saved = FakeHTTPHandler(
            handler,
            "POST",
            "/api/kol/config",
            payload,
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )
        listed = FakeHTTPHandler(handler, "GET", "/api/kol/configs")

        self.assertEqual(denied.status, 403)
        self.assertEqual(saved.status, 200)
        self.assertEqual(saved.json["config"]["kol_id"], "kol-gamma")
        self.assertEqual(saved.json["config"]["rr_template"], [1.25, 2.5])
        self.assertTrue(any(row["kol_id"] == "kol-gamma" for row in listed.json["configs"]))

    def test_webui_kol_config_accepts_comma_separated_rr_template_from_form(self):
        handler = WebUI(self.store, self.service).make_handler()

        saved = FakeHTTPHandler(
            handler,
            "POST",
            "/api/kol/config",
            {
                "kol_id": "kol-form",
                "channel_id": "channel-form",
                "name": "Form KOL",
                "enabled": True,
                "execution_mode": ExecutionMode.AUTO,
                "max_loss_per_trade": 75,
                "default_sl_percent": 0.04,
                "rr_template": "1.25,2.5",
                "confirmed": True,
            },
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )

        self.assertEqual(saved.status, 200)
        self.assertEqual(saved.json["config"]["rr_template"], [1.25, 2.5])

    def test_webui_kol_enablement_missing_config_returns_rejection(self):
        handler = WebUI(self.store, self.service).make_handler()

        response = FakeHTTPHandler(
            handler,
            "POST",
            "/api/kol/enabled",
            {"kol_id": "missing-kol", "enabled": False, "confirmed": True},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )

        self.assertEqual(response.status, 200)
        self.assertFalse(response.json["accepted"])
        self.assertEqual(response.json["reject_reason"], "KOL_CONFIG_NOT_FOUND")
        self.assertTrue(any(row["event_type"] == "KOL_ENABLEMENT_REJECTED" for row in self.store.iter_audit_logs()))
        self.assertTrue(any(row["event_type"] == "KOL_ENABLEMENT_REJECTED" for row in self.store.iter_notifications()))

    def test_webui_exposes_saved_backtest_results_readonly(self):
        saved = self.store.save_backtest_result(
            name="webui-backtest",
            source="data/signals.json",
            fee_rate=0.001,
            slippage_rate=0.0005,
            result={
                "summary": {"trades": 1, "wins": 1, "losses": 0, "net_pnl": 12.5},
                "trades": [{"signal_id": "sig-webui-backtest", "exit_reason": "TAKE_PROFIT"}],
            },
        )
        handler = WebUI(self.store, self.service).make_handler()

        backtests = FakeHTTPHandler(handler, "GET", "/api/backtests", headers={"X-Role": Role.READONLY})
        audit = FakeHTTPHandler(handler, "GET", "/api/audit", headers={"X-Role": Role.READONLY})

        self.assertEqual(backtests.status, 200)
        self.assertEqual(backtests.json["backtests"][0]["backtest_id"], saved["backtest_id"])
        self.assertEqual(backtests.json["backtests"][0]["summary"]["net_pnl"], 12.5)
        self.assertEqual(audit.status, 200)
        self.assertEqual(audit.json["backtests"][0]["name"], "webui-backtest")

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
        webui = WebUI(self.store, self.service)
        job = self.store.create_kol_backtest_job(
            kol_id="kol-alpha",
            days=30,
            requested_by="ADMIN",
            status="RUNNING",
            progress="正在执行",
        )
        handler = webui.make_handler()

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

    def test_webui_invalid_json_post_returns_400_instead_of_dropping_connection(self):
        handler = WebUI(self.store, self.service).make_handler()

        response = FakeRawHTTPHandler(
            handler,
            "POST",
            "/api/kol/backtest-refresh",
            "{invalid-json",
            headers={"X-Role": Role.ADMIN},
        )

        self.assertEqual(response.status, 400)
        self.assertEqual(response.json["error"], "INVALID_JSON_BODY")

    def test_webui_accepts_utf8_bom_json_posts_from_windows_tools(self):
        handler = WebUI(
            self.store,
            self.service,
            config=AppConfig(discord_token="discord-token"),
            history_backtest_runner_factory=lambda store, config: FakeHistoryBacktestRunner(),
        ).make_handler()

        response = FakeRawHTTPHandler(
            handler,
            "POST",
            "/api/kol/backtest-refresh",
            '\ufeff{"kol_id":"kol-alpha","days":30,"confirmed":false}',
            headers={"X-Role": Role.ADMIN},
        )

        self.assertEqual(response.status, 403)
        self.assertEqual(response.json["error"], "SECOND_CONFIRMATION_REQUIRED")

    def test_webui_admin_can_evaluate_risk_metrics_and_readonly_cannot(self):
        handler = WebUI(self.store, self.service).make_handler()
        payload = {
            "metrics": {
                "binance_api_errors": 12,
                "binance_api_error_limit": 10,
            }
        }

        denied = FakeHTTPHandler(
            handler,
            "POST",
            "/api/risk/evaluate",
            payload,
            headers={"X-Role": Role.READONLY, "Content-Length": "2"},
        )
        evaluated = FakeHTTPHandler(
            handler,
            "POST",
            "/api/risk/evaluate",
            payload,
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )

        self.assertEqual(denied.status, 403)
        self.assertEqual(evaluated.status, 200)
        self.assertEqual(evaluated.json["triggered_count"], 1)
        self.assertEqual(self.store.active_circuit_breakers()[0]["reason"], "BINANCE_API_ERROR_SPIKE")

    def test_webui_admin_can_evaluate_collected_runtime_metrics(self):
        self.service.process_discord_message(
            message_id="msg-webui-runtime-conflict",
            channel_id="channel-alpha",
            author="kol",
            content="ETH long entry 1000 sl 950 tp 1100",
            image_analysis={
                "symbol": "ETHUSDT",
                "side": "SHORT",
                "entry_prices": [1000.0],
                "stop_loss": 1050.0,
                "take_profits": [900.0],
                "confidence": 0.90,
            },
        )
        handler = WebUI(self.store, self.service).make_handler()
        payload = {"limits": {"text_image_conflict_limit": 1}}

        denied = FakeHTTPHandler(
            handler,
            "POST",
            "/api/risk/evaluate",
            payload,
            headers={"X-Role": Role.READONLY, "Content-Length": "2"},
        )
        evaluated = FakeHTTPHandler(
            handler,
            "POST",
            "/api/risk/evaluate",
            payload,
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )

        self.assertEqual(denied.status, 403)
        self.assertEqual(evaluated.status, 200)
        self.assertEqual(evaluated.json["triggered_count"], 1)
        self.assertEqual(evaluated.json["metrics"]["text_image_conflicts"], 1.0)
        self.assertEqual(self.store.active_circuit_breakers()[0]["reason"], "TEXT_IMAGE_CONFLICT_SPIKE")

    def test_webui_runtime_metric_evaluation_accepts_configurable_window(self):
        now = datetime.now(timezone.utc)
        old = now - timedelta(hours=2)
        recent = now - timedelta(minutes=10)
        self.store.add_notification("ntf-window-old", "BINANCE_ERROR", "act-old", {"symbol": "BTCUSDT"})
        self.store.add_notification("ntf-window-recent", "BINANCE_ERROR", "act-recent", {"symbol": "ETHUSDT"})
        self.store.conn.execute(
            "UPDATE notifications SET created_at = ? WHERE notification_id = ?",
            (old.isoformat(), "ntf-window-old"),
        )
        self.store.conn.execute(
            "UPDATE notifications SET created_at = ? WHERE notification_id = ?",
            (recent.isoformat(), "ntf-window-recent"),
        )
        self.store.conn.commit()
        handler = WebUI(self.store, self.service).make_handler()

        evaluated = FakeHTTPHandler(
            handler,
            "POST",
            "/api/risk/evaluate",
            {"limits": {"metric_window_minutes": 60, "binance_api_error_limit": 1}},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )

        self.assertEqual(evaluated.status, 200)
        self.assertEqual(evaluated.json["metrics"]["metric_window_minutes"], 60.0)
        self.assertEqual(evaluated.json["metrics"]["binance_api_errors"], 1.0)
        self.assertEqual(evaluated.json["triggered_count"], 1)

    def test_webui_runtime_risk_settings_can_be_persisted_by_admin_only(self):
        now = datetime.now(timezone.utc)
        old = now - timedelta(hours=2)
        recent = now - timedelta(minutes=10)
        self.store.add_notification("ntf-risk-settings-old", "BINANCE_ERROR", "act-old", {"symbol": "BTCUSDT"})
        self.store.add_notification("ntf-risk-settings-recent", "BINANCE_ERROR", "act-recent", {"symbol": "ETHUSDT"})
        self.store.conn.execute(
            "UPDATE notifications SET created_at = ? WHERE notification_id = ?",
            (old.isoformat(), "ntf-risk-settings-old"),
        )
        self.store.conn.execute(
            "UPDATE notifications SET created_at = ? WHERE notification_id = ?",
            (recent.isoformat(), "ntf-risk-settings-recent"),
        )
        self.store.conn.commit()
        handler = WebUI(self.store, self.service).make_handler()
        payload = {
            "settings": {
                "metric_window_minutes": 60,
                "binance_api_error_limit": 1,
                "account_daily_loss_limit": 125,
            },
            "confirmed": True,
        }

        denied = FakeHTTPHandler(
            handler,
            "POST",
            "/api/risk/settings",
            payload,
            headers={"X-Role": Role.READONLY, "Content-Length": "2"},
        )
        unconfirmed = FakeHTTPHandler(
            handler,
            "POST",
            "/api/risk/settings",
            {**payload, "confirmed": False},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )
        saved = FakeHTTPHandler(
            handler,
            "POST",
            "/api/risk/settings",
            payload,
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )
        listed = FakeHTTPHandler(handler, "GET", "/api/risk/settings", headers={"X-Role": Role.READONLY})
        evaluated = FakeHTTPHandler(
            handler,
            "POST",
            "/api/risk/evaluate",
            {},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )

        self.assertEqual(denied.status, 403)
        self.assertEqual(unconfirmed.status, 403)
        self.assertEqual(saved.status, 200)
        self.assertEqual(saved.json["settings"]["metric_window_minutes"], 60.0)
        self.assertEqual(saved.json["settings"]["binance_api_error_limit"], 1.0)
        self.assertNotIn("secret", repr(saved.json).lower())
        self.assertEqual(listed.status, 200)
        self.assertEqual(listed.json["settings"]["account_daily_loss_limit"], 125.0)
        self.assertEqual(evaluated.status, 200)
        self.assertEqual(evaluated.json["metrics"]["metric_window_minutes"], 60.0)
        self.assertEqual(evaluated.json["metrics"]["binance_api_errors"], 1.0)
        self.assertEqual(evaluated.json["triggered_count"], 1)

    def test_webui_admin_can_trigger_account_position_reconciliation_and_readonly_cannot(self):
        engine = ReconciliationEngine()
        service = CopyTradeService(self.store, execution_engine=engine)
        handler = WebUI(self.store, service).make_handler()

        denied = FakeHTTPHandler(
            handler,
            "POST",
            "/api/reconcile/binance-positions",
            {"confirmed": True},
            headers={"X-Role": Role.READONLY, "Content-Length": "2"},
        )
        reconciled = FakeHTTPHandler(
            handler,
            "POST",
            "/api/reconcile/binance-positions",
            {"confirmed": True},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )

        self.assertEqual(denied.status, 403)
        self.assertEqual(reconciled.status, 200)
        self.assertEqual(reconciled.json["closed"], 1)
        self.assertEqual(engine.calls, 1)

    def test_webui_admin_can_trigger_fill_reconciliation_and_readonly_cannot(self):
        engine = FillReconciliationEngine()
        service = CopyTradeService(self.store, execution_engine=engine)
        handler = WebUI(self.store, service).make_handler()

        denied = FakeHTTPHandler(
            handler,
            "POST",
            "/api/reconcile/binance-fills",
            {"action_id": "act-fill-1", "confirmed": True},
            headers={"X-Role": Role.READONLY, "Content-Length": "2"},
        )
        unconfirmed = FakeHTTPHandler(
            handler,
            "POST",
            "/api/reconcile/binance-fills",
            {"action_id": "act-fill-1", "confirmed": False},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )
        reconciled = FakeHTTPHandler(
            handler,
            "POST",
            "/api/reconcile/binance-fills",
            {"action_id": "act-fill-1", "confirmed": True},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )

        self.assertEqual(denied.status, 403)
        self.assertEqual(unconfirmed.status, 403)
        self.assertEqual(reconciled.status, 200)
        self.assertEqual(reconciled.json["fills"], 2)
        self.assertEqual(engine.calls, ["act-fill-1"])

    def test_webui_account_reconciliation_unavailable_returns_error_with_audit(self):
        handler = WebUI(self.store, self.service).make_handler()

        response = FakeHTTPHandler(
            handler,
            "POST",
            "/api/reconcile/binance-positions",
            {"confirmed": True},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )

        self.assertEqual(response.status, 400)
        self.assertEqual(response.json["error"], "ACCOUNT_POSITION_RECONCILIATION_UNAVAILABLE")
        self.assertTrue(
            any(row["event_type"] == "ACCOUNT_POSITION_RECONCILIATION_REJECTED" for row in self.store.iter_audit_logs())
        )
        self.assertTrue(
            any(row["event_type"] == "ACCOUNT_POSITION_RECONCILIATION_REJECTED" for row in self.store.iter_notifications())
        )

    def test_webui_fill_reconciliation_unavailable_returns_error_with_audit(self):
        handler = WebUI(self.store, self.service).make_handler()

        response = FakeHTTPHandler(
            handler,
            "POST",
            "/api/reconcile/binance-fills",
            {"action_id": "act-fill-unavailable", "confirmed": True},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )

        self.assertEqual(response.status, 400)
        self.assertEqual(response.json["error"], "BINANCE_FILL_RECONCILIATION_UNAVAILABLE")
        self.assertTrue(
            any(row["event_type"] == "BINANCE_FILL_RECONCILIATION_REJECTED" for row in self.store.iter_audit_logs())
        )
        self.assertTrue(
            any(row["event_type"] == "BINANCE_FILL_RECONCILIATION_REJECTED" for row in self.store.iter_notifications())
        )

    def test_webui_fill_reconciliation_missing_action_returns_error_with_audit(self):
        service = CopyTradeService(self.store, execution_engine=MissingFillActionEngine())
        handler = WebUI(self.store, service).make_handler()

        response = FakeHTTPHandler(
            handler,
            "POST",
            "/api/reconcile/binance-fills",
            {"action_id": "act-webui-missing-fill", "confirmed": True},
            headers={"X-Role": Role.ADMIN, "Content-Length": "2"},
        )

        self.assertEqual(response.status, 400)
        self.assertEqual(response.json["error"], "'act-webui-missing-fill'")
        audit = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertEqual(audit[-1]["event_type"], "BINANCE_FILL_RECONCILIATION_REJECTED")
        self.assertEqual(audit[-1]["details"]["reason"], "TRADE_ACTION_NOT_FOUND")
        self.assertEqual(notifications[-1]["event_type"], "BINANCE_FILL_RECONCILIATION_REJECTED")
        self.assertEqual(notifications[-1]["payload"]["reason"], "TRADE_ACTION_NOT_FOUND")

    def test_webui_exposes_readonly_operational_status(self):
        self.service.record_circuit_breaker("BINANCE_API_ERROR_SPIKE", "binance_api_errors", 12, 10)
        self.store.record_realized_pnl(
            pnl_id="pnl-webui-ops-loss",
            kol_id="kol-alpha",
            symbol="BTCUSDT",
            source_action_id="act-webui-ops-loss",
            realized_pnl=-12.0,
        )
        handler = WebUI(self.store, self.service).make_handler()

        response = FakeHTTPHandler(handler, "GET", "/api/ops/status", headers={"X-Role": Role.READONLY})

        self.assertEqual(response.status, 200)
        self.assertEqual(response.json["status"], "critical")
        self.assertEqual(response.json["safety"]["active_circuit_breakers"], 1)
        self.assertIn("recent_notifications", response.json)
        self.assertEqual(response.json["risk_metrics"]["account_daily_loss"], 12.0)
        self.assertEqual(response.json["risk_metrics"]["kol_daily_loss"], 12.0)

    def test_webui_exposes_prometheus_metrics_without_secret_values(self):
        self.service.record_circuit_breaker("BINANCE_API_ERROR_SPIKE", "binance_api_errors", 12, 10)
        self.store.record_realized_pnl(
            pnl_id="pnl-webui-prom-loss",
            kol_id="kol-alpha",
            symbol="BTCUSDT",
            source_action_id="act-webui-prom-loss",
            realized_pnl=-12.0,
        )
        self.store.add_notification(
            "ntf-webui-prom-secret",
            "BINANCE_ERROR",
            "act-prom-secret",
            {"api_secret": "plain-secret", "symbol": "BTCUSDT"},
        )
        handler = WebUI(self.store, self.service).make_handler()

        response = FakeHTTPHandler(handler, "GET", "/metrics", headers={"X-Role": Role.READONLY})
        text = response.wfile.getvalue().decode("utf-8")

        self.assertEqual(response.status, 200)
        self.assertEqual(response.response_headers["Content-Type"], "text/plain; version=0.0.4; charset=utf-8")
        self.assertIn("autotrade_status{status=\"critical\"} 1", text)
        self.assertIn("autotrade_active_circuit_breakers 1", text)
        self.assertIn('autotrade_runtime_risk_metric{metric="account_daily_loss"} 12.0', text)
        self.assertIn('autotrade_runtime_risk_setting{setting="account_daily_loss_limit"}', text)
        self.assertNotIn("plain-secret", text)
        self.assertNotIn("api_secret", text)

    def test_webui_health_uses_injected_config(self):
        db_path = str(self.db_path)
        handler = WebUI(
            self.store,
            self.service,
            config=AppConfig(environment="dev", database_path=db_path),
        ).make_handler()

        response = FakeHTTPHandler(handler, "GET", "/health", headers={"X-Role": Role.READONLY})

        self.assertEqual(response.status, 200)
        self.assertEqual(response.json["checks"]["config"]["public"]["database_path"], db_path)

    def test_webui_system_config_is_redacted_and_persisted_by_admin_only(self):
        env_path = Path(self.tmp.name) / ".env"
        env_path.write_text(
            "\n".join(
                [
                    "APP_ENV=dev",
                    "DATABASE_PATH=data/original.sqlite3",
                    "BINANCE_TESTNET=true",
                    "BINANCE_API_KEY=old-binance-key",
                    "BINANCE_API_SECRET=old-binance-secret",
                    "DISCORD_TOKEN=old-discord-token",
                    "DISCORD_WEBHOOK_URL=https://discord.example/old",
                    "AI_API_KEY=old-ai-key",
                    "AI_BASE_URL=https://llm.old/v1/chat/completions",
                    "AI_MODEL=old-text-model",
                    "AI_VISION_API_KEY=old-vision-key",
                    "AI_VISION_BASE_URL=https://vision.old/v1/chat/completions",
                    "AI_VISION_MODEL=old-vision-model",
                    "AI_LEARNING_API_KEY=old-learning-key",
                    "AI_LEARNING_BASE_URL=https://learning.old/v1/chat/completions",
                    "AI_LEARNING_MODEL=old-learning-model",
                    "AI_LEARNING_ENABLED=false",
                    "AI_LEARNING_MODE=suggest_only",
                    "AI_MAX_ATTEMPTS=2",
                    "AI_BACKOFF_SECONDS=0.5",
                ]
            ),
            encoding="utf-8",
        )
        ui = WebUI(
            self.store,
            self.service,
            config=AppConfig(
                environment="dev",
                database_path="data/original.sqlite3",
                binance_api_key="old-binance-key",
                binance_api_secret="old-binance-secret",
                discord_token="old-discord-token",
                discord_webhook_url="https://discord.example/old",
                ai_api_key="old-ai-key",
                ai_base_url="https://llm.old/v1/chat/completions",
                ai_model="old-text-model",
                ai_vision_api_key="old-vision-key",
                ai_vision_base_url="https://vision.old/v1/chat/completions",
                ai_vision_model="old-vision-model",
                ai_learning_api_key="old-learning-key",
                ai_learning_base_url="https://learning.old/v1/chat/completions",
                ai_learning_model="old-learning-model",
                ai_learning_enabled=False,
                ai_learning_mode="suggest_only",
                ai_max_attempts=2,
                ai_backoff_seconds=0.5,
            ),
            env_path=env_path,
        )
        handler = ui.make_handler()

        current = FakeHTTPHandler(handler, "GET", "/api/system/config", headers={"X-Role": Role.READONLY})
        denied = FakeHTTPHandler(
            handler,
            "POST",
            "/api/system/config",
            {"config": {"AI_MODEL": "denied-model"}, "confirmed": True},
            headers={"X-Role": Role.READONLY},
        )
        unconfirmed = FakeHTTPHandler(
            handler,
            "POST",
            "/api/system/config",
            {"config": {"AI_MODEL": "unconfirmed-model"}, "confirmed": False},
            headers={"X-Role": Role.ADMIN},
        )
        saved = FakeHTTPHandler(
            handler,
            "POST",
            "/api/system/config",
            {
                "config": {
                    "APP_ENV": "prod",
                    "DATABASE_PATH": "data/live.sqlite3",
                    "BINANCE_TESTNET": False,
                    "BINANCE_API_KEY": "",
                    "AI_BASE_URL": "https://llm.new/v1/chat/completions",
                    "AI_MODEL": "new-text-model",
                    "AI_VISION_API_KEY": "",
                    "AI_VISION_BASE_URL": "https://vision.new/v1/chat/completions",
                    "AI_VISION_MODEL": "new-vision-model",
                    "AI_LEARNING_API_KEY": "",
                    "AI_LEARNING_BASE_URL": "https://learning.new/v1/chat/completions",
                    "AI_LEARNING_MODEL": "new-learning-model",
                    "AI_LEARNING_ENABLED": True,
                    "AI_LEARNING_MODE": "suggest_only",
                    "AI_MAX_ATTEMPTS": 4,
                    "AI_BACKOFF_SECONDS": 1.25,
                },
                "confirmed": True,
            },
            headers={"X-Role": Role.ADMIN},
        )

        self.assertEqual(current.status, 200)
        self.assertEqual(current.json["config"]["ai_model"], "old-text-model")
        self.assertEqual(current.json["config"]["secrets"]["ai_api_key"], "configured")
        self.assertEqual(current.json["config"]["secrets"]["ai_vision_api_key"], "configured")
        self.assertEqual(current.json["config"]["secrets"]["ai_learning_api_key"], "configured")
        self.assertEqual(current.json["config"]["ai_learning_model"], "old-learning-model")
        self.assertFalse(current.json["config"]["ai_learning_enabled"])
        self.assertNotIn("old-ai-key", repr(current.json))
        self.assertNotIn("old-vision-key", repr(current.json))
        self.assertNotIn("old-learning-key", repr(current.json))
        self.assertEqual(denied.status, 403)
        self.assertEqual(denied.json["error"], "ADMIN_REQUIRED")
        self.assertEqual(unconfirmed.status, 403)
        self.assertEqual(unconfirmed.json["error"], "SECOND_CONFIRMATION_REQUIRED")
        self.assertEqual(saved.status, 200)
        self.assertEqual(saved.json["config"]["ai_base_url"], "https://llm.new/v1/chat/completions")
        self.assertEqual(saved.json["config"]["ai_model"], "new-text-model")
        self.assertEqual(saved.json["config"]["ai_vision_base_url"], "https://vision.new/v1/chat/completions")
        self.assertEqual(saved.json["config"]["ai_vision_model"], "new-vision-model")
        self.assertEqual(saved.json["config"]["ai_learning_base_url"], "https://learning.new/v1/chat/completions")
        self.assertEqual(saved.json["config"]["ai_learning_model"], "new-learning-model")
        self.assertTrue(saved.json["config"]["ai_learning_enabled"])
        self.assertEqual(saved.json["config"]["ai_learning_mode"], "suggest_only")
        self.assertEqual(saved.json["config"]["secrets"]["ai_api_key"], "configured")
        self.assertEqual(saved.json["config"]["secrets"]["ai_vision_api_key"], "configured")
        self.assertEqual(saved.json["config"]["secrets"]["ai_learning_api_key"], "configured")
        self.assertNotIn("old-ai-key", repr(saved.json))
        self.assertNotIn("old-vision-key", repr(saved.json))
        self.assertNotIn("old-learning-key", repr(saved.json))
        text = env_path.read_text(encoding="utf-8")
        self.assertIn("APP_ENV=prod", text)
        self.assertIn("DATABASE_PATH=data/live.sqlite3", text)
        self.assertIn("BINANCE_TESTNET=false", text)
        self.assertIn("AI_BASE_URL=https://llm.new/v1/chat/completions", text)
        self.assertIn("AI_MODEL=new-text-model", text)
        self.assertIn("AI_VISION_API_KEY=old-vision-key", text)
        self.assertIn("AI_VISION_BASE_URL=https://vision.new/v1/chat/completions", text)
        self.assertIn("AI_VISION_MODEL=new-vision-model", text)
        self.assertIn("AI_LEARNING_API_KEY=old-learning-key", text)
        self.assertIn("AI_LEARNING_BASE_URL=https://learning.new/v1/chat/completions", text)
        self.assertIn("AI_LEARNING_MODEL=new-learning-model", text)
        self.assertIn("AI_LEARNING_ENABLED=true", text)
        self.assertIn("AI_LEARNING_MODE=suggest_only", text)
        self.assertIn("AI_MAX_ATTEMPTS=4", text)
        self.assertIn("AI_BACKOFF_SECONDS=1.25", text)
        self.assertIn("BINANCE_API_KEY=old-binance-key", text)
        self.assertEqual(ui.config.ai_model, "new-text-model")
        self.assertEqual(ui.config.ai_vision_model, "new-vision-model")
        self.assertEqual(ui.config.ai_learning_model, "new-learning-model")

    def test_webui_ai_learning_suggestions_are_read_only_and_require_confirmation(self):
        self.store.record_realized_pnl(
            pnl_id="pnl-ai-learning-win",
            kol_id="kol-alpha",
            symbol="BTCUSDT",
            source_action_id="act-ai-learning-win",
            realized_pnl=25.0,
        )
        self.store.record_realized_pnl(
            pnl_id="pnl-ai-learning-loss",
            kol_id="kol-alpha",
            symbol="ETHUSDT",
            source_action_id="act-ai-learning-loss",
            realized_pnl=-10.0,
        )
        ui = WebUI(
            self.store,
            self.service,
            config=AppConfig(
                ai_learning_api_key="learning-secret",
                ai_learning_model="learning-model",
                ai_learning_enabled=True,
                ai_learning_mode="suggest_only",
            ),
        )
        handler = ui.make_handler()

        response = FakeHTTPHandler(handler, "GET", "/api/ai-learning/suggestions?kol_id=kol-alpha")

        self.assertEqual(response.status, 200)
        self.assertEqual(response.json["kol_id"], "kol-alpha")
        self.assertEqual(response.json["mode"], "suggest_only")
        self.assertTrue(response.json["requires_confirmation"])
        self.assertEqual(response.json["model"], "learning-model")
        self.assertTrue(response.json["suggestions"])
        self.assertNotIn("learning-secret", repr(response.json))

    def test_webui_threaded_http_server_can_render_dashboard(self):
        server = WebUI(self.store, self.service).create_server("127.0.0.1", 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:  # noqa: S310 - local test server
                html = response.read().decode("utf-8")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

        self.assertIn("配置中心", html)
        self.assertIn("运行状态", html)


if __name__ == "__main__":
    unittest.main()
