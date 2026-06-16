import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from autotrade.adapters.ai import (
    DeterministicAIParser,
    OpenAICompatibleAIParser,
    SUPPORTED_PROVIDER_SCHEMA_VERSIONS,
)
from autotrade.adapters.binance import BinanceUSDTMAdapter
from autotrade.discord_gateway import DISCORD_GATEWAY_STATE_KEY
from autotrade.models import ExecutionMode, KOLConfig, Role
from autotrade.monitoring import (
    CircuitBreakerDetector,
    OperationalMonitor,
    PrometheusMetricsExporter,
    RuntimeMetricCollector,
)
from autotrade.notifier import DiscordWebhookNotifier
from autotrade.ops import BINANCE_USER_DATA_STREAM_STATE_KEY
from autotrade.service import CopyTradeService
from autotrade.state_store import StateStore


ROOT = Path(__file__).resolve().parents[1]


class FakeHTTPClient:
    def __init__(self, response=None, redact_values=None):
        self.calls = []
        self.response = response or {"status": 200, "json": {"ok": True}}
        self.raw_calls = []
        self.redact_values = [value for value in (redact_values or []) if value]

    def request(self, method, url, headers=None, body=None, timeout=10):
        raw_call = {
            "method": method,
            "url": url,
            "headers": headers or {},
            "body": body,
            "timeout": timeout,
        }
        self.raw_calls.append(raw_call)
        self.calls.append(_redact_call(raw_call, self.redact_values))
        return self.response


class SequenceHTTPClient:
    def __init__(self, responses, redact_values=None):
        self.calls = []
        self.raw_calls = []
        self.responses = list(responses)
        self.redact_values = [value for value in (redact_values or []) if value]

    def request(self, method, url, headers=None, body=None, timeout=10):
        raw_call = {
            "method": method,
            "url": url,
            "headers": headers or {},
            "body": body,
            "timeout": timeout,
        }
        self.raw_calls.append(raw_call)
        self.calls.append(_redact_call(raw_call, self.redact_values))
        return self.responses.pop(0)


def _redact_call(value, redact_values):
    if isinstance(value, dict):
        return {key: _redact_call(item, redact_values) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_call(item, redact_values) for item in value]
    if isinstance(value, str):
        redacted = value
        for secret in redact_values:
            redacted = redacted.replace(secret, "[REDACTED]")
        return redacted
    return value


