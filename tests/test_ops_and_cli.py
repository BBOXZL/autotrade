import os
import subprocess
import sys
import tempfile
import unittest
import json
from pathlib import Path

from autotrade.models import ExecutionMode, KOLConfig
from autotrade.ops import (
    BINANCE_USER_DATA_STREAM_STATE_KEY,
    BinanceActionFillReconciler,
    BinanceAccountPositionReconciler,
    BinanceUserDataStreamSupervisor,
    BinanceUserDataStreamWorker,
    ScheduledBackupRunner,
)
from autotrade.service import CopyTradeService
from autotrade.state_store import StateStore


ROOT = Path(__file__).resolve().parents[1]


class OpsAndCLITests(unittest.TestCase):
    def test_binance_user_data_stream_worker_consumes_events_and_records_state(self):
        class FakeStreamAdapter:
            def __init__(self):
                self.calls = []

            def create_user_data_stream_listen_key(self):
                self.calls.append(("create", None))
                return "listen-key-123"

            def build_user_data_stream_url(self, listen_key):
                self.calls.append(("url", listen_key))
                return f"wss://example.test/private/ws/{listen_key}"

            def keepalive_user_data_stream(self, listen_key):
                self.calls.append(("keepalive", listen_key))
                return {"status": 200, "json": {}}

            def close_user_data_stream(self, listen_key):
                self.calls.append(("close", listen_key))
                return {"status": 200, "json": {}}

        class FakeExecutionEngine:
            def __init__(self):
                self.events = []

            def apply_user_data_stream_event(self, event):
                self.events.append(event)
                if event["e"] == "ORDER_TRADE_UPDATE":
                    return {"status": "attributed", "realized_pnl": 8.5}
                return {"status": "ignored", "reason": "UNSUPPORTED_EVENT"}

        class FakeTransport:
            def __init__(self, events):
                self.events = events
                self.closed = False

            def iter_json(self):
                yield from self.events

            def close(self):
                self.closed = True

        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "binance-stream.sqlite3")
            try:
                adapter = FakeStreamAdapter()
                engine = FakeExecutionEngine()
                transport = FakeTransport(
                    [
                        {"e": "ACCOUNT_UPDATE"},
                        {"e": "ORDER_TRADE_UPDATE", "o": {"i": 1002, "t": 900}},
                    ]
                )
                worker = BinanceUserDataStreamWorker(
                    store,
                    adapter,
                    engine,
                    transport_factory=lambda stream_url: transport,
                    keepalive_interval_seconds=60,
                    time_source=iter([100.0, 120.0, 161.0, 162.0]).__next__,
                )

                result = worker.run_until_stopped()
                state = json.loads(store.get_system_state(BINANCE_USER_DATA_STREAM_STATE_KEY, "{}"))

                self.assertEqual(result["status"], "stopped")
                self.assertEqual(result["events_processed"], 2)
                self.assertEqual(result["events_attributed"], 1)
                self.assertEqual(result["events_ignored"], 1)
                self.assertEqual(engine.events, transport.events)
                self.assertEqual(state["status"], "stopped")
                self.assertEqual(state["listen_key"], "[REDACTED]")
                self.assertEqual(state["events_processed"], 2)
                self.assertEqual(
                    adapter.calls,
                    [
                        ("create", None),
                        ("url", "listen-key-123"),
                        ("keepalive", "listen-key-123"),
                        ("close", "listen-key-123"),
                    ],
                )
            finally:
                store.close()

    def test_binance_user_data_stream_worker_reconnects_after_transport_failure(self):
        class FakeStreamAdapter:
            def __init__(self):
                self.created = 0
                self.closed = []

            def create_user_data_stream_listen_key(self):
                self.created += 1
                return f"listen-key-{self.created}"

            def build_user_data_stream_url(self, listen_key):
                return f"wss://example.test/private/ws/{listen_key}"

            def keepalive_user_data_stream(self, listen_key):
                return {"status": 200, "json": {}}

            def close_user_data_stream(self, listen_key):
                self.closed.append(listen_key)
                return {"status": 200, "json": {}}

        class FakeExecutionEngine:
            def __init__(self):
                self.events = []

            def apply_user_data_stream_event(self, event):
                self.events.append(event)
                return {"status": "attributed"}

        class FailingTransport:
            def iter_json(self):
                yield {"e": "ORDER_TRADE_UPDATE", "o": {"i": 1002, "t": 901}}
                raise RuntimeError("socket failed for secret-token")

            def close(self):
                return None

        class StoppingTransport:
            def iter_json(self):
                yield {"e": "ORDER_TRADE_UPDATE", "o": {"i": 1002, "t": 902}}

            def close(self):
                return None

        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "binance-stream-reconnect.sqlite3")
            try:
                adapter = FakeStreamAdapter()
                engine = FakeExecutionEngine()
                transports = [FailingTransport(), StoppingTransport()]
                worker = BinanceUserDataStreamWorker(
                    store,
                    adapter,
                    engine,
                    transport_factory=lambda stream_url: transports.pop(0),
                    max_reconnects=2,
                    initial_backoff_seconds=0,
                    time_source=iter([100.0, 101.0, 102.0, 103.0]).__next__,
                    redact_values=["secret-token"],
                )

                result = worker.run_until_stopped()
                state = json.loads(store.get_system_state(BINANCE_USER_DATA_STREAM_STATE_KEY, "{}"))

                self.assertEqual(result["status"], "stopped")
                self.assertEqual(result["failures"], 1)
                self.assertEqual(result["events_processed"], 2)
                self.assertEqual(adapter.created, 2)
                self.assertEqual(adapter.closed, ["listen-key-1", "listen-key-2"])
                self.assertNotIn("secret-token", repr(result))
                self.assertNotIn("secret-token", repr(state))
                self.assertEqual(state["status"], "stopped")
                self.assertEqual(state["failures"], 1)
            finally:
                store.close()

    def test_binance_user_data_stream_worker_failure_persists_notification_without_secrets(self):
        class FakeStreamAdapter:
            def __init__(self):
                self.created = 0

            def create_user_data_stream_listen_key(self):
                self.created += 1
                return f"listen-key-secret-{self.created}"

            def build_user_data_stream_url(self, listen_key):
                return f"wss://example.test/private/ws/{listen_key}"

            def keepalive_user_data_stream(self, listen_key):
                return {"status": 200, "json": {}}

            def close_user_data_stream(self, listen_key):
                return {"status": 200, "json": {}}

        class FakeExecutionEngine:
            def apply_user_data_stream_event(self, event):
                return {"status": "ignored"}

        class FailingTransport:
            def iter_json(self):
                raise RuntimeError("stream failed for listen-key-secret-1 and api-secret")

            def close(self):
                return None

        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "binance-stream-failure.sqlite3")
            try:
                worker = BinanceUserDataStreamWorker(
                    store,
                    FakeStreamAdapter(),
                    FakeExecutionEngine(),
                    transport_factory=lambda stream_url: FailingTransport(),
                    max_reconnects=1,
                    initial_backoff_seconds=0,
                    redact_values=["listen-key-secret-1", "api-secret"],
                )

                result = worker.run_until_stopped()
                notifications = store.iter_notifications()

                self.assertEqual(result["status"], "failed")
                self.assertTrue(any(item["event_type"] == "BINANCE_USER_DATA_STREAM_FAILED" for item in notifications))
                self.assertNotIn("listen-key-secret-1", repr(notifications))
                self.assertNotIn("api-secret", repr(notifications))
                self.assertIn("[REDACTED]", repr(notifications))
            finally:
                store.close()

    def test_binance_user_data_stream_supervisor_creates_and_renews_listen_key_when_due(self):
        class FakeStreamAdapter:
            def __init__(self):
                self.calls = []

            def create_user_data_stream_listen_key(self):
                self.calls.append(("create", None))
                return "listen-key-123"

            def build_user_data_stream_url(self, listen_key):
                self.calls.append(("url", listen_key))
                return f"wss://example.test/private/ws/{listen_key}"

            def keepalive_user_data_stream(self, listen_key):
                self.calls.append(("keepalive", listen_key))
                return {"status": 200, "json": {}}

        adapter = FakeStreamAdapter()
        supervisor = BinanceUserDataStreamSupervisor(adapter, keepalive_interval_seconds=60)

        first = supervisor.ensure_stream(now=100.0)
        skipped = supervisor.keepalive_if_due(now=120.0)
        renewed = supervisor.keepalive_if_due(now=161.0)

        self.assertEqual(first["status"], "ready")
        self.assertEqual(first["listen_key"], "listen-key-123")
        self.assertTrue(first["stream_url"].endswith("/private/ws/listen-key-123"))
        self.assertEqual(skipped["status"], "skipped")
        self.assertEqual(renewed["status"], "renewed")
        self.assertEqual(
            adapter.calls,
            [
                ("create", None),
                ("url", "listen-key-123"),
                ("keepalive", "listen-key-123"),
            ],
        )

    def test_binance_user_data_stream_supervisor_recovers_from_keepalive_failure(self):
        class FailingOnceStreamAdapter:
            def __init__(self):
                self.calls = []

            def create_user_data_stream_listen_key(self):
                self.calls.append(("create", None))
                return "listen-key-123"

            def build_user_data_stream_url(self, listen_key):
                self.calls.append(("url", listen_key))
                return f"wss://example.test/private/ws/{listen_key}"

            def keepalive_user_data_stream(self, listen_key):
                self.calls.append(("keepalive", listen_key))
                return {"status": 500, "json": {"msg": "temporary"}}

        adapter = FailingOnceStreamAdapter()
        supervisor = BinanceUserDataStreamSupervisor(adapter, keepalive_interval_seconds=60)

        supervisor.ensure_stream(now=100.0)
        failed = supervisor.keepalive_if_due(now=161.0)

        self.assertEqual(failed["status"], "failed")
        self.assertIn("KEEPALIVE_FAILED", failed["error"])
        self.assertIsNone(supervisor.listen_key)
        recreated = supervisor.ensure_stream(now=162.0)
        self.assertEqual(recreated["status"], "ready")
        self.assertEqual(
            adapter.calls,
            [
                ("create", None),
                ("url", "listen-key-123"),
                ("keepalive", "listen-key-123"),
                ("create", None),
                ("url", "listen-key-123"),
            ],
        )

    def test_binance_action_fill_reconciler_scans_executed_actions_only_when_due(self):
        class FakeFillEngine:
            def __init__(self):
                self.calls = []

            def reconcile_action_fills(self, action_id):
                self.calls.append(action_id)
                return {"orders_checked": 1, "fills": 1, "failed": 0, "realized_pnl": 2.5, "commission": 0.01}

        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "fills.sqlite3")
            try:
                store.upsert_kol_config(
                    KOLConfig(
                        kol_id="kol-alpha",
                        channel_id="channel-alpha",
                        name="Alpha KOL",
                        enabled=True,
                        execution_mode=ExecutionMode.AUTO,
                        max_loss_per_trade=50.0,
                    )
                )
                first = CopyTradeService(store).process_discord_message(
                    message_id="msg-fill-reconcile-one",
                    channel_id="channel-alpha",
                    author="kol",
                    content="BTC long entry 100 sl 95 tp 110",
                )
                first_action_id = first.trade_action.action_id
                second = CopyTradeService(store).process_discord_message(
                    message_id="msg-fill-reconcile-two",
                    channel_id="channel-alpha",
                    author="kol",
                    content="ETH long entry 1000 sl 950 tp 1100",
                )
                failed = first.trade_action
                failed.action_id = "act-not-eligible"
                failed.status = "FAILED"
                store.save_trade_action(failed)

                engine = FakeFillEngine()
                reconciler = BinanceActionFillReconciler(store, engine, reconciliation_interval_seconds=60)

                result = reconciler.reconcile_if_due(now=100.0)
                skipped = reconciler.reconcile_if_due(now=120.0)

                self.assertEqual(result["status"], "reconciled")
                self.assertEqual(result["actions_checked"], 2)
                self.assertEqual(result["actions_reconciled"], 2)
                self.assertEqual(result["failed"], 0)
                self.assertEqual(result["fills"], 2)
                self.assertEqual(result["realized_pnl"], 5.0)
                self.assertEqual(engine.calls, [first_action_id, second.trade_action.action_id])
                self.assertEqual(skipped["status"], "skipped")
                self.assertEqual(skipped["last_result"], result)

                second_run = reconciler.reconcile_if_due(now=161.0)

                self.assertEqual(second_run["status"], "reconciled")
                self.assertEqual(
                    engine.calls,
                    [
                        first_action_id,
                        second.trade_action.action_id,
                        first_action_id,
                        second.trade_action.action_id,
                    ],
                )
            finally:
                store.close()

    def test_binance_action_fill_reconciler_contains_per_action_failures(self):
        class PartlyFailingFillEngine:
            def __init__(self):
                self.calls = []

            def reconcile_action_fills(self, action_id):
                self.calls.append(action_id)
                if len(self.calls) == 1:
                    raise RuntimeError("user trades unavailable")
                return {"orders_checked": 1, "fills": 2, "failed": 0, "realized_pnl": -1.5, "commission": 0.02}

        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "fills-failure.sqlite3")
            try:
                store.upsert_kol_config(
                    KOLConfig(
                        kol_id="kol-alpha",
                        channel_id="channel-alpha",
                        name="Alpha KOL",
                        enabled=True,
                        execution_mode=ExecutionMode.AUTO,
                        max_loss_per_trade=50.0,
                    )
                )
                CopyTradeService(store).process_discord_message(
                    message_id="msg-fill-failure-one",
                    channel_id="channel-alpha",
                    author="kol",
                    content="BTC long entry 100 sl 95 tp 110",
                )
                CopyTradeService(store).process_discord_message(
                    message_id="msg-fill-failure-two",
                    channel_id="channel-alpha",
                    author="kol",
                    content="ETH long entry 1000 sl 950 tp 1100",
                )

                reconciler = BinanceActionFillReconciler(
                    store,
                    PartlyFailingFillEngine(),
                    reconciliation_interval_seconds=60,
                )

                result = reconciler.reconcile_if_due(now=100.0)

                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["actions_checked"], 2)
                self.assertEqual(result["actions_reconciled"], 1)
                self.assertEqual(result["failed"], 1)
                self.assertEqual(result["fills"], 2)
                self.assertEqual(result["failures"][0]["error"], "user trades unavailable")
            finally:
                store.close()

    def test_binance_action_fill_reconciler_notifies_failures_without_secrets(self):
        class FailingFillEngine:
            def reconcile_action_fills(self, action_id):
                raise RuntimeError("user trades failed with api-secret")

        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "fills-notify-failure.sqlite3")
            try:
                store.upsert_kol_config(
                    KOLConfig(
                        kol_id="kol-alpha",
                        channel_id="channel-alpha",
                        name="Alpha KOL",
                        enabled=True,
                        execution_mode=ExecutionMode.AUTO,
                        max_loss_per_trade=50.0,
                    )
                )
                CopyTradeService(store).process_discord_message(
                    message_id="msg-fill-notify-failure",
                    channel_id="channel-alpha",
                    author="kol",
                    content="BTC long entry 100 sl 95 tp 110",
                )

                try:
                    reconciler = BinanceActionFillReconciler(
                        store,
                        FailingFillEngine(),
                        reconciliation_interval_seconds=60,
                        redact_values=["api-secret"],
                    )
                except TypeError as exc:
                    self.fail(f"fill reconciler should accept redaction values for failure alerts: {exc}")
                result = reconciler.reconcile_if_due(now=100.0)
                notifications = store.iter_notifications()

                self.assertEqual(result["status"], "failed")
                self.assertTrue(any(row["event_type"] == "BINANCE_FILL_RECONCILIATION_FAILED" for row in notifications))
                self.assertNotIn("api-secret", repr(notifications))
                self.assertIn("[REDACTED]", repr(notifications))
            finally:
                store.close()

    def test_binance_account_position_reconciler_notifies_failures_without_secrets(self):
        class FailingReconciliationEngine:
            def reconcile_account_positions(self):
                raise RuntimeError("position snapshot failed with binance-secret")

        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "positions-notify-failure.sqlite3")
            try:
                try:
                    reconciler = BinanceAccountPositionReconciler(
                        FailingReconciliationEngine(),
                        store=store,
                        reconciliation_interval_seconds=60,
                        redact_values=["binance-secret"],
                    )
                except TypeError as exc:
                    self.fail(f"position reconciler should accept a store for failure alerts: {exc}")

                result = reconciler.reconcile_if_due(now=100.0)
                notifications = store.iter_notifications()

                self.assertEqual(result["status"], "failed")
                self.assertTrue(
                    any(row["event_type"] == "ACCOUNT_POSITION_RECONCILIATION_FAILED" for row in notifications)
                )
                self.assertNotIn("binance-secret", repr(notifications))
                self.assertIn("[REDACTED]", repr(notifications))
            finally:
                store.close()

    def test_scheduled_backup_runner_creates_verified_manifest_when_due(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "autotrade.sqlite3")
            try:
                store.upsert_kol_config(
                    KOLConfig(
                        kol_id="kol-alpha",
                        channel_id="channel-alpha",
                        name="Alpha KOL",
                        enabled=True,
                        execution_mode=ExecutionMode.AUTO,
                        max_loss_per_trade=50.0,
                    )
                )
                CopyTradeService(store).process_discord_message(
                    message_id="msg-scheduled-backup",
                    channel_id="channel-alpha",
                    author="kol",
                    content="BTC long entry 100 sl 95 tp 110",
                )
                runner = ScheduledBackupRunner(
                    store,
                    backup_directory=Path(tmp) / "backups",
                    backup_interval_seconds=60.0,
                    filename_prefix="unit",
                )

                first = runner.backup_if_due(now=1000.0)
                skipped = runner.backup_if_due(now=1010.0)
                second = runner.backup_if_due(now=1060.0)

                self.assertEqual(first["status"], "backed_up")
                self.assertEqual(first["verification"]["status"], "ok")
                self.assertEqual(first["verification"]["tables"]["trade_actions"], 1)
                self.assertTrue(Path(first["backup_path"]).exists())
                self.assertTrue(Path(first["manifest_path"]).exists())
                self.assertEqual(skipped["status"], "skipped")
                self.assertEqual(skipped["last_result"], first)
                self.assertEqual(second["status"], "backed_up")
                self.assertNotEqual(second["backup_path"], first["backup_path"])
            finally:
                store.close()

    def test_scheduled_backup_runner_contains_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "autotrade.sqlite3")
            store.close()
            runner = ScheduledBackupRunner(
                store,
                backup_directory=Path(tmp) / "backups",
                backup_interval_seconds=60.0,
            )

            result = runner.backup_if_due(now=1000.0)

            self.assertEqual(result["status"], "failed")
            self.assertIn("error", result)
            self.assertEqual(runner.last_result, result)

    def test_env_example_contains_placeholders_not_real_secrets(self):
        text = (ROOT / ".env.example").read_text(encoding="utf-8")

        self.assertIn("BINANCE_API_KEY=", text)
        self.assertIn("BINANCE_API_SECRET=", text)
        self.assertIn("DISCORD_TOKEN=", text)
        self.assertIn("AI_API_KEY=", text)
        self.assertNotIn("sk-", text)
        self.assertNotIn("xox", text.lower())

    def test_devops_files_define_expected_runtime_commands(self):
        docker_compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        nginx = (ROOT / "deploy" / "nginx" / "autotrade.conf").read_text(encoding="utf-8")
        systemd = (ROOT / "deploy" / "systemd" / "autotrade.service").read_text(encoding="utf-8")
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

        self.assertIn("python -m autotrade.cli", docker_compose)
        self.assertIn("python:3.12", dockerfile)
        self.assertIn("proxy_pass http://127.0.0.1:8765", nginx)
        self.assertIn("ExecStart=", systemd)
        self.assertIn("python -B -m unittest discover -s tests -v", ci)

    def test_long_running_worker_systemd_units_define_supervised_commands(self):
        gateway_path = ROOT / "deploy" / "systemd" / "autotrade-discord-gateway.service"
        binance_stream_path = ROOT / "deploy" / "systemd" / "autotrade-binance-user-data-stream.service"

        self.assertTrue(gateway_path.exists(), gateway_path)
        self.assertTrue(binance_stream_path.exists(), binance_stream_path)

        gateway = gateway_path.read_text(encoding="utf-8")
        binance_stream = binance_stream_path.read_text(encoding="utf-8")

        self.assertIn("EnvironmentFile=/opt/autotrade/.env", gateway)
        self.assertIn("WorkingDirectory=/opt/autotrade", gateway)
        self.assertIn("Restart=on-failure", gateway)
        self.assertIn("serve-discord-gateway", gateway)
        self.assertNotIn("DISCORD_TOKEN=", gateway)

        self.assertIn("EnvironmentFile=/opt/autotrade/.env", binance_stream)
        self.assertIn("WorkingDirectory=/opt/autotrade", binance_stream)
        self.assertIn("Restart=on-failure", binance_stream)
        self.assertIn("--execution-mode binance-testnet", binance_stream)
        self.assertIn("serve-binance-user-data-stream", binance_stream)
        self.assertNotIn("BINANCE_API_SECRET=", binance_stream)

    def test_operations_runbook_covers_health_alerts_restarts_and_rollback(self):
        runbook_path = ROOT / "docs" / "OPERATIONS_RUNBOOK.md"

        self.assertTrue(runbook_path.exists(), runbook_path)

        runbook = runbook_path.read_text(encoding="utf-8")

        required_terms = [
            "/health",
            "/api/ops/status",
            "/metrics",
            "BINANCE_USER_DATA_STREAM_FAILED",
            "autotrade_binance_user_data_stream_failures",
            "discord_gateway",
            "systemctl restart autotrade-discord-gateway",
            "systemctl restart autotrade-binance-user-data-stream",
            "reconcile-binance-positions",
            "verify-backup",
            "rollback-drill",
        ]
        for term in required_terms:
            self.assertIn(term, runbook)

    def test_prometheus_alert_rules_cover_critical_production_conditions(self):
        rules_path = ROOT / "deploy" / "prometheus" / "autotrade-alerts.yml"

        self.assertTrue(rules_path.exists(), rules_path)

        rules = rules_path.read_text(encoding="utf-8")
        required_terms = [
            "AutotradeEmergencyStopActive",
            "AutotradeCircuitBreakerActive",
            "AutotradeBinanceUserDataStreamFailed",
            "AutotradeDiscordGatewayFailed",
            "AutotradeReconciliationFailures",
            "AutotradeBinanceErrors",
            "AutotradeAIProviderDegraded",
            "autotrade_emergency_stop == 1",
            'autotrade_binance_user_data_stream_status{status="failed"} == 1',
            'autotrade_discord_gateway_status{status="failed"} == 1',
            'autotrade_alerts{type="reconciliation_failures"} > 0',
            'autotrade_alerts{type="binance_errors"} > 0',
            'autotrade_ai_provider_status{status="degraded"} == 1',
        ]
        for term in required_terms:
            self.assertIn(term, rules)
        self.assertNotIn("api_key", rules.lower())
        self.assertNotIn("secret", rules.lower())
        self.assertNotIn("token", rules.lower())

    def test_operations_runbook_mentions_prometheus_alertmanager_rule_installation(self):
        runbook = (ROOT / "docs" / "OPERATIONS_RUNBOOK.md").read_text(encoding="utf-8")

        self.assertIn("deploy/prometheus/autotrade-alerts.yml", runbook)
        self.assertIn("Alertmanager", runbook)
        self.assertIn("promtool check rules", runbook)

    def test_alertmanager_example_routes_critical_and_warning_without_secrets(self):
        config_path = ROOT / "deploy" / "alertmanager" / "autotrade-alertmanager.example.yml"
        runbook = (ROOT / "docs" / "OPERATIONS_RUNBOOK.md").read_text(encoding="utf-8")

        self.assertTrue(config_path.exists(), config_path)

        config = config_path.read_text(encoding="utf-8")
        required_terms = [
            "route:",
            "receiver: autotrade-warning-discord",
            'severity="critical"',
            "receiver: autotrade-critical-discord",
            "autotrade-critical-discord",
            "autotrade-warning-discord",
            "DISCORD_CRITICAL_WEBHOOK_URL",
            "DISCORD_WARNING_WEBHOOK_URL",
            "send_resolved: true",
        ]
        for term in required_terms:
            self.assertIn(term, config)
        self.assertIn("deploy/alertmanager/autotrade-alertmanager.example.yml", runbook)
        self.assertIn("amtool check-config", runbook)
        self.assertNotIn("https://discord.com/api/webhooks/", config)
        self.assertNotIn("api_key", config.lower())
        self.assertNotIn("secret", config.lower())
        self.assertNotIn("token", config.lower())

    def test_release_workflow_defines_staged_testnet_then_production_deploy(self):
        workflow_path = ROOT / ".github" / "workflows" / "release.yml"

        self.assertTrue(workflow_path.exists(), workflow_path)

        workflow = workflow_path.read_text(encoding="utf-8")
        required_terms = [
            "workflow_dispatch",
            "target_environment",
            "python -B -m unittest discover -s tests -v",
            "promtool check rules deploy/prometheus/autotrade-alerts.yml",
            "rollback-drill",
            "deploy-testnet",
            "environment: testnet",
            "deploy-production",
            "environment: production",
            "needs: deploy-testnet",
            "systemctl restart autotrade",
            "systemctl restart autotrade-discord-gateway",
            "systemctl restart autotrade-binance-user-data-stream",
            "curl -fsS http://127.0.0.1:8765/health",
        ]
        for term in required_terms:
            self.assertIn(term, workflow)
        self.assertNotIn("BINANCE_API_SECRET=", workflow)
        self.assertNotIn("DISCORD_TOKEN=", workflow)
        self.assertNotIn("AI_API_KEY=", workflow)

    def test_release_workflow_uses_host_scripts_for_deploy_and_rollback(self):
        workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(
            encoding="utf-8"
        )
        deploy_script_path = ROOT / "deploy" / "scripts" / "release-host.sh"
        rollback_script_path = ROOT / "deploy" / "scripts" / "rollback-host.sh"

        self.assertTrue(deploy_script_path.exists(), deploy_script_path)
        self.assertTrue(rollback_script_path.exists(), rollback_script_path)

        deploy_script = deploy_script_path.read_text(encoding="utf-8")
        rollback_script = rollback_script_path.read_text(encoding="utf-8")

        self.assertIn("deploy/scripts/release-host.sh", workflow)
        self.assertIn("deploy/scripts/rollback-host.sh", workflow)
        for term in [
            "python -m autotrade.cli --db \"$APP_DIR/data/autotrade.sqlite3\" backup",
            "python -m autotrade.cli verify-backup",
            "python -m autotrade.cli rollback-drill",
            "tar -xzf",
            "systemctl restart autotrade",
            "systemctl restart autotrade-discord-gateway",
            "systemctl restart autotrade-binance-user-data-stream",
            'HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8765/health}"',
            'curl -fsS "$HEALTH_URL"',
        ]:
            self.assertIn(term, deploy_script)
        for term in [
            "systemctl stop autotrade-binance-user-data-stream autotrade-discord-gateway autotrade",
            "python -m autotrade.cli rollback-drill",
            "--execute",
            "systemctl start autotrade autotrade-discord-gateway autotrade-binance-user-data-stream",
            'HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8765/health}"',
            'curl -fsS "$HEALTH_URL"',
        ]:
            self.assertIn(term, rollback_script)
        combined = workflow + deploy_script + rollback_script
        self.assertNotIn("BINANCE_API_SECRET=", combined)
        self.assertNotIn("DISCORD_TOKEN=", combined)
        self.assertNotIn("AI_API_KEY=", combined)

    def test_operations_runbook_covers_staged_release_and_production_rollback(self):
        runbook = (ROOT / "docs" / "OPERATIONS_RUNBOOK.md").read_text(encoding="utf-8")

        required_terms = [
            "Staged Release",
            ".github/workflows/release.yml",
            "testnet",
            "production",
            "manual approval",
            "rollback-drill",
            "sudo systemctl restart autotrade",
            "curl -fsS http://127.0.0.1:8765/health",
        ]
        for term in required_terms:
            self.assertIn(term, runbook)

    def test_operations_runbook_covers_production_go_no_go_gates(self):
        runbook = (ROOT / "docs" / "OPERATIONS_RUNBOOK.md").read_text(encoding="utf-8")

        required_terms = [
            "Production Go/No-Go Gate",
            "NO-GO",
            "Discord notification delivery",
            "Binance testnet soak",
            "Alertmanager receiver",
            "retry/backoff",
            "production-host rollback drill",
        ]
        for term in required_terms:
            self.assertIn(term, runbook)

    def test_production_evidence_template_covers_go_no_go_gates(self):
        template_path = ROOT / "docs" / "PRODUCTION_EVIDENCE_TEMPLATE.md"
        runbook = (ROOT / "docs" / "OPERATIONS_RUNBOOK.md").read_text(encoding="utf-8")

        self.assertTrue(template_path.exists(), template_path)

        template = template_path.read_text(encoding="utf-8")
        required_terms = [
            "Production Evidence Record",
            "NO-GO",
            "Discord notification delivery",
            "Binance testnet soak",
            "Alertmanager receiver",
            "retry/backoff",
            "production-host rollback drill",
            "operator approval",
        ]
        for term in required_terms:
            self.assertIn(term, template)
        self.assertIn("PRODUCTION_EVIDENCE_TEMPLATE.md", runbook)
        self.assertNotIn("https://discord.com/api/webhooks/", template)
        self.assertNotIn("BINANCE_API_SECRET=", template)
        self.assertNotIn("DISCORD_TOKEN=", template)
        self.assertNotIn("AI_API_KEY=", template)

    def test_cli_health_redacts_configured_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "health.sqlite3"
            env = os.environ.copy()
            env.update(
                {
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "BINANCE_API_KEY": "real-key",
                    "BINANCE_API_SECRET": "real-secret",
                    "DISCORD_TOKEN": "real-token",
                    "AI_API_KEY": "real-ai-key",
                }
            )
            result = subprocess.run(
                [sys.executable, "-B", "-m", "autotrade.cli", "--db", str(db), "health"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=True,
            )

            self.assertIn('"status": "ok"', result.stdout)
            self.assertIn('"binance_api_key": "configured"', result.stdout)
            self.assertNotIn("real-key", result.stdout)
            self.assertNotIn("real-secret", result.stdout)
            self.assertNotIn("real-token", result.stdout)
            self.assertNotIn("real-ai-key", result.stdout)

    def test_cli_health_reports_cli_database_path_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "override-health.sqlite3"
            env = os.environ.copy()
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["DATABASE_PATH"] = "data/autotrade.sqlite3"

            result = subprocess.run(
                [sys.executable, "-B", "-m", "autotrade.cli", "--db", str(db), "health"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=True,
            )

            self.assertIn(f'"database_path": "{str(db).replace("\\", "\\\\")}"', result.stdout)
            self.assertNotIn('"database_path": "data/autotrade.sqlite3"', result.stdout)

    def test_cli_stats_replay_and_backtest_commands_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "cli.sqlite3"
            common = [sys.executable, "-B", "-m", "autotrade.cli", "--db", str(db)]
            env = os.environ.copy()
            env["PYTHONDONTWRITEBYTECODE"] = "1"

            subprocess.run(
                common + ["demo-message", "--content", "BTC long entry 100 sl 95 tp 110"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=True,
            )
            stats = subprocess.run(
                common + ["stats", "--kol-id", "demo-kol"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=True,
            )
            replay = subprocess.run(
                common + ["replay", "--channel-id", "demo-channel"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=True,
            )
            backtest = subprocess.run(
                common + ["backtest-demo"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=True,
            )

            self.assertIn('"executed_actions": 1', stats.stdout)
            self.assertIn('"processed": 1', replay.stdout)
            self.assertIn('"trades": 1', backtest.stdout)

    def test_cli_backtest_file_runs_historical_signals_and_candles_without_live_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db = tmp_path / "file-backtest.sqlite3"
            signals_path = tmp_path / "signals.json"
            candles_path = tmp_path / "candles.json"
            signals_path.write_text(
                json.dumps(
                    [
                        {
                            "signal_id": "sig-history-1",
                            "symbol": "BTCUSDT",
                            "side": "LONG",
                            "entry_prices": [100],
                            "stop_loss": 95,
                            "take_profits": [110],
                        },
                        {
                            "signal_id": "sig-history-2",
                            "symbol": "ETHUSDT",
                            "side": "SHORT",
                            "entry_prices": [2000],
                            "stop_loss": 2050,
                            "take_profits": [1900],
                        },
                    ]
                ),
                encoding="utf-8",
            )
            candles_path.write_text(
                json.dumps(
                    {
                        "BTCUSDT": [
                            {"open": 100, "high": 106, "low": 99, "close": 105},
                            {"open": 105, "high": 111, "low": 104, "close": 110},
                        ],
                        "ETHUSDT": [
                            {"open": 2000, "high": 2010, "low": 1920, "close": 1940},
                            {"open": 1940, "high": 1950, "low": 1890, "close": 1900},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["PYTHONDONTWRITEBYTECODE"] = "1"

            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "autotrade.cli",
                    "--db",
                    str(db),
                    "backtest-file",
                    "--signals",
                    str(signals_path),
                    "--candles",
                    str(candles_path),
                    "--fee-rate",
                    "0.001",
                    "--slippage-rate",
                    "0",
                    "--save-result",
                    "--name",
                    "historical-fixture",
                ],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=True,
            )

            payload = json.loads(result.stdout)
            self.assertEqual(payload["summary"]["trades"], 2)
            self.assertEqual(payload["summary"]["wins"], 2)
            self.assertEqual(payload["trades"][0]["exit_reason"], "TAKE_PROFIT")
            self.assertEqual(payload["trades"][1]["exit_reason"], "TAKE_PROFIT")
            self.assertIn("backtest_id", payload)
            check_store = StateStore(db)
            try:
                self.assertEqual(check_store.iter_trade_actions(), [])
                self.assertEqual(check_store.iter_orders(), [])
                self.assertEqual(check_store.get_active_positions(), [])
                saved = check_store.iter_backtest_results()
                self.assertEqual(len(saved), 1)
                self.assertEqual(saved[0]["backtest_id"], payload["backtest_id"])
                self.assertEqual(saved[0]["name"], "historical-fixture")
                self.assertEqual(saved[0]["summary"]["trades"], 2)
                self.assertEqual(saved[0]["result"]["trades"][0]["exit_reason"], "TAKE_PROFIT")
            finally:
                check_store.close()

    def test_cli_discord_polling_requires_discord_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db = tmp_path / "polling.sqlite3"
            env = os.environ.copy()
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["PYTHONPATH"] = str(ROOT)
            env.pop("DISCORD_TOKEN", None)

            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "autotrade.cli",
                    "--db",
                    str(db),
                    "serve-discord-polling",
                    "--channel-id",
                    "channel-alpha",
                ],
                cwd=tmp_path,
                env=env,
                text=True,
                capture_output=True,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("DISCORD_TOKEN is required for Discord polling", result.stderr)

    def test_cli_discord_gateway_requires_discord_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db = tmp_path / "gateway.sqlite3"
            env = os.environ.copy()
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["PYTHONPATH"] = str(ROOT)
            env.pop("DISCORD_TOKEN", None)

            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "autotrade.cli",
                    "--db",
                    str(db),
                    "serve-discord-gateway",
                ],
                cwd=tmp_path,
                env=env,
                text=True,
                capture_output=True,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("DISCORD_TOKEN is required for Discord gateway", result.stderr)

    def test_cli_refresh_kol_backtest_requires_discord_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db = tmp_path / "history.sqlite3"
            env = os.environ.copy()
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["PYTHONPATH"] = str(ROOT)
            env.pop("DISCORD_TOKEN", None)

            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "autotrade.cli",
                    "--db",
                    str(db),
                    "refresh-kol-backtest",
                    "--kol-id",
                    "demo-kol",
                ],
                cwd=tmp_path,
                env=env,
                text=True,
                capture_output=True,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("DISCORD_TOKEN is required for KOL history backtest refresh", result.stderr)

    def test_cli_help_lists_discord_polling_command(self):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "autotrade.cli", "--help"],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=True,
        )

        self.assertIn("serve-discord-polling", result.stdout)
        self.assertIn("serve-discord-gateway", result.stdout)
        self.assertIn("refresh-kol-backtest", result.stdout)

    def test_cli_help_lists_binance_position_reconciliation_command(self):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "autotrade.cli", "--help"],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=True,
        )

        self.assertIn("reconcile-binance-positions", result.stdout)
        self.assertIn("rollback-drill", result.stdout)
        self.assertIn("reconcile-binance-fills", result.stdout)
        self.assertIn("serve-binance-user-data-stream", result.stdout)

    def test_cli_binance_position_reconciliation_requires_binance_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "reconcile.sqlite3"
            env = os.environ.copy()
            env["PYTHONDONTWRITEBYTECODE"] = "1"

            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "autotrade.cli",
                    "--db",
                    str(db),
                    "reconcile-binance-positions",
                ],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("--execution-mode binance-testnet is required", result.stderr)

    def test_cli_binance_testnet_mode_rejects_production_endpoint_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "production-safety.sqlite3"
            env = os.environ.copy()
            env.update(
                {
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "BINANCE_API_KEY": "key",
                    "BINANCE_API_SECRET": "secret",
                    "BINANCE_TESTNET": "false",
                }
            )

            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "autotrade.cli",
                    "--execution-mode",
                    "binance-testnet",
                    "--db",
                    str(db),
                    "demo-message",
                    "--content",
                    "BTC long entry 100 sl 95 tp 110",
                ],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("BINANCE_TESTNET=false cannot be used with --execution-mode binance-testnet", result.stderr)

    def test_cli_loads_dotenv_file_before_binance_mode_safety_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db = tmp_path / "dotenv-safety.sqlite3"
            (tmp_path / ".env").write_text(
                "\n".join(
                    [
                        "BINANCE_API_KEY=dotenv-key",
                        "BINANCE_API_SECRET=dotenv-secret",
                        "BINANCE_TESTNET=false",
                    ]
                ),
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["PYTHONPATH"] = str(ROOT)
            env.pop("BINANCE_API_KEY", None)
            env.pop("BINANCE_API_SECRET", None)
            env.pop("BINANCE_TESTNET", None)

            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "autotrade.cli",
                    "--execution-mode",
                    "binance-testnet",
                    "--db",
                    str(db),
                    "health",
                ],
                cwd=tmp_path,
                env=env,
                text=True,
                capture_output=True,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("BINANCE_TESTNET=false cannot be used with --execution-mode binance-testnet", result.stderr)
            self.assertNotIn("dotenv-key", result.stderr)
            self.assertNotIn("dotenv-secret", result.stderr)

    def test_cli_binance_fill_reconciliation_requires_binance_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "reconcile-fills.sqlite3"
            env = os.environ.copy()
            env["PYTHONDONTWRITEBYTECODE"] = "1"

            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "autotrade.cli",
                    "--db",
                    str(db),
                    "reconcile-binance-fills",
                ],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("--execution-mode binance-testnet is required", result.stderr)

    def test_cli_binance_user_data_stream_requires_binance_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "binance-stream.sqlite3"
            env = os.environ.copy()
            env["PYTHONDONTWRITEBYTECODE"] = "1"

            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "autotrade.cli",
                    "--db",
                    str(db),
                    "serve-binance-user-data-stream",
                ],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("--execution-mode binance-testnet is required", result.stderr)


if __name__ == "__main__":
    unittest.main()
