import tempfile
import unittest
from pathlib import Path

from autotrade.adapters.binance import BinanceUSDTMAdapter
from autotrade.backtest import BacktestEngine
from autotrade.config import AppConfig, load_config_from_env
from autotrade.discord_gateway import DISCORD_GATEWAY_STATE_KEY
from autotrade.health import HealthChecker
from autotrade.models import ExecutionMode, KOLConfig, Role
from autotrade.notifier import NotificationDispatcher
from autotrade.ops import BINANCE_USER_DATA_STREAM_STATE_KEY
from autotrade.replay import ReplayEngine
from autotrade.service import CopyTradeService
from autotrade.state_store import StateStore
from autotrade.statistics import StatisticsEngine


class MVPFoundationTests(unittest.TestCase):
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

    def test_text_signal_executes_as_trade_action_with_audit_trace(self):
        result = self.service.process_discord_message(
            message_id="msg-001",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110 5x",
        )

        self.assertTrue(result.accepted)
        self.assertEqual(result.signal.symbol, "BTCUSDT")
        self.assertEqual(result.signal.status, "EXECUTED")
        self.assertEqual(result.trade_action.action_type, "OPEN")
        self.assertEqual(result.trade_action.status, "EXECUTED")
        self.assertGreater(result.trade_action.calculated_quantity, 0)

        trace = self.store.get_action_trace(result.trade_action.action_id)
        self.assertEqual(trace["raw_message"]["message_id"], "msg-001")
        self.assertEqual(trace["signal"]["signal_id"], result.signal.signal_id)
        self.assertEqual(trace["action"]["action_id"], result.trade_action.action_id)
        self.assertEqual(len(trace["orders"]), 1)

    def test_disabled_kol_is_rejected_before_parsing_or_execution(self):
        self.store.upsert_kol_config(
            KOLConfig(
                kol_id="kol-alpha",
                channel_id="channel-alpha",
                name="Alpha KOL",
                enabled=False,
                execution_mode=ExecutionMode.AUTO,
                max_loss_per_trade=50.0,
            )
        )

        result = self.service.process_discord_message(
            message_id="msg-disabled",
            channel_id="channel-alpha",
            author="kol",
            content="ETH long entry 1000 sl 950 tp 1100",
        )

        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "KOL_DISABLED")
        self.assertIsNone(result.trade_action)
        self.assertEqual(self.store.count_trade_actions(), 0)

    def test_review_mode_stores_signal_without_execution(self):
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

        result = self.service.process_discord_message(
            message_id="msg-review",
            channel_id="channel-alpha",
            author="kol",
            content="SOL short entry 150 sl 160 tp 130",
        )

        self.assertTrue(result.accepted)
        self.assertEqual(result.signal.status, "PENDING_REVIEW")
        self.assertIsNone(result.trade_action)
        self.assertEqual(self.store.count_trade_actions(), 0)

    def test_pure_image_signal_can_execute_when_required_fields_exist(self):
        result = self.service.process_discord_message(
            message_id="msg-image",
            channel_id="channel-alpha",
            author="kol",
            content="chart setup",
            image_urls=["https://cdn.example.test/chart.png"],
            image_analysis={
                "symbol": "ETHUSDT",
                "side": "LONG",
                "entry_prices": [2000.0],
                "stop_loss": 1900.0,
                "take_profits": [2200.0],
                "confidence": 0.91,
            },
        )

        self.assertTrue(result.accepted)
        self.assertEqual(result.signal.evidence, "IMAGE")
        self.assertEqual(result.signal.symbol, "ETHUSDT")
        self.assertEqual(result.trade_action.status, "EXECUTED")

    def test_text_image_conflict_is_rejected(self):
        result = self.service.process_discord_message(
            message_id="msg-conflict",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
            image_urls=["https://cdn.example.test/chart.png"],
            image_analysis={
                "symbol": "BTCUSDT",
                "side": "SHORT",
                "entry_prices": [100.0],
                "stop_loss": 105.0,
                "take_profits": [90.0],
                "confidence": 0.9,
            },
        )

        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "TEXT_IMAGE_CONFLICT")
        self.assertIsNone(result.trade_action)
        notifications = self.store.iter_notifications()
        self.assertTrue(any(row["event_type"] == "SIGNAL_REJECTED" for row in notifications))
        self.assertEqual(notifications[-1]["payload"]["reason"], "TEXT_IMAGE_CONFLICT")

    def test_missing_sl_and_tp_are_generated_and_quantity_is_reproducible(self):
        result = self.service.process_discord_message(
            message_id="msg-default-risk",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100",
        )

        self.assertTrue(result.accepted)
        self.assertEqual(result.signal.stop_loss, 98.0)
        self.assertEqual(result.signal.sl_source, "SYSTEM_DEFAULT_PERCENT")
        self.assertEqual(result.signal.take_profits, [102.0, 104.0])
        self.assertEqual(result.signal.tp_source, "SYSTEM_RR_TEMPLATE")
        self.assertAlmostEqual(result.trade_action.calculated_quantity, 25.0)

    def test_management_close_requires_unique_position_match(self):
        opened = self.service.process_discord_message(
            message_id="msg-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        result = self.service.process_management_message(
            message_id="msg-close",
            channel_id="channel-alpha",
            author="kol",
            content="close BTC",
        )

        self.assertTrue(opened.accepted)
        self.assertTrue(result.accepted)
        self.assertEqual(result.trade_action.action_type, "CLOSE_FULL")
        self.assertEqual(self.store.count_active_positions("kol-alpha", "BTCUSDT"), 0)

    def test_management_partial_close_reduces_position_without_closing_it(self):
        opened = self.service.process_discord_message(
            message_id="msg-partial-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        original_position = self.store.get_position(opened.trade_action.position_id)

        result = self.service.process_management_message(
            message_id="msg-partial-close",
            channel_id="channel-alpha",
            author="kol",
            content="partial close BTC 50%",
        )

        updated_position = self.store.get_position(opened.trade_action.position_id)
        self.assertTrue(result.accepted)
        self.assertEqual(result.trade_action.action_type, "CLOSE_PARTIAL")
        self.assertEqual(result.trade_action.calculated_quantity, original_position["quantity"] / 2)
        self.assertEqual(result.trade_action.details["remaining_quantity"], original_position["quantity"] / 2)
        self.assertEqual(updated_position["status"], "ACTIVE")
        self.assertEqual(updated_position["quantity"], original_position["quantity"] / 2)

    def test_management_reduce_requires_explicit_size(self):
        self.service.process_discord_message(
            message_id="msg-reduce-open",
            channel_id="channel-alpha",
            author="kol",
            content="ETH long entry 1000 sl 950 tp 1100",
        )

        result = self.service.process_management_message(
            message_id="msg-reduce-missing-size",
            channel_id="channel-alpha",
            author="kol",
            content="reduce ETH",
        )

        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "MISSING_REDUCTION_SIZE")
        self.assertEqual(len(self.store.get_active_positions("kol-alpha", "ETHUSDT")), 1)
        notifications = self.store.iter_notifications()
        self.assertTrue(any(row["event_type"] == "MANAGEMENT_REJECTED" for row in notifications))
        self.assertEqual(notifications[-1]["payload"]["reason"], "MISSING_REDUCTION_SIZE")

    def test_management_move_sl_requires_explicit_price(self):
        self.service.process_discord_message(
            message_id="msg-move-sl-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        actions_before = self.store.count_trade_actions()

        result = self.service.process_management_message(
            message_id="msg-move-sl-missing-price",
            channel_id="channel-alpha",
            author="kol",
            content="move sl BTC",
        )

        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "MISSING_MANAGEMENT_PRICE")
        self.assertEqual(self.store.count_trade_actions(), actions_before)
        notifications = self.store.iter_notifications()
        self.assertTrue(any(row["event_type"] == "MANAGEMENT_REJECTED" for row in notifications))
        self.assertEqual(notifications[-1]["payload"]["reason"], "MISSING_MANAGEMENT_PRICE")

    def test_circuit_breaker_blocks_add_position_but_allows_reduce(self):
        opened = self.service.process_discord_message(
            message_id="msg-add-reduce-open",
            channel_id="channel-alpha",
            author="kol",
            content="SOL long entry 100 sl 95 tp 110",
        )
        original_position = self.store.get_position(opened.trade_action.position_id)
        self.service.record_circuit_breaker(
            reason="ACCOUNT_DAILY_LOSS_LIMIT",
            metric="account_daily_loss",
            value=501.0,
            threshold=500.0,
        )

        add = self.service.process_management_message(
            message_id="msg-add-during-circuit",
            channel_id="channel-alpha",
            author="kol",
            content="add SOL 50%",
        )
        reduce = self.service.process_management_message(
            message_id="msg-reduce-during-circuit",
            channel_id="channel-alpha",
            author="kol",
            content="reduce SOL 25%",
        )

        updated_position = self.store.get_position(opened.trade_action.position_id)
        self.assertFalse(add.accepted)
        self.assertEqual(add.reject_reason, "CIRCUIT_BREAKER_ACTIVE")
        self.assertTrue(reduce.accepted)
        self.assertEqual(reduce.trade_action.action_type, "REDUCE_POSITION")
        self.assertEqual(updated_position["quantity"], original_position["quantity"] * 0.75)

    def test_management_message_rejects_ambiguous_positions(self):
        self.service.process_discord_message(
            message_id="msg-open-1",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        self.service.process_discord_message(
            message_id="msg-open-2",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 101 sl 96 tp 111",
            allow_duplicate_for_test=True,
        )

        result = self.service.process_management_message(
            message_id="msg-close-ambiguous",
            channel_id="channel-alpha",
            author="kol",
            content="close BTC",
        )

        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "POSITION_MATCH_AMBIGUOUS")
        notifications = self.store.iter_notifications()
        self.assertTrue(any(row["event_type"] == "MANAGEMENT_REJECTED" for row in notifications))
        self.assertEqual(notifications[-1]["payload"]["reason"], "POSITION_MATCH_AMBIGUOUS")

    def test_emergency_stop_closes_positions_and_blocks_new_open(self):
        self.service.process_discord_message(
            message_id="msg-open-before-stop",
            channel_id="channel-alpha",
            author="kol",
            content="ETH long entry 1000 sl 950 tp 1100",
        )

        stop_result = self.service.trigger_emergency_stop(Role.ADMIN, reason="manual drill", confirmed=True)
        self.assertEqual(stop_result["closed_positions"], 1)
        self.assertEqual(self.store.count_active_positions("kol-alpha", "ETHUSDT"), 0)

        result = self.service.process_discord_message(
            message_id="msg-open-after-stop",
            channel_id="channel-alpha",
            author="kol",
            content="ETH long entry 1000 sl 950 tp 1100",
        )
        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "EMERGENCY_STOP_ACTIVE")

    def test_emergency_stop_escalates_orphan_active_positions(self):
        self.store.open_position(
            position_id="pos-emergency-orphan",
            kol_id="missing-kol",
            channel_id="missing-channel",
            symbol="BTCUSDT",
            side="LONG",
            quantity=1.0,
            entry_price=100.0,
            stop_loss=95.0,
            take_profits=[110.0],
            source_action_id="act-emergency-orphan",
        )

        result = self.service.trigger_emergency_stop(Role.ADMIN, reason="orphan drill", confirmed=True)

        audit = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertEqual(result["closed_positions"], 0)
        self.assertEqual(result["cancel_actions"], 0)
        self.assertEqual(result["failed_cancel_actions"], 1)
        self.assertEqual(result["failed_close_actions"], 1)
        self.assertEqual(self.store.count_active_positions("missing-kol", "BTCUSDT"), 1)
        self.assertTrue(any(row["event_type"] == "EMERGENCY_STOP_FAILURE" for row in audit))
        self.assertTrue(any(row["event_type"] == "EMERGENCY_STOP_FAILED" for row in notifications))
        self.assertEqual(notifications[-1]["payload"]["failures"][0]["reason"], "KOL_CONFIG_NOT_FOUND")

    def test_sensitive_operations_are_enforced_on_backend_role(self):
        with self.assertRaises(PermissionError):
            self.service.set_kol_enabled(Role.READONLY, "kol-alpha", False)

        self.service.set_kol_enabled(Role.ADMIN, "kol-alpha", False, confirmed=True)
        config = self.store.get_kol_config("kol-alpha")
        self.assertFalse(config.enabled)

    def test_config_status_redacts_all_secret_values(self):
        config = load_config_from_env(
            {
                "APP_ENV": "testnet",
                "BINANCE_API_KEY": "binance-key-123",
                "BINANCE_API_SECRET": "binance-secret-456",
                "DISCORD_TOKEN": "discord-token-789",
                "AI_API_KEY": "ai-key-000",
                "DISCORD_WEBHOOK_URL": "https://discord.example/webhook",
                "DATABASE_PATH": "data/test.sqlite3",
                "BINANCE_MAX_ATTEMPTS": "4",
                "BINANCE_BACKOFF_SECONDS": "0.75",
                "DISCORD_WEBHOOK_MAX_ATTEMPTS": "5",
                "DISCORD_WEBHOOK_BACKOFF_SECONDS": "1.25",
                "BINANCE_STREAM_INITIAL_BACKOFF_SECONDS": "2.5",
                "BINANCE_STREAM_MAX_BACKOFF_SECONDS": "45",
            }
        )

        status = config.public_status()
        rendered = repr(status)
        self.assertEqual(status["environment"], "testnet")
        self.assertEqual(config.binance_max_attempts, 4)
        self.assertEqual(config.binance_backoff_seconds, 0.75)
        self.assertEqual(config.discord_webhook_max_attempts, 5)
        self.assertEqual(config.discord_webhook_backoff_seconds, 1.25)
        self.assertEqual(config.binance_stream_initial_backoff_seconds, 2.5)
        self.assertEqual(config.binance_stream_max_backoff_seconds, 45.0)
        self.assertEqual(status["secrets"]["binance_api_key"], "configured")
        self.assertEqual(status["secrets"]["binance_api_secret"], "configured")
        self.assertNotIn("binance-key-123", rendered)
        self.assertNotIn("binance-secret-456", rendered)
        self.assertNotIn("discord-token-789", rendered)
        self.assertNotIn("ai-key-000", rendered)

    def test_config_status_exposes_ai_model_endpoints_without_secret_values(self):
        config = load_config_from_env(
            {
                "AI_API_KEY": "text-secret-key",
                "AI_BASE_URL": "https://llm.example/v1/chat/completions",
                "AI_MODEL": "text-trade-model",
                "AI_VISION_API_KEY": "vision-secret-key",
                "AI_VISION_BASE_URL": "https://vision.example/v1/chat/completions",
                "AI_VISION_MODEL": "vision-chart-model",
                "AI_MAX_ATTEMPTS": "4",
                "AI_BACKOFF_SECONDS": "0.75",
            }
        )

        status = config.public_status()

        self.assertEqual(status["ai_base_url"], "https://llm.example/v1/chat/completions")
        self.assertEqual(status["ai_model"], "text-trade-model")
        self.assertEqual(status["ai_vision_base_url"], "https://vision.example/v1/chat/completions")
        self.assertEqual(status["ai_vision_model"], "vision-chart-model")
        self.assertEqual(status["ai_max_attempts"], 4)
        self.assertEqual(status["ai_backoff_seconds"], 0.75)
        self.assertEqual(status["secrets"]["ai_api_key"], "configured")
        self.assertEqual(status["secrets"]["ai_vision_api_key"], "configured")
        self.assertNotIn("text-secret-key", repr(status))
        self.assertNotIn("vision-secret-key", repr(status))

    def test_health_check_reports_database_config_and_adapter_state(self):
        config = AppConfig(environment="dev", database_path=str(self.db_path))
        health = HealthChecker(self.store, config).snapshot()

        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["checks"]["database"]["status"], "ok")
        self.assertEqual(health["checks"]["config"]["status"], "ok")
        self.assertEqual(health["checks"]["exchange"]["status"], "simulated")
        self.assertEqual(health["checks"]["discord"]["status"], "not_configured")
        self.assertEqual(health["checks"]["ai"]["status"], "not_configured")

    def test_health_check_reports_discord_gateway_runtime_state(self):
        self.store.set_system_state(
            DISCORD_GATEWAY_STATE_KEY,
            '{"status":"running","attempts":3,"failures":1,"messages_processed":5,"last_error":"[REDACTED]"}',
        )
        config = AppConfig(environment="dev", database_path=str(self.db_path), discord_token="discord-token")

        health = HealthChecker(self.store, config).snapshot()

        self.assertEqual(health["checks"]["discord"]["status"], "configured")
        self.assertEqual(health["checks"]["discord"]["gateway"]["status"], "running")
        self.assertEqual(health["checks"]["discord"]["gateway"]["messages_processed"], 5)
        self.assertNotIn("discord-token", repr(health))

    def test_health_check_reports_binance_symbol_rule_freshness_when_adapter_is_available(self):
        adapter = BinanceUSDTMAdapter(
            "key",
            "secret",
            testnet=True,
            symbol_rules={"BTCUSDT": {"stepSize": "0.001"}},
        )
        adapter.last_symbol_rules_sync_at = 100.0
        config = AppConfig(
            environment="testnet",
            database_path=str(self.db_path),
            binance_api_key="key",
            binance_api_secret="secret",
        )

        health = HealthChecker(self.store, config, exchange_adapter=adapter).snapshot(now=120.0)

        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["checks"]["exchange"]["status"], "configured")
        self.assertEqual(health["checks"]["exchange"]["symbol_rules"]["status"], "fresh")
        self.assertEqual(health["checks"]["exchange"]["symbol_rules"]["age_seconds"], 20.0)

    def test_health_check_reports_binance_user_data_stream_runtime_state(self):
        self.store.set_system_state(
            BINANCE_USER_DATA_STREAM_STATE_KEY,
            '{"status":"running","attempts":2,"failures":1,"events_processed":7,"listen_key":"[REDACTED]"}',
        )
        config = AppConfig(
            environment="dev",
            database_path=str(self.db_path),
            binance_api_key="key",
            binance_api_secret="secret",
        )

        health = HealthChecker(self.store, config).snapshot()

        self.assertEqual(health["checks"]["exchange"]["status"], "configured")
        self.assertEqual(health["checks"]["exchange"]["user_data_stream"]["status"], "running")
        self.assertEqual(health["checks"]["exchange"]["user_data_stream"]["events_processed"], 7)
        self.assertNotIn('"key"', repr(health["checks"]["exchange"]["user_data_stream"]))
        self.assertNotIn("secret", repr(health["checks"]["exchange"]["user_data_stream"]))

    def test_health_check_reports_ai_provider_observability_when_parser_is_available(self):
        ai_parser = type(
            "FakeAIParser",
            (),
            {
                "provider_health": lambda self: {
                    "status": "degraded",
                    "requests": 3,
                    "successes": 2,
                    "failures": 1,
                    "last_error": "AI_SCHEMA_INVALID",
                }
            },
        )()
        config = AppConfig(environment="dev", database_path=str(self.db_path), ai_api_key="ai-key")

        health = HealthChecker(self.store, config, ai_parser=ai_parser).snapshot()

        self.assertEqual(health["checks"]["ai"]["status"], "configured")
        self.assertEqual(health["checks"]["ai"]["provider"]["status"], "degraded")
        self.assertEqual(health["checks"]["ai"]["provider"]["failures"], 1)
        self.assertNotIn("ai-key", repr(health))

    def test_circuit_breaker_blocks_open_but_allows_close(self):
        opened = self.service.process_discord_message(
            message_id="msg-before-circuit",
            channel_id="channel-alpha",
            author="kol",
            content="ETH long entry 1000 sl 950 tp 1100",
        )
        self.assertTrue(opened.accepted)

        self.service.record_circuit_breaker(
            reason="ACCOUNT_DAILY_LOSS_LIMIT",
            metric="account_daily_loss",
            value=501.0,
            threshold=500.0,
        )

        blocked = self.service.process_discord_message(
            message_id="msg-after-circuit",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        self.assertFalse(blocked.accepted)
        self.assertEqual(blocked.reject_reason, "CIRCUIT_BREAKER_ACTIVE")

        close = self.service.process_management_message(
            message_id="msg-close-during-circuit",
            channel_id="channel-alpha",
            author="kol",
            content="close ETH",
        )
        self.assertTrue(close.accepted)
        self.assertEqual(close.trade_action.action_type, "CLOSE_FULL")

    def test_admin_can_evaluate_runtime_metrics_into_circuit_breakers(self):
        with self.assertRaises(PermissionError):
            self.service.evaluate_risk_metrics(
                Role.READONLY,
                {
                    "account_daily_loss": 501,
                    "account_daily_loss_limit": 500,
                },
            )

        result = self.service.evaluate_risk_metrics(
            Role.ADMIN,
            {
                "account_daily_loss": 501,
                "account_daily_loss_limit": 500,
                "text_image_conflicts": 6,
                "text_image_conflict_limit": 5,
            },
        )
        blocked = self.service.process_discord_message(
            message_id="msg-after-runtime-breaker",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        self.assertEqual(result["triggered_count"], 2)
        self.assertEqual(len(self.store.active_circuit_breakers()), 2)
        self.assertFalse(blocked.accepted)
        self.assertEqual(blocked.reject_reason, "CIRCUIT_BREAKER_ACTIVE")
        self.assertTrue(any(row["event_type"] == "RISK_METRICS_EVALUATED" for row in self.store.iter_audit_logs()))

    def test_notification_dispatcher_redacts_secrets_before_persisting(self):
        dispatcher = NotificationDispatcher(self.store)
        notification_id = dispatcher.dispatch(
            "BINANCE_ERROR",
            "action-1",
            {
                "message": "request failed",
                "api_key": "plain-api-key",
                "secret": "plain-secret",
                "nested": {"discord_token": "plain-token"},
            },
        )

        notification = self.store.get_notification(notification_id)
        rendered = repr(notification)
        self.assertIn("[REDACTED]", rendered)
        self.assertNotIn("plain-api-key", rendered)
        self.assertNotIn("plain-secret", rendered)
        self.assertNotIn("plain-token", rendered)

    def test_replay_reprocesses_historical_messages_without_duplicate_ids(self):
        self.service.process_discord_message(
            message_id="msg-replay-source",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        replay = ReplayEngine(self.store, self.service)
        report = replay.replay_raw_messages(channel_id="channel-alpha")

        self.assertEqual(report["processed"], 1)
        self.assertEqual(report["accepted"], 0)
        self.assertEqual(report["rejected"], 1)
        self.assertEqual(report["results"][0]["reject_reason"], "DUPLICATE_ACTIVE_POSITION")
        self.assertTrue(report["results"][0]["message_id"].startswith("replay-msg-replay-source-"))

    def test_risk_rejection_emits_rejection_notification(self):
        self.service.process_discord_message(
            message_id="msg-duplicate-source",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        result = self.service.process_discord_message(
            message_id="msg-duplicate-reject",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 101 sl 96 tp 111",
        )

        notifications = self.store.iter_notifications()
        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "DUPLICATE_ACTIVE_POSITION")
        self.assertTrue(any(row["event_type"] == "RISK_REJECTED" for row in notifications))
        self.assertEqual(notifications[-1]["payload"]["reason"], "DUPLICATE_ACTIVE_POSITION")

    def test_statistics_summarize_kol_activity_and_rejections(self):
        self.service.process_discord_message(
            message_id="msg-stats-ok",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        self.service.process_discord_message(
            message_id="msg-stats-conflict",
            channel_id="channel-alpha",
            author="kol",
            content="ETH long entry 1000 sl 950 tp 1100",
            image_analysis={
                "symbol": "ETHUSDT",
                "side": "SHORT",
                "entry_prices": [1000.0],
                "stop_loss": 1050.0,
                "take_profits": [900.0],
                "confidence": 0.91,
            },
        )

        stats = StatisticsEngine(self.store).kol_summary("kol-alpha")
        self.assertEqual(stats["signals"], 2)
        self.assertEqual(stats["executed_actions"], 1)
        self.assertEqual(stats["auto_executed_actions"], 1)
        self.assertEqual(stats["failed_actions"], 0)
        self.assertEqual(stats["notifications"], 1)
        self.assertEqual(stats["binance_errors"], 0)
        self.assertEqual(stats["top_rejections"][0]["reason"], "TEXT_IMAGE_CONFLICT")
        self.assertEqual(stats["top_rejections"][0]["count"], 1)
        self.assertEqual(stats["rejections"]["TEXT_IMAGE_CONFLICT"], 1)

    def test_backtest_is_deterministic_and_does_not_create_trade_actions(self):
        signal = self.service.process_discord_message(
            message_id="msg-backtest-source",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        ).signal
        before_actions = self.store.count_trade_actions()
        candles = [
            {"open": 100.0, "high": 104.0, "low": 99.0, "close": 103.0},
            {"open": 103.0, "high": 111.0, "low": 102.0, "close": 110.0},
        ]

        engine = BacktestEngine(fee_rate=0.001, slippage_rate=0.0005)
        first = engine.run([signal], {"BTCUSDT": candles})
        second = engine.run([signal], {"BTCUSDT": candles})

        self.assertEqual(first, second)
        self.assertEqual(first["trades"][0]["exit_reason"], "TAKE_PROFIT")
        self.assertGreater(first["summary"]["net_pnl"], 0)
        self.assertEqual(self.store.count_trade_actions(), before_actions)

    def test_backtest_limit_entry_must_fill_before_exit_conditions_count(self):
        signal = {
            "signal_id": "sig-limit-not-filled",
            "symbol": "BTCUSDT",
            "side": "LONG",
            "entry_type": "LIMIT",
            "entry_prices": [90.0],
            "stop_loss": 80.0,
            "take_profits": [110.0],
        }

        result = BacktestEngine().run(
            [signal],
            {
                "BTCUSDT": [
                    {"open": 100.0, "high": 120.0, "low": 95.0, "close": 115.0},
                ]
            },
        )

        self.assertEqual(result["summary"]["trades"], 1)
        self.assertEqual(result["summary"]["wins"], 0)
        self.assertEqual(result["trades"][0]["exit_reason"], "ENTRY_NOT_FILLED")
        self.assertEqual(result["trades"][0]["net_pnl"], 0.0)

    def test_backtest_market_signal_without_entry_uses_first_candle_open(self):
        signal = {
            "signal_id": "sig-market-no-entry",
            "symbol": "BTCUSDT",
            "side": "LONG",
            "entry_type": "MARKET",
            "entry_prices": [],
            "stop_loss": 95.0,
            "take_profits": [110.0],
        }

        result = BacktestEngine(fee_rate=0.0, slippage_rate=0.0).run(
            [signal],
            {
                "BTCUSDT": [
                    {"open": 100.0, "high": 111.0, "low": 99.0, "close": 110.0},
                ]
            },
        )

        self.assertEqual(result["trades"][0]["entry"], 100.0)
        self.assertEqual(result["trades"][0]["exit"], 110.0)
        self.assertEqual(result["trades"][0]["exit_reason"], "TAKE_PROFIT")
        self.assertEqual(result["trades"][0]["net_pnl"], 10.0)

    def test_backtest_result_can_be_saved_and_read_without_live_state_mutation(self):
        result = {
            "summary": {"trades": 1, "wins": 1, "losses": 0, "net_pnl": 9.5},
            "trades": [
                {
                    "signal_id": "sig-backtest-saved",
                    "symbol": "BTCUSDT",
                    "side": "LONG",
                    "exit_reason": "TAKE_PROFIT",
                    "net_pnl": 9.5,
                }
            ],
        }
        before_actions = self.store.count_trade_actions()

        saved = self.store.save_backtest_result(
            name="fixture replay",
            source="tests/fixtures/signals.json",
            fee_rate=0.001,
            slippage_rate=0.0005,
            result=result,
        )

        rows = self.store.iter_backtest_results()
        self.assertEqual(rows[0]["backtest_id"], saved["backtest_id"])
        self.assertEqual(rows[0]["name"], "fixture replay")
        self.assertEqual(rows[0]["source"], "tests/fixtures/signals.json")
        self.assertEqual(rows[0]["fee_rate"], 0.001)
        self.assertEqual(rows[0]["slippage_rate"], 0.0005)
        self.assertEqual(rows[0]["summary"]["net_pnl"], 9.5)
        self.assertEqual(rows[0]["result"]["trades"][0]["signal_id"], "sig-backtest-saved")
        self.assertEqual(self.store.count_trade_actions(), before_actions)

    def test_statistics_summarize_kol_historical_backtest_performance(self):
        win = self.service.process_discord_message(
            message_id="msg-kol-history-win",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        ).signal
        loss = self.service.process_discord_message(
            message_id="msg-kol-history-loss",
            channel_id="channel-alpha",
            author="kol",
            content="ETH short entry 1000 sl 1050 tp 900",
        ).signal
        self.store.record_realized_pnl(
            pnl_id="pnl-live-win",
            kol_id="kol-alpha",
            symbol="BTCUSDT",
            source_action_id="act-live-win",
            realized_pnl=25.0,
        )
        self.store.record_realized_pnl(
            pnl_id="pnl-live-loss",
            kol_id="kol-alpha",
            symbol="ETHUSDT",
            source_action_id="act-live-loss",
            realized_pnl=-10.0,
        )
        self.store.save_backtest_result(
            name="alpha replay",
            source="tests/fixtures/alpha.json",
            fee_rate=0.001,
            slippage_rate=0.0005,
            result={
                "summary": {"trades": 3, "wins": 2, "losses": 1, "net_pnl": 20.0},
                "trades": [
                    {"signal_id": win.signal_id, "symbol": "BTCUSDT", "side": "LONG", "exit_reason": "TAKE_PROFIT", "net_pnl": 30.0},
                    {"signal_id": loss.signal_id, "symbol": "ETHUSDT", "side": "SHORT", "exit_reason": "STOP_LOSS", "net_pnl": -10.0},
                    {"signal_id": "sig-other-kol", "symbol": "SOLUSDT", "side": "LONG", "exit_reason": "TAKE_PROFIT", "net_pnl": 50.0},
                ],
            },
        )

        history = StatisticsEngine(self.store).kol_backtest_summary("kol-alpha")

        self.assertEqual(history["kol_id"], "kol-alpha")
        self.assertEqual(history["live"]["trades"], 2)
        self.assertEqual(history["live"]["wins"], 1)
        self.assertEqual(history["live"]["losses"], 1)
        self.assertEqual(history["live"]["win_rate"], 50.0)
        self.assertEqual(history["live"]["net_pnl"], 15.0)
        self.assertEqual(history["live"]["gross_profit"], 25.0)
        self.assertEqual(history["live"]["gross_loss"], 10.0)
        self.assertEqual(history["live"]["profit_factor"], 2.5)
        self.assertEqual(history["live"]["total_rr"], 0.3)
        self.assertEqual(history["live"]["average_rr"], 0.15)
        self.assertEqual(history["live"]["max_drawdown"], 10.0)
        self.assertEqual(history["symbols"][0]["symbol"], "BTCUSDT")
        self.assertEqual(history["symbols"][0]["net_pnl"], 25.0)
        self.assertEqual(history["backtests"][0]["name"], "alpha replay")
        self.assertEqual(history["backtests"][0]["trades"], 2)
        self.assertEqual(history["backtests"][0]["wins"], 1)
        self.assertEqual(history["backtests"][0]["losses"], 1)
        self.assertEqual(history["backtests"][0]["net_pnl"], 20.0)
        self.assertEqual(history["backtests"][0]["win_rate"], 50.0)
        self.assertEqual([trade["signal_id"] for trade in history["recent_trades"]], [loss.signal_id, win.signal_id])


if __name__ == "__main__":
    unittest.main()