class LiveCapableIntegrationTests(unittest.TestCase):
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

    def test_binance_adapter_can_send_trade_action_with_injected_http_client(self):
        opened = self.service.process_discord_message(
            message_id="msg-binance-send",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        http = FakeHTTPClient({"status": 200, "json": {"orderId": 12345, "status": "NEW"}})
        adapter = BinanceUSDTMAdapter(api_key="key", api_secret="secret", testnet=True, http_client=http)

        response = adapter.submit_order(opened.trade_action, side="BUY", order_type="MARKET")

        self.assertEqual(response["status"], 200)
        self.assertEqual(http.calls[0]["method"], "POST")
        self.assertIn("signature=", http.calls[0]["body"])
        self.assertNotIn("secret", repr(http.calls))

    def test_discord_webhook_notifier_sends_redacted_payload(self):
        http = FakeHTTPClient({"status": 204, "json": {}})
        notifier = DiscordWebhookNotifier("https://discord.example/webhook", http)

        result = notifier.send("BINANCE_ERROR", {"api_key": "plain", "message": "failed"})

        self.assertEqual(result["status"], 204)
        sent = json.loads(http.calls[0]["body"])
        self.assertIn("[REDACTED]", repr(sent))
        self.assertNotIn("plain", repr(sent))

    def test_discord_webhook_notifier_retries_transient_delivery_errors(self):
        sleeps = []
        http = SequenceHTTPClient(
            [
                {"status": 500, "json": {"message": "temporary"}},
                {"status": 429, "json": {"message": "rate limited"}},
                {"status": 204, "json": {}},
            ]
        )
        notifier = DiscordWebhookNotifier(
            "https://discord.example/webhook",
            http,
            max_attempts=3,
            backoff_seconds=0.5,
            sleep=sleeps.append,
        )

        result = notifier.send("BINANCE_ERROR", {"api_key": "plain", "message": "failed"})

        self.assertEqual(result["status"], 204)
        self.assertEqual(len(http.calls), 3)
        self.assertEqual(sleeps, [0.5, 1.0])
        self.assertNotIn("plain", repr(http.calls))

    def test_discord_webhook_notifier_does_not_retry_permanent_delivery_errors(self):
        http = SequenceHTTPClient(
            [
                {"status": 400, "json": {"message": "bad request"}},
                {"status": 204, "json": {}},
            ]
        )
        notifier = DiscordWebhookNotifier("https://discord.example/webhook", http, max_attempts=3)

        result = notifier.send("BINANCE_ERROR", {"api_key": "plain", "message": "failed"})

        self.assertEqual(result["status"], 400)
        self.assertEqual(len(http.calls), 1)
        self.assertNotIn("plain", repr(http.calls))

    def test_openai_compatible_ai_parser_normalizes_http_response(self):
        http = FakeHTTPClient(
            {
                "status": 200,
                "json": {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                        {
                                            "schema_version": 1,
                                            "symbol": "SOL",
                                            "side": "short",
                                        "entry_prices": [150],
                                        "stop_loss": 160,
                                        "take_profits": [140],
                                        "confidence": 0.9,
                                    }
                                )
                            }
                        }
                    ]
                },
            },
            redact_values=["ai-key"],
        )
        parser = OpenAICompatibleAIParser(api_key="ai-key", http_client=http)

        analysis = parser.parse_image("https://cdn.example/chart.png")

        self.assertEqual(analysis["symbol"], "SOLUSDT")
        self.assertEqual(analysis["side"], "SHORT")
        self.assertEqual(analysis["entry_prices"], [150.0])
        self.assertEqual(analysis["schema_version"], 1)
        self.assertNotIn("ai-key", repr(http.calls))

    def test_openai_compatible_ai_parser_sends_real_authorization_header_but_tests_redact_it(self):
        http = FakeHTTPClient(
            {
                "status": 200,
                "json": {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "schema_version": 1,
                                        "symbol": "SOL",
                                        "side": "long",
                                        "entry_prices": [150],
                                        "stop_loss": 140,
                                        "take_profits": [170],
                                        "confidence": 0.9,
                                    }
                                )
                            }
                        }
                    ]
                },
            },
            redact_values=["ai-key"],
        )
        parser = OpenAICompatibleAIParser(api_key="ai-key", http_client=http)

        parser.parse_image("https://cdn.example/chart.png")

        self.assertEqual(http.raw_calls[0]["headers"]["Authorization"], "Bearer ai-key")
        self.assertEqual(http.calls[0]["headers"]["Authorization"], "Bearer [REDACTED]")

    def test_openai_compatible_ai_parser_prompt_requires_schema_only_no_trade_action(self):
        http = FakeHTTPClient(
            {
                "status": 200,
                "json": {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "schema_version": 1,
                                        "symbol": "SOL",
                                        "side": "long",
                                        "entry_prices": [150],
                                        "stop_loss": 140,
                                        "take_profits": [170],
                                        "confidence": 0.9,
                                    }
                                )
                            }
                        }
                    ]
                },
            }
        )
        parser = OpenAICompatibleAIParser(api_key="ai-key", http_client=http)

        parser.parse_image("https://cdn.example/chart.png")
        request_body = json.loads(http.calls[0]["body"])
        prompt_text = request_body["messages"][0]["content"][0]["text"]

        self.assertIn("response_format", request_body)
        self.assertEqual(request_body["response_format"]["type"], "json_object")
        self.assertIn('"schema_version": 1', prompt_text)
        self.assertIn("Do not create TradeAction", prompt_text)
        self.assertIn("Do not include order", prompt_text)
        self.assertIn("Return JSON only", prompt_text)
        self.assertIn("evidence_note", prompt_text)

    def test_ai_parser_migrates_schema_v2_provider_output_to_internal_schema_v1(self):
        parser = DeterministicAIParser()
        provider_result = {
            "schema_version": 2,
            "instrument": "eth",
            "direction": "sell",
            "entries": [{"price": 2400}, {"price": "2380.5"}],
            "sl": {"price": 2450},
            "targets": [{"price": 2300}, {"price": "2250"}],
            "confidence": "0.88",
            "evidence": {"note": "chart shows bearish break"},
            "trade_action": {"action_type": "OPEN"},
        }

        try:
            analysis = parser.parse_image("https://cdn.example/v2-chart.png", provider_result)
        except ValueError as exc:
            self.fail(f"schema v2 provider output should migrate instead of failing: {exc}")

        self.assertEqual(analysis["schema_version"], 1)
        self.assertEqual(analysis["symbol"], "ETHUSDT")
        self.assertEqual(analysis["side"], "SHORT")
        self.assertEqual(analysis["entry_prices"], [2400.0, 2380.5])
        self.assertEqual(analysis["stop_loss"], 2450.0)
        self.assertEqual(analysis["take_profits"], [2300.0, 2250.0])
        self.assertEqual(analysis["confidence"], 0.88)
        self.assertEqual(analysis["evidence_note"], "chart shows bearish break")
        self.assertNotIn("trade_action", analysis)

    def test_ai_provider_fixture_compatibility_matrix_is_enforced(self):
        fixtures_dir = ROOT / "tests" / "fixtures" / "ai_provider"
        parser = DeterministicAIParser()

        fixture_expectations = {
            "openai_chart_schema_v1.json": {
                "ok": True,
                "symbol": "BTCUSDT",
                "side": "LONG",
                "entry_prices": [100.0, 101.5],
            },
            "vision_provider_schema_v2.json": {
                "ok": True,
                "symbol": "ETHUSDT",
                "side": "SHORT",
                "entry_prices": [2400.0, 2380.5],
            },
            "deprecated_schema_v0.json": {
                "ok": False,
                "error": "AI_SCHEMA_UNSUPPORTED_VERSION",
            },
        }

        for filename, expected in fixture_expectations.items():
            with self.subTest(filename=filename):
                payload = json.loads((fixtures_dir / filename).read_text(encoding="utf-8"))
                if expected["ok"]:
                    analysis = parser.parse_image("https://cdn.example/chart.png", payload)
                    self.assertEqual(analysis["schema_version"], 1)
                    self.assertEqual(analysis["symbol"], expected["symbol"])
                    self.assertEqual(analysis["side"], expected["side"])
                    self.assertEqual(analysis["entry_prices"], expected["entry_prices"])
                    self.assertNotIn("trade_action", analysis)
                else:
                    with self.assertRaisesRegex(ValueError, expected["error"]):
                        parser.parse_image("https://cdn.example/chart.png", payload)

    def test_ai_schema_policy_documents_supported_and_deprecated_versions(self):
        policy_path = ROOT / "docs" / "AI_SCHEMA_POLICY.md"

        self.assertTrue(policy_path.exists(), policy_path)

        policy = policy_path.read_text(encoding="utf-8")
        for term in [
            "Internal schema version: 1",
            "Supported provider schema versions: 1, 2",
            "Deprecated provider schema versions: 0",
            "Unsupported versions must fail with AI_SCHEMA_UNSUPPORTED_VERSION",
            "Provider output must never include TradeAction",
            "tests/fixtures/ai_provider/openai_chart_schema_v1.json",
            "tests/fixtures/ai_provider/vision_provider_schema_v2.json",
            "tests/fixtures/ai_provider/deprecated_schema_v0.json",
        ]:
            self.assertIn(term, policy)
        self.assertEqual(SUPPORTED_PROVIDER_SCHEMA_VERSIONS, {1, 2})

    def test_openai_compatible_ai_parser_rejects_missing_schema_version(self):
        http = FakeHTTPClient(
            {
                "status": 200,
                "json": {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "symbol": "SOL",
                                        "side": "short",
                                        "entry_prices": [150],
                                        "stop_loss": 160,
                                        "take_profits": [140],
                                        "confidence": 0.9,
                                    }
                                )
                            }
                        }
                    ]
                },
            }
        )
        parser = OpenAICompatibleAIParser(api_key="ai-key", http_client=http)

        analysis = parser.parse_image("https://cdn.example/missing-version.png")

        self.assertEqual(analysis["confidence"], 0.0)
        self.assertEqual(analysis["error"], "AI_SCHEMA_INVALID")
        self.assertIn("schema_version", analysis["details"]["missing_or_invalid"])

    def test_openai_compatible_ai_parser_retries_transient_provider_errors(self):
        http = SequenceHTTPClient(
            [
                {"status": 500, "json": {"error": {"message": "temporary"}}},
                {
                    "status": 200,
                    "json": {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "symbol": "BTC",
                                            "schema_version": 1,
                                            "side": "long",
                                            "entry_prices": [100],
                                            "stop_loss": 95,
                                            "take_profits": [110],
                                            "confidence": 0.91,
                                        }
                                    )
                                }
                            }
                        ]
                    },
                },
            ],
            redact_values=["ai-key"],
        )
        parser = OpenAICompatibleAIParser(api_key="ai-key", http_client=http, max_attempts=2)

        analysis = parser.parse_image("https://cdn.example/chart.png")

        self.assertEqual(len(http.calls), 2)
        self.assertEqual(analysis["symbol"], "BTCUSDT")
        self.assertEqual(analysis["confidence"], 0.91)
        self.assertNotIn("ai-key", repr(http.calls))

    def test_openai_compatible_ai_parser_returns_safe_failure_analysis(self):
        http = SequenceHTTPClient(
            [
                {"status": 500, "json": {"error": {"message": "temporary"}}},
                {"status": 429, "json": {"error": {"message": "rate limited"}}},
            ]
        )
        parser = OpenAICompatibleAIParser(api_key="ai-key", http_client=http, max_attempts=2)

        analysis = parser.parse_image("https://cdn.example/chart.png")

        self.assertEqual(len(http.calls), 2)
        self.assertEqual(analysis["confidence"], 0.0)
        self.assertEqual(analysis["error"], "AI_PROVIDER_FAILED")
        self.assertNotIn("trade_action", analysis)

    def test_openai_compatible_ai_parser_rejects_invalid_schema_without_trade_action(self):
        http = FakeHTTPClient(
            {
                "status": 200,
                "json": {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "symbol": "BTC",
                                        "side": "sideways",
                                        "entry_prices": [],
                                        "stop_loss": 95,
                                        "take_profits": [110],
                                        "confidence": 0.9,
                                    }
                                )
                            }
                        }
                    ]
                },
            }
        )
        parser = OpenAICompatibleAIParser(api_key="ai-key", http_client=http)

        analysis = parser.parse_image("https://cdn.example/bad-chart.png")

        self.assertEqual(analysis["confidence"], 0.0)
        self.assertEqual(analysis["error"], "AI_SCHEMA_INVALID")
        self.assertIn("side", analysis["details"]["missing_or_invalid"])
        self.assertIn("entry_prices", analysis["details"]["missing_or_invalid"])
        self.assertNotIn("trade_action", analysis)

    def test_openai_compatible_ai_parser_tracks_provider_observability(self):
        http = SequenceHTTPClient(
            [
                {
                    "status": 200,
                    "json": {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "symbol": "BTC",
                                            "schema_version": 1,
                                            "side": "long",
                                            "entry_prices": [100],
                                            "stop_loss": 95,
                                            "take_profits": [110],
                                            "confidence": 0.91,
                                        }
                                    )
                                }
                            }
                        ]
                    },
                },
                {"status": 400, "json": {"error": {"message": "bad request"}}},
            ]
        )
        parser = OpenAICompatibleAIParser(api_key="ai-key", http_client=http)

        parser.parse_image("https://cdn.example/good.png")
        parser.parse_image("https://cdn.example/fail.png")
        metrics = parser.provider_health()

        self.assertEqual(metrics["status"], "degraded")
        self.assertEqual(metrics["requests"], 2)
        self.assertEqual(metrics["successes"], 1)
        self.assertEqual(metrics["failures"], 1)
        self.assertEqual(metrics["last_error"], "AI_PROVIDER_FAILED")
        self.assertNotIn("ai-key", repr(metrics))

    def test_circuit_breaker_detector_records_active_breakers_from_metrics(self):
        detector = CircuitBreakerDetector(self.service)

        triggered = detector.evaluate(
            {
                "account_daily_loss": 501,
                "account_daily_loss_limit": 500,
                "binance_api_errors": 12,
                "binance_api_error_limit": 10,
            }
        )

        self.assertEqual(len(triggered), 2)
        self.assertEqual(len(self.store.active_circuit_breakers()), 2)

    def test_runtime_metric_collector_derives_breaker_metrics_from_state(self):
        self.service.process_discord_message(
            message_id="msg-runtime-low-confidence",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
            image_analysis={
                "symbol": "BTCUSDT",
                "side": "LONG",
                "entry_prices": [100.0],
                "stop_loss": 95.0,
                "take_profits": [110.0],
                "confidence": 0.20,
            },
        )
        self.service.process_discord_message(
            message_id="msg-runtime-conflict",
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
        self.service.process_discord_message(
            message_id="msg-runtime-open",
            channel_id="channel-alpha",
            author="kol",
            content="SOL long entry 100 sl 90 tp 120",
        )
        self.store.add_notification("ntf-runtime-binance-error", "BINANCE_ERROR", "act-1", {"symbol": "BTCUSDT"})

        metrics = RuntimeMetricCollector(self.store).collect(
            limits={
                "abnormal_order_frequency_limit": 1,
                "ai_confidence_drop_limit": 0.75,
                "text_image_conflict_limit": 1,
                "binance_api_error_limit": 1,
            }
        )

        self.assertEqual(metrics["abnormal_order_frequency"], 1)
        self.assertEqual(metrics["abnormal_order_frequency_limit"], 1)
        self.assertAlmostEqual(metrics["ai_confidence_drop"], 0.80)
        self.assertEqual(metrics["ai_confidence_drop_limit"], 0.75)
        self.assertEqual(metrics["text_image_conflicts"], 1)
        self.assertEqual(metrics["text_image_conflict_limit"], 1)
        self.assertEqual(metrics["binance_api_errors"], 1)
        self.assertEqual(metrics["binance_api_error_limit"], 1)

    def test_runtime_metric_collector_derives_loss_metrics_from_realized_pnl(self):
        self.store.record_realized_pnl(
            pnl_id="pnl-win",
            kol_id="kol-alpha",
            symbol="BTCUSDT",
            source_action_id="act-win",
            realized_pnl=15.0,
        )
        self.store.record_realized_pnl(
            pnl_id="pnl-loss-1",
            kol_id="kol-alpha",
            symbol="ETHUSDT",
            source_action_id="act-loss-1",
            realized_pnl=-40.0,
        )
        self.store.record_realized_pnl(
            pnl_id="pnl-loss-2",
            kol_id="kol-alpha",
            symbol="SOLUSDT",
            source_action_id="act-loss-2",
            realized_pnl=-25.0,
        )

        metrics = RuntimeMetricCollector(self.store).collect(
            limits={
                "account_daily_loss_limit": 60,
                "kol_daily_loss_limit": 60,
                "consecutive_loss_limit": 2,
            }
        )
        triggered = CircuitBreakerDetector(self.service).evaluate(metrics)

        self.assertEqual(metrics["account_daily_loss"], 65.0)
        self.assertEqual(metrics["account_daily_loss_limit"], 60.0)
        self.assertEqual(metrics["kol_daily_loss"], 65.0)
        self.assertEqual(metrics["kol_daily_loss_limit"], 60.0)
        self.assertEqual(metrics["consecutive_losses"], 2.0)
        self.assertEqual(metrics["consecutive_loss_limit"], 2.0)
        self.assertEqual(len(triggered), 3)
        self.assertEqual(
            {breaker["reason"] for breaker in self.store.active_circuit_breakers()},
            {"ACCOUNT_DAILY_LOSS_LIMIT", "KOL_DAILY_LOSS_LIMIT", "CONSECUTIVE_LOSS_LIMIT"},
        )

    def test_runtime_metric_collector_uses_current_day_window_for_loss_metrics(self):
        today = datetime.now(timezone.utc)
        yesterday = today - timedelta(days=1)
        self.store.record_realized_pnl(
            pnl_id="pnl-yesterday-loss",
            kol_id="kol-alpha",
            symbol="BTCUSDT",
            source_action_id="act-yesterday-loss",
            realized_pnl=-1000.0,
            recorded_at=yesterday.isoformat(),
        )
        self.store.record_realized_pnl(
            pnl_id="pnl-today-win",
            kol_id="kol-alpha",
            symbol="ETHUSDT",
            source_action_id="act-today-win",
            realized_pnl=20.0,
            recorded_at=today.isoformat(),
        )
        self.store.record_realized_pnl(
            pnl_id="pnl-today-loss",
            kol_id="kol-beta",
            symbol="SOLUSDT",
            source_action_id="act-today-loss",
            realized_pnl=-15.0,
            recorded_at=(today + timedelta(minutes=1)).isoformat(),
        )

        metrics = RuntimeMetricCollector(self.store).collect()

        self.assertEqual(metrics["account_daily_loss"], 15.0)
        self.assertEqual(metrics["kol_daily_loss"], 15.0)
        self.assertEqual(metrics["consecutive_losses"], 1.0)

    def test_runtime_metric_collector_accepts_configurable_rolling_window_minutes(self):
        now = datetime.now(timezone.utc)
        old_within_today = now - timedelta(hours=2)
        recent = now - timedelta(minutes=10)
        self.store.record_realized_pnl(
            pnl_id="pnl-old-window-loss",
            kol_id="kol-alpha",
            symbol="BTCUSDT",
            source_action_id="act-old-window-loss",
            realized_pnl=-100.0,
            recorded_at=old_within_today.isoformat(),
        )
        self.store.record_realized_pnl(
            pnl_id="pnl-recent-window-loss",
            kol_id="kol-alpha",
            symbol="ETHUSDT",
            source_action_id="act-recent-window-loss",
            realized_pnl=-25.0,
            recorded_at=recent.isoformat(),
        )
        self.store.add_notification("ntf-old-window-binance-error", "BINANCE_ERROR", "act-old", {"symbol": "BTCUSDT"})
        self.store.add_notification("ntf-recent-window-binance-error", "BINANCE_ERROR", "act-recent", {"symbol": "ETHUSDT"})
        self.store.conn.execute(
            "UPDATE notifications SET created_at = ? WHERE notification_id = ?",
            (old_within_today.isoformat(), "ntf-old-window-binance-error"),
        )
        self.store.conn.execute(
            "UPDATE notifications SET created_at = ? WHERE notification_id = ?",
            (recent.isoformat(), "ntf-recent-window-binance-error"),
        )
        self.store.conn.commit()

        metrics = RuntimeMetricCollector(self.store).collect({"metric_window_minutes": 60})

        self.assertEqual(metrics["metric_window_minutes"], 60.0)
        self.assertEqual(metrics["account_daily_loss"], 25.0)
        self.assertEqual(metrics["kol_daily_loss"], 25.0)
        self.assertEqual(metrics["consecutive_losses"], 1.0)
        self.assertEqual(metrics["binance_api_errors"], 1.0)

    def test_runtime_metric_collector_uses_current_day_window_for_binance_api_errors(self):
        yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        self.store.add_notification("ntf-old-binance-error", "BINANCE_ERROR", "act-old", {"symbol": "BTCUSDT"})
        self.store.conn.execute(
            "UPDATE notifications SET created_at = ? WHERE notification_id = ?",
            (yesterday, "ntf-old-binance-error"),
        )
        self.store.conn.commit()
        self.store.add_notification("ntf-current-binance-error", "BINANCE_ERROR", "act-current", {"symbol": "ETHUSDT"})

        metrics = RuntimeMetricCollector(self.store).collect()

        self.assertEqual(metrics["binance_api_errors"], 1.0)

    def test_runtime_metric_collector_uses_current_day_window_for_order_frequency(self):
        today = datetime.now(timezone.utc)
        yesterday = (today - timedelta(days=1)).isoformat()
        old = self.service.process_discord_message(
            message_id="msg-old-order-frequency",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        self.store.conn.execute(
            "UPDATE orders SET created_at = ? WHERE action_id = ?",
            (yesterday, old.trade_action.action_id),
        )
        self.store.conn.commit()
        self.store.close_position(old.trade_action.position_id)
        self.service.process_discord_message(
            message_id="msg-current-order-frequency",
            channel_id="channel-alpha",
            author="kol",
            content="ETH long entry 1000 sl 950 tp 1100",
        )

        metrics = RuntimeMetricCollector(self.store).collect()

        self.assertEqual(metrics["abnormal_order_frequency"], 1.0)

    def test_runtime_metric_collector_uses_current_day_window_for_conflicts_and_confidence(self):
        today = datetime.now(timezone.utc)
        yesterday = (today - timedelta(days=1)).isoformat()
        self.service.process_discord_message(
            message_id="msg-old-low-confidence",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
            image_analysis={
                "symbol": "BTCUSDT",
                "side": "LONG",
                "entry_prices": [100.0],
                "stop_loss": 95.0,
                "take_profits": [110.0],
                "confidence": 0.20,
            },
        )
        self.service.process_discord_message(
            message_id="msg-old-conflict",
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
        self.store.conn.execute(
            "UPDATE raw_messages SET received_at = ? WHERE message_id IN (?, ?)",
            (yesterday, "msg-old-low-confidence", "msg-old-conflict"),
        )
        self.store.conn.commit()
        self.service.process_discord_message(
            message_id="msg-current-confidence",
            channel_id="channel-alpha",
            author="kol",
            content="SOL long entry 100 sl 90 tp 120",
            image_analysis={
                "symbol": "SOLUSDT",
                "side": "LONG",
                "entry_prices": [100.0],
                "stop_loss": 90.0,
                "take_profits": [120.0],
                "confidence": 0.85,
            },
        )

        metrics = RuntimeMetricCollector(self.store).collect()

        self.assertEqual(metrics["text_image_conflicts"], 0.0)
        self.assertAlmostEqual(metrics["ai_confidence_drop"], 0.15)

    def test_admin_can_evaluate_collected_runtime_metrics_into_breakers(self):
        self.service.process_discord_message(
            message_id="msg-runtime-auto-conflict",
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

        with self.assertRaises(PermissionError):
            self.service.evaluate_current_risk_metrics(
                "READONLY",
                limits={"text_image_conflict_limit": 1},
            )

        result = self.service.evaluate_current_risk_metrics(
            "ADMIN",
            limits={"text_image_conflict_limit": 1},
        )

        self.assertEqual(result["triggered_count"], 1)
        self.assertEqual(result["metrics"]["text_image_conflicts"], 1)
        self.assertEqual(self.store.active_circuit_breakers()[0]["reason"], "TEXT_IMAGE_CONFLICT_SPIKE")

    def test_service_persisted_runtime_risk_settings_drive_current_evaluation(self):
        now = datetime.now(timezone.utc)
        old = now - timedelta(hours=2)
        recent = now - timedelta(minutes=10)
        self.store.add_notification("ntf-service-settings-old", "BINANCE_ERROR", "act-old", {"symbol": "BTCUSDT"})
        self.store.add_notification("ntf-service-settings-recent", "BINANCE_ERROR", "act-recent", {"symbol": "ETHUSDT"})
        self.store.conn.execute(
            "UPDATE notifications SET created_at = ? WHERE notification_id = ?",
            (old.isoformat(), "ntf-service-settings-old"),
        )
        self.store.conn.execute(
            "UPDATE notifications SET created_at = ? WHERE notification_id = ?",
            (recent.isoformat(), "ntf-service-settings-recent"),
        )
        self.store.conn.commit()

        with self.assertRaises(PermissionError):
            self.service.update_runtime_risk_settings(
                Role.READONLY,
                {"metric_window_minutes": 60, "binance_api_error_limit": 1},
                confirmed=True,
            )
        with self.assertRaisesRegex(PermissionError, "SECOND_CONFIRMATION_REQUIRED"):
            self.service.update_runtime_risk_settings(
                Role.ADMIN,
                {"metric_window_minutes": 60, "binance_api_error_limit": 1},
                confirmed=False,
            )

        settings = self.service.update_runtime_risk_settings(
            Role.ADMIN,
            {"metric_window_minutes": 60, "binance_api_error_limit": 1},
            confirmed=True,
        )
        result = self.service.evaluate_current_risk_metrics(Role.ADMIN)

        self.assertEqual(settings["metric_window_minutes"], 60.0)
        self.assertEqual(settings["binance_api_error_limit"], 1.0)
        self.assertNotIn("api_secret", repr(settings).lower())
        self.assertEqual(result["metrics"]["metric_window_minutes"], 60.0)
        self.assertEqual(result["metrics"]["binance_api_errors"], 1.0)
        self.assertEqual(result["triggered_count"], 1)
        self.assertEqual(self.store.active_circuit_breakers()[0]["reason"], "BINANCE_API_ERROR_SPIKE")
        self.assertTrue(
            any(row["event_type"] == "RUNTIME_RISK_SETTINGS_UPDATED" for row in self.store.iter_audit_logs())
        )

    def test_runtime_risk_settings_persist_across_store_reopen(self):
        self.service.update_runtime_risk_settings(
            Role.ADMIN,
            {"metric_window_minutes": 45, "account_daily_loss_limit": 321},
            confirmed=True,
        )
        self.store.close()
        self.store = StateStore(self.db_path)
        self.service = CopyTradeService(self.store)

        settings = self.service.get_runtime_risk_settings()

        self.assertEqual(settings["metric_window_minutes"], 45.0)
        self.assertEqual(settings["account_daily_loss_limit"], 321.0)

    def test_operational_monitor_reports_critical_safety_state_and_recent_alerts(self):
        self.service.record_circuit_breaker("BINANCE_API_ERROR_SPIKE", "binance_api_errors", 12, 10)
        self.store.set_system_state("emergency_stop", "true")
        self.store.add_notification(
            "ntf-reconcile-failed",
            "ACCOUNT_POSITION_RECONCILIATION_FAILED",
            None,
            {"failed": 1, "api_secret": "must-redact"},
        )

        snapshot = OperationalMonitor(self.store).snapshot()

        self.assertEqual(snapshot["status"], "critical")
        self.assertEqual(snapshot["safety"]["emergency_stop"], "true")
        self.assertEqual(snapshot["safety"]["active_circuit_breakers"], 1)
        self.assertEqual(snapshot["alerts"]["binance_errors"], 1)
        self.assertEqual(snapshot["alerts"]["reconciliation_failures"], 1)
        self.assertEqual(snapshot["recent_notifications"][-1]["payload"]["api_secret"], "[REDACTED]")

    def test_operational_monitor_reports_degraded_for_recent_failures_without_emergency_stop(self):
        self.service.process_discord_message(
            message_id="msg-monitor-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        self.store.add_notification("ntf-binance-error", "BINANCE_ERROR", "act-1", {"symbol": "BTCUSDT"})

        snapshot = OperationalMonitor(self.store).snapshot()

        self.assertEqual(snapshot["status"], "degraded")
        self.assertEqual(snapshot["activity"]["active_positions"], 1)
        self.assertEqual(snapshot["alerts"]["binance_errors"], 1)

    def test_operational_monitor_exposes_current_runtime_risk_metrics(self):
        self.store.record_realized_pnl(
            pnl_id="pnl-ops-loss",
            kol_id="kol-alpha",
            symbol="BTCUSDT",
            source_action_id="act-ops-loss",
            realized_pnl=-35.0,
        )
        self.service.process_discord_message(
            message_id="msg-ops-conflict",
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
        self.store.add_notification(
            "ntf-ops-binance-error",
            "BINANCE_ERROR",
            "act-ops-error",
            {"api_secret": "must-redact"},
        )

        snapshot = OperationalMonitor(self.store).snapshot()

        self.assertEqual(snapshot["risk_metrics"]["account_daily_loss"], 35.0)
        self.assertEqual(snapshot["risk_metrics"]["kol_daily_loss"], 35.0)
        self.assertEqual(snapshot["risk_metrics"]["consecutive_losses"], 1.0)
        self.assertEqual(snapshot["risk_metrics"]["text_image_conflicts"], 1.0)
        self.assertEqual(snapshot["risk_metrics"]["binance_api_errors"], 1.0)
        self.assertNotIn("must-redact", repr(snapshot))

    def test_prometheus_metrics_exporter_renders_safety_and_risk_metrics(self):
        self.store.record_realized_pnl(
            pnl_id="pnl-prom-loss",
            kol_id="kol-alpha",
            symbol="BTCUSDT",
            source_action_id="act-prom-loss",
            realized_pnl=-35.0,
        )
        self.store.set_system_state("emergency_stop", "true")
        self.service.update_runtime_risk_settings(
            Role.ADMIN,
            {"metric_window_minutes": 30, "account_daily_loss_limit": 25},
            confirmed=True,
        )

        output = PrometheusMetricsExporter(self.store, self.service).render()

        self.assertIn("# HELP autotrade_status", output)
        self.assertIn("autotrade_status{status=\"critical\"} 1", output)
        self.assertIn("autotrade_emergency_stop 1", output)
        self.assertIn('autotrade_runtime_risk_metric{metric="account_daily_loss"} 35.0', output)
        self.assertIn('autotrade_runtime_risk_setting{setting="metric_window_minutes"} 30.0', output)
        self.assertIn('autotrade_runtime_risk_setting{setting="account_daily_loss_limit"} 25.0', output)

    def test_operational_monitor_and_prometheus_expose_discord_gateway_state(self):
        self.store.set_system_state(
            DISCORD_GATEWAY_STATE_KEY,
            json.dumps(
                {
                    "status": "running",
                    "attempts": 4,
                    "failures": 1,
                    "messages_processed": 9,
                    "heartbeats_acknowledged": 3,
                    "last_error": "temporary [REDACTED]",
                }
            ),
        )

        snapshot = OperationalMonitor(self.store).snapshot()
        output = PrometheusMetricsExporter(self.store, self.service).render()

        self.assertEqual(snapshot["discord_gateway"]["status"], "running")
        self.assertEqual(snapshot["discord_gateway"]["messages_processed"], 9)
        self.assertIn('autotrade_discord_gateway_status{status="running"} 1', output)
        self.assertIn("autotrade_discord_gateway_messages_processed 9.0", output)
        self.assertIn("autotrade_discord_gateway_failures 1.0", output)

    def test_operational_monitor_and_prometheus_expose_binance_user_data_stream_state(self):
        self.store.set_system_state(
            BINANCE_USER_DATA_STREAM_STATE_KEY,
            json.dumps(
                {
                    "status": "running",
                    "attempts": 2,
                    "failures": 1,
                    "listen_key": "[REDACTED]",
                    "stream_url": "wss://example.test/private/ws/[REDACTED]",
                    "events_processed": 7,
                    "events_attributed": 3,
                    "events_ignored": 4,
                    "last_error": "temporary",
                }
            ),
        )

        snapshot = OperationalMonitor(self.store).snapshot()
        output = PrometheusMetricsExporter(self.store, self.service).render()

        self.assertEqual(snapshot["binance_user_data_stream"]["status"], "running")
        self.assertEqual(snapshot["binance_user_data_stream"]["events_processed"], 7)
        self.assertNotIn("listen-key", repr(snapshot))
        self.assertIn('autotrade_binance_user_data_stream_status{status="running"} 1', output)
        self.assertIn("autotrade_binance_user_data_stream_events_processed 7.0", output)
        self.assertIn("autotrade_binance_user_data_stream_failures 1.0", output)

    def test_prometheus_metrics_exporter_renders_ai_provider_health(self):
        http = SequenceHTTPClient(
            [
                {
                    "status": 200,
                    "json": {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "schema_version": 1,
                                            "symbol": "BTC",
                                            "side": "long",
                                            "entry_prices": [100],
                                            "stop_loss": 95,
                                            "take_profits": [110],
                                            "confidence": 0.91,
                                        }
                                    )
                                }
                            }
                        ]
                    },
                },
                {"status": 500, "json": {"error": {"message": "temporary"}}},
            ]
        )
        parser = OpenAICompatibleAIParser(api_key="ai-key", http_client=http, max_attempts=1)
        parser.parse_image("https://cdn.example/good.png")
        parser.parse_image("https://cdn.example/fail.png")

        output = PrometheusMetricsExporter(self.store, self.service, ai_parser=parser).render()

        self.assertIn('autotrade_ai_provider_status{status="degraded"} 1', output)
        self.assertIn("autotrade_ai_provider_requests 2.0", output)
        self.assertIn("autotrade_ai_provider_successes 1.0", output)
        self.assertIn("autotrade_ai_provider_failures 1.0", output)
        self.assertNotIn("ai-key", output)

    def test_cli_backup_and_restore_commands_preserve_trace(self):
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        db = Path(self.tmp.name) / "cli.sqlite3"
        backup = Path(self.tmp.name) / "backup.sqlite3"
        restored = Path(self.tmp.name) / "restored.sqlite3"
        common = [sys.executable, "-B", "-m", "autotrade.cli"]

        subprocess.run(
            common + ["--db", str(db), "demo-message", "--content", "BTC long entry 100 sl 95 tp 110"],
            cwd=ROOT,
            env=env,
            check=True,
            text=True,
            capture_output=True,
        )
        subprocess.run(
            common + ["--db", str(db), "backup", "--output", str(backup)],
            cwd=ROOT,
            env=env,
            check=True,
            text=True,
            capture_output=True,
        )
        verify = subprocess.run(
            common + ["verify-backup", "--input", str(backup)],
            cwd=ROOT,
            env=env,
            check=True,
            text=True,
            capture_output=True,
        )
        subprocess.run(
            common + ["--db", str(restored), "restore", "--input", str(backup)],
            cwd=ROOT,
            env=env,
            check=True,
            text=True,
            capture_output=True,
        )

        restored_store = StateStore(restored)
        try:
            self.assertEqual(restored_store.count_trade_actions(), 1)
            self.assertEqual(len(restored_store.iter_raw_messages()), 1)
            self.assertIn('"status": "ok"', verify.stdout)
            self.assertTrue(backup.with_suffix(backup.suffix + ".manifest.json").exists())
        finally:
            restored_store.close()

    def test_cli_rollback_drill_verifies_then_restores_when_executed(self):
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        db = Path(self.tmp.name) / "rollback-cli.sqlite3"
        backup = Path(self.tmp.name) / "rollback-backup.sqlite3"
        target = Path(self.tmp.name) / "rollback-restored.sqlite3"
        common = [sys.executable, "-B", "-m", "autotrade.cli"]

        subprocess.run(
            common + ["--db", str(db), "demo-message", "--content", "BTC long entry 100 sl 95 tp 110"],
            cwd=ROOT,
            env=env,
            check=True,
            text=True,
            capture_output=True,
        )
        subprocess.run(
            common + ["--db", str(db), "backup", "--output", str(backup)],
            cwd=ROOT,
            env=env,
            check=True,
            text=True,
            capture_output=True,
        )
        dry_run = subprocess.run(
            common + ["rollback-drill", "--input", str(backup), "--target", str(target)],
            cwd=ROOT,
            env=env,
            check=True,
            text=True,
            capture_output=True,
        )
        executed = subprocess.run(
            common + ["rollback-drill", "--input", str(backup), "--target", str(target), "--execute"],
            cwd=ROOT,
            env=env,
            check=True,
            text=True,
            capture_output=True,
        )

        self.assertIn('"status": "verified"', dry_run.stdout)
        self.assertIn('"executed": false', dry_run.stdout)
        self.assertIn('"status": "restored"', executed.stdout)
        self.assertTrue(target.exists())


if __name__ == "__main__":
    unittest.main()
