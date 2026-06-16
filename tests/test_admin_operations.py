import tempfile
import unittest
import json
from pathlib import Path

from autotrade.backup import BackupManager, RollbackDrill
from autotrade.models import ExecutionMode, KOLConfig, Role, SignalStatus, StandardSignal
from autotrade.service import CopyTradeService
from autotrade.state_store import StateStore


class ReconciliationEngine:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    def reconcile_account_positions(self):
        self.calls += 1
        return dict(self.result)


class MissingFillActionEngine:
    def reconcile_action_fills(self, action_id):
        raise KeyError(action_id)


class RecordingNotificationSink:
    def __init__(self):
        self.calls = []

    def send(self, event_type, payload):
        self.calls.append({"event_type": event_type, "payload": payload})
        return {"status": 204, "json": {}}


class AdminOperationTests(unittest.TestCase):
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
                execution_mode=ExecutionMode.REVIEW,
                max_loss_per_trade=50.0,
            )
        )

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_admin_can_approve_review_signal_and_execute_trade_action(self):
        pending = self.service.process_discord_message(
            message_id="msg-review-approve",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        self.assertEqual(pending.signal.status, "PENDING_REVIEW")

        approved = self.service.approve_signal(Role.ADMIN, pending.signal.signal_id, confirmed=True)

        self.assertTrue(approved.accepted)
        self.assertEqual(approved.trade_action.action_type, "OPEN")
        self.assertEqual(approved.trade_action.requested_by, "WEBUI")
        self.assertEqual(approved.signal.status, "EXECUTED")

    def test_admin_approval_is_blocked_by_active_circuit_breaker(self):
        pending = self.service.process_discord_message(
            message_id="msg-review-approve-circuit",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        self.service.record_circuit_breaker(
            reason="ACCOUNT_DAILY_LOSS_LIMIT",
            metric="account_daily_loss",
            value=501.0,
            threshold=500.0,
        )
        actions_before = self.store.count_trade_actions()

        approved = self.service.approve_signal(Role.ADMIN, pending.signal.signal_id, confirmed=True)

        notifications = self.store.iter_notifications()
        self.assertFalse(approved.accepted)
        self.assertEqual(approved.reject_reason, "CIRCUIT_BREAKER_ACTIVE")
        self.assertEqual(approved.signal.status, "REJECTED")
        self.assertEqual(self.store.count_trade_actions(), actions_before)
        self.assertTrue(any(row["event_type"] == "RISK_REJECTED" for row in notifications))
        self.assertEqual(notifications[-1]["payload"]["reason"], "CIRCUIT_BREAKER_ACTIVE")

    def test_readonly_cannot_approve_or_reject_review_signal(self):
        pending = self.service.process_discord_message(
            message_id="msg-review-readonly",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        with self.assertRaises(PermissionError):
            self.service.approve_signal(Role.READONLY, pending.signal.signal_id, confirmed=True)
        with self.assertRaises(PermissionError):
            self.service.reject_signal(Role.READONLY, pending.signal.signal_id, "bad idea", confirmed=True)

    def test_sensitive_service_operations_require_explicit_confirmation(self):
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
        opened = self.service.process_discord_message(
            message_id="msg-confirmation-required-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        position_id = opened.trade_action.position_id

        with self.assertRaises(PermissionError):
            self.service.trigger_emergency_stop(Role.ADMIN, reason="missing explicit confirmation")
        with self.assertRaises(PermissionError):
            self.service.manual_close_position(Role.ADMIN, position_id)
        with self.assertRaises(PermissionError):
            self.service.manual_cancel_orders(Role.ADMIN, position_id)
        with self.assertRaises(PermissionError):
            self.service.set_kol_enabled(Role.ADMIN, "kol-alpha", False)

        self.assertEqual(self.store.get_system_state("emergency_stop", "false"), "false")
        self.assertEqual(self.store.count_active_positions("kol-alpha", "BTCUSDT"), 1)

    def test_admin_can_resume_after_emergency_stop_with_confirmation(self):
        self.store.set_system_state("emergency_stop", "true")

        with self.assertRaisesRegex(PermissionError, "ADMIN_REQUIRED"):
            self.service.resume_after_emergency_stop(Role.READONLY, reason="readonly", confirmed=True)
        with self.assertRaisesRegex(PermissionError, "SECOND_CONFIRMATION_REQUIRED"):
            self.service.resume_after_emergency_stop(Role.ADMIN, reason="missing confirmation")

        result = self.service.resume_after_emergency_stop(Role.ADMIN, reason="post-drill recovery", confirmed=True)

        audit = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertEqual(result["status"], "EMERGENCY_STOP_CLEARED")
        self.assertEqual(result["reason"], "post-drill recovery")
        self.assertEqual(self.store.get_system_state("emergency_stop", "false"), "false")
        self.assertEqual(audit[-1]["event_type"], "EMERGENCY_STOP_CLEARED")
        self.assertEqual(audit[-1]["actor_role"], Role.ADMIN)
        self.assertEqual(audit[-1]["details"]["reason"], "post-drill recovery")
        self.assertEqual(notifications[-1]["event_type"], "EMERGENCY_STOP_CLEARED")
        self.assertEqual(notifications[-1]["payload"]["reason"], "post-drill recovery")

    def test_approve_missing_signal_rejects_with_audit_and_notification(self):
        result = self.service.approve_signal(Role.ADMIN, "sig-missing-approve", confirmed=True)

        audit = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "SIGNAL_NOT_FOUND")
        self.assertEqual(self.store.count_trade_actions(), 0)
        self.assertEqual(audit[-1]["event_type"], "SIGNAL_APPROVAL_REJECTED")
        self.assertEqual(audit[-1]["actor_role"], Role.ADMIN)
        self.assertEqual(audit[-1]["target_id"], "sig-missing-approve")
        self.assertEqual(audit[-1]["details"]["reason"], "SIGNAL_NOT_FOUND")
        self.assertEqual(notifications[-1]["event_type"], "SIGNAL_APPROVAL_REJECTED")
        self.assertEqual(notifications[-1]["target_id"], "sig-missing-approve")
        self.assertEqual(notifications[-1]["payload"]["reason"], "SIGNAL_NOT_FOUND")

    def test_approve_executed_signal_rejects_with_audit_without_mutation(self):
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
        executed = self.service.process_discord_message(
            message_id="msg-executed-cannot-approve",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        result = self.service.approve_signal(Role.ADMIN, executed.signal.signal_id, confirmed=True)

        stored = self.store.get_signal(executed.signal.signal_id)
        audit = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "SIGNAL_NOT_PENDING_REVIEW")
        self.assertEqual(stored.status, "EXECUTED")
        self.assertEqual(self.store.count_trade_actions(), 1)
        self.assertEqual(audit[-1]["event_type"], "SIGNAL_APPROVAL_REJECTED")
        self.assertEqual(audit[-1]["target_id"], executed.signal.signal_id)
        self.assertEqual(audit[-1]["details"]["reason"], "SIGNAL_NOT_PENDING_REVIEW")
        self.assertEqual(notifications[-1]["event_type"], "SIGNAL_APPROVAL_REJECTED")
        self.assertEqual(notifications[-1]["payload"]["reason"], "SIGNAL_NOT_PENDING_REVIEW")

    def test_approve_orphan_review_signal_rejects_with_audit_and_notification(self):
        signal = StandardSignal(
            signal_id="sig-orphan-review",
            source_channel_id="missing-channel",
            kol_id="missing-kol",
            raw_message_id="msg-orphan-review",
            symbol="BTCUSDT",
            side="LONG",
            entry_type="MARKET",
            entry_prices=[100.0],
            stop_loss=95.0,
            take_profits=[110.0],
            leverage=None,
            confidence=0.9,
            evidence="orphan review signal",
            status=SignalStatus.PENDING_REVIEW,
        )
        self.store.save_signal(signal)

        result = self.service.approve_signal(Role.ADMIN, signal.signal_id, confirmed=True)

        stored = self.store.get_signal(signal.signal_id)
        audit = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "KOL_CONFIG_NOT_FOUND")
        self.assertEqual(stored.status, "PENDING_REVIEW")
        self.assertEqual(self.store.count_trade_actions(), 0)
        self.assertEqual(audit[-1]["event_type"], "SIGNAL_APPROVAL_REJECTED")
        self.assertEqual(audit[-1]["target_id"], signal.signal_id)
        self.assertEqual(audit[-1]["details"]["reason"], "KOL_CONFIG_NOT_FOUND")
        self.assertEqual(notifications[-1]["event_type"], "SIGNAL_APPROVAL_REJECTED")
        self.assertEqual(notifications[-1]["payload"]["reason"], "KOL_CONFIG_NOT_FOUND")

    def test_reject_missing_signal_rejects_with_audit_and_notification(self):
        result = self.service.reject_signal(Role.ADMIN, "sig-missing-reject", "bad idea", confirmed=True)

        audit = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "SIGNAL_NOT_FOUND")
        self.assertEqual(audit[-1]["event_type"], "SIGNAL_MANUAL_REJECTION_REJECTED")
        self.assertEqual(audit[-1]["actor_role"], Role.ADMIN)
        self.assertEqual(audit[-1]["target_id"], "sig-missing-reject")
        self.assertEqual(audit[-1]["details"]["reason"], "SIGNAL_NOT_FOUND")
        self.assertEqual(notifications[-1]["event_type"], "SIGNAL_MANUAL_REJECTION_REJECTED")
        self.assertEqual(notifications[-1]["target_id"], "sig-missing-reject")
        self.assertEqual(notifications[-1]["payload"]["reason"], "SIGNAL_NOT_FOUND")

    def test_manual_reject_does_not_mutate_executed_signal(self):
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
        executed = self.service.process_discord_message(
            message_id="msg-executed-cannot-manual-reject",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        result = self.service.reject_signal(Role.ADMIN, executed.signal.signal_id, "too late", confirmed=True)

        stored = self.store.get_signal(executed.signal.signal_id)
        audit = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "SIGNAL_NOT_PENDING_REVIEW")
        self.assertEqual(stored.status, "EXECUTED")
        self.assertIsNone(stored.reject_reason)
        self.assertEqual(audit[-1]["event_type"], "SIGNAL_MANUAL_REJECTION_REJECTED")
        self.assertEqual(audit[-1]["target_id"], executed.signal.signal_id)
        self.assertEqual(audit[-1]["details"]["reason"], "SIGNAL_NOT_PENDING_REVIEW")
        self.assertEqual(notifications[-1]["event_type"], "SIGNAL_MANUAL_REJECTION_REJECTED")
        self.assertEqual(notifications[-1]["payload"]["reason"], "SIGNAL_NOT_PENDING_REVIEW")

    def test_admin_can_reject_review_signal_with_audit_reason(self):
        pending = self.service.process_discord_message(
            message_id="msg-review-reject",
            channel_id="channel-alpha",
            author="kol",
            content="ETH short entry 1000 sl 1050 tp 900",
        )

        rejected = self.service.reject_signal(Role.ADMIN, pending.signal.signal_id, "manual reject", confirmed=True)

        self.assertFalse(rejected.accepted)
        self.assertEqual(rejected.signal.status, "REJECTED")
        self.assertEqual(rejected.signal.reject_reason, "MANUAL_REJECT: manual reject")
        audit = self.store.iter_audit_logs()
        self.assertTrue(any(row["event_type"] == "SIGNAL_MANUALLY_REJECTED" for row in audit))

    def test_manual_close_position_requires_admin_and_creates_trade_action(self):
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
        opened = self.service.process_discord_message(
            message_id="msg-manual-close-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        position_id = opened.trade_action.position_id

        with self.assertRaises(PermissionError):
            self.service.manual_close_position(Role.READONLY, position_id, confirmed=True)

        closed = self.service.manual_close_position(Role.ADMIN, position_id, confirmed=True)
        self.assertTrue(closed.accepted)
        self.assertEqual(closed.trade_action.action_type, "CLOSE_FULL")
        self.assertEqual(closed.trade_action.requested_by, "WEBUI")
        self.assertEqual(self.store.count_active_positions("kol-alpha", "BTCUSDT"), 0)

    def test_manual_close_rejects_when_kol_config_is_missing(self):
        self.store.open_position(
            position_id="pos-close-orphan",
            kol_id="missing-kol",
            channel_id="missing-channel",
            symbol="BTCUSDT",
            side="LONG",
            quantity=1.0,
            entry_price=100.0,
            stop_loss=95.0,
            take_profits=[110.0],
            source_action_id="act-orphan",
        )

        result = self.service.manual_close_position(Role.ADMIN, "pos-close-orphan", confirmed=True)

        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "KOL_CONFIG_NOT_FOUND")
        self.assertEqual(self.store.count_active_positions("missing-kol", "BTCUSDT"), 1)
        self.assertEqual(self.store.count_trade_actions(), 0)
        audit = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertEqual(audit[-1]["event_type"], "MANUAL_POSITION_CLOSE_REJECTED")
        self.assertEqual(audit[-1]["actor_role"], Role.ADMIN)
        self.assertEqual(audit[-1]["target_id"], "pos-close-orphan")
        self.assertEqual(audit[-1]["details"]["reason"], "KOL_CONFIG_NOT_FOUND")
        self.assertEqual(audit[-1]["details"]["symbol"], "BTCUSDT")
        self.assertEqual(notifications[-1]["event_type"], "MANUAL_POSITION_CLOSE_REJECTED")
        self.assertEqual(notifications[-1]["payload"]["reason"], "KOL_CONFIG_NOT_FOUND")
        self.assertEqual(notifications[-1]["payload"]["position_id"], "pos-close-orphan")

    def test_manual_close_rejects_missing_position_with_audit_and_notification(self):
        result = self.service.manual_close_position(Role.ADMIN, "pos-close-missing", confirmed=True)

        audit = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "POSITION_NOT_FOUND")
        self.assertEqual(self.store.count_trade_actions(), 0)
        self.assertEqual(audit[-1]["event_type"], "MANUAL_POSITION_CLOSE_REJECTED")
        self.assertEqual(audit[-1]["actor_role"], Role.ADMIN)
        self.assertEqual(audit[-1]["target_id"], "pos-close-missing")
        self.assertEqual(audit[-1]["details"]["reason"], "POSITION_NOT_FOUND")
        self.assertEqual(audit[-1]["details"]["position_id"], "pos-close-missing")
        self.assertEqual(notifications[-1]["event_type"], "MANUAL_POSITION_CLOSE_REJECTED")
        self.assertEqual(notifications[-1]["target_id"], "pos-close-missing")
        self.assertEqual(notifications[-1]["payload"]["reason"], "POSITION_NOT_FOUND")

    def test_manual_close_rejects_inactive_position_with_audit_and_notification(self):
        self.store.open_position(
            position_id="pos-close-inactive",
            kol_id="kol-alpha",
            channel_id="channel-alpha",
            symbol="BTCUSDT",
            side="LONG",
            quantity=1.0,
            entry_price=100.0,
            stop_loss=95.0,
            take_profits=[110.0],
            source_action_id="act-inactive",
        )
        self.store.close_position("pos-close-inactive")

        result = self.service.manual_close_position(Role.ADMIN, "pos-close-inactive", confirmed=True)

        audit = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "POSITION_NOT_ACTIVE")
        self.assertEqual(self.store.count_trade_actions(), 0)
        self.assertEqual(audit[-1]["event_type"], "MANUAL_POSITION_CLOSE_REJECTED")
        self.assertEqual(audit[-1]["actor_role"], Role.ADMIN)
        self.assertEqual(audit[-1]["details"]["reason"], "POSITION_NOT_ACTIVE")
        self.assertEqual(audit[-1]["details"]["position_id"], "pos-close-inactive")
        self.assertEqual(notifications[-1]["event_type"], "MANUAL_POSITION_CLOSE_REJECTED")
        self.assertEqual(notifications[-1]["payload"]["reason"], "POSITION_NOT_ACTIVE")

    def test_admin_can_cancel_position_orders_through_trade_action(self):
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
        opened = self.service.process_discord_message(
            message_id="msg-manual-cancel-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        position_id = opened.trade_action.position_id

        with self.assertRaises(PermissionError):
            self.service.manual_cancel_orders(Role.READONLY, position_id, confirmed=True)

        canceled = self.service.manual_cancel_orders(Role.ADMIN, position_id, confirmed=True)

        self.assertTrue(canceled.accepted)
        self.assertEqual(canceled.trade_action.action_type, "CANCEL_ENTRY")
        self.assertEqual(canceled.trade_action.requested_by, "WEBUI")
        self.assertEqual(canceled.trade_action.position_id, position_id)
        trace = self.store.get_action_trace(canceled.trade_action.action_id)
        self.assertEqual(trace["action"]["raw_message_id"], None)
        self.assertEqual(trace["orders"][0]["order_type"], "SIMULATED_CANCEL_ENTRY")

    def test_manual_cancel_rejects_when_kol_config_is_missing(self):
        self.store.open_position(
            position_id="pos-orphan",
            kol_id="missing-kol",
            channel_id="missing-channel",
            symbol="BTCUSDT",
            side="LONG",
            quantity=1.0,
            entry_price=100.0,
            stop_loss=95.0,
            take_profits=[110.0],
            source_action_id="act-orphan",
        )

        result = self.service.manual_cancel_orders(Role.ADMIN, "pos-orphan", confirmed=True)

        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "KOL_CONFIG_NOT_FOUND")
        self.assertEqual(self.store.count_trade_actions(), 0)
        audit = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertEqual(audit[-1]["event_type"], "MANUAL_ORDERS_CANCEL_REJECTED")
        self.assertEqual(audit[-1]["actor_role"], Role.ADMIN)
        self.assertEqual(audit[-1]["target_id"], "pos-orphan")
        self.assertEqual(audit[-1]["details"]["reason"], "KOL_CONFIG_NOT_FOUND")
        self.assertEqual(audit[-1]["details"]["symbol"], "BTCUSDT")
        self.assertEqual(notifications[-1]["event_type"], "MANUAL_ORDERS_CANCEL_REJECTED")
        self.assertEqual(notifications[-1]["payload"]["reason"], "KOL_CONFIG_NOT_FOUND")
        self.assertEqual(notifications[-1]["payload"]["position_id"], "pos-orphan")

    def test_manual_cancel_rejects_missing_position_with_audit_and_notification(self):
        result = self.service.manual_cancel_orders(Role.ADMIN, "pos-cancel-missing", confirmed=True)

        audit = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "POSITION_NOT_FOUND")
        self.assertEqual(self.store.count_trade_actions(), 0)
        self.assertEqual(audit[-1]["event_type"], "MANUAL_ORDERS_CANCEL_REJECTED")
        self.assertEqual(audit[-1]["actor_role"], Role.ADMIN)
        self.assertEqual(audit[-1]["target_id"], "pos-cancel-missing")
        self.assertEqual(audit[-1]["details"]["reason"], "POSITION_NOT_FOUND")
        self.assertEqual(audit[-1]["details"]["position_id"], "pos-cancel-missing")
        self.assertEqual(notifications[-1]["event_type"], "MANUAL_ORDERS_CANCEL_REJECTED")
        self.assertEqual(notifications[-1]["target_id"], "pos-cancel-missing")
        self.assertEqual(notifications[-1]["payload"]["reason"], "POSITION_NOT_FOUND")

    def test_manual_cancel_rejects_inactive_position_with_audit_and_notification(self):
        self.store.open_position(
            position_id="pos-cancel-inactive",
            kol_id="kol-alpha",
            channel_id="channel-alpha",
            symbol="BTCUSDT",
            side="LONG",
            quantity=1.0,
            entry_price=100.0,
            stop_loss=95.0,
            take_profits=[110.0],
            source_action_id="act-cancel-inactive",
        )
        self.store.close_position("pos-cancel-inactive")

        result = self.service.manual_cancel_orders(Role.ADMIN, "pos-cancel-inactive", confirmed=True)

        audit = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "POSITION_NOT_ACTIVE")
        self.assertEqual(self.store.count_trade_actions(), 0)
        self.assertEqual(audit[-1]["event_type"], "MANUAL_ORDERS_CANCEL_REJECTED")
        self.assertEqual(audit[-1]["actor_role"], Role.ADMIN)
        self.assertEqual(audit[-1]["details"]["reason"], "POSITION_NOT_ACTIVE")
        self.assertEqual(audit[-1]["details"]["position_id"], "pos-cancel-inactive")
        self.assertEqual(notifications[-1]["event_type"], "MANUAL_ORDERS_CANCEL_REJECTED")
        self.assertEqual(notifications[-1]["payload"]["reason"], "POSITION_NOT_ACTIVE")

    def test_admin_can_create_or_update_kol_config_with_confirmation(self):
        config = KOLConfig(
            kol_id="kol-beta",
            channel_id="channel-beta",
            name="Beta KOL",
            enabled=True,
            execution_mode=ExecutionMode.AUTO,
            max_loss_per_trade=25.0,
            default_sl_percent=0.03,
            rr_template=(1.5, 3.0),
            min_confidence=0.8,
            max_active_positions=2,
            min_quantity=0.01,
            min_notional=10.0,
        )

        with self.assertRaises(PermissionError):
            self.service.upsert_kol_config(Role.READONLY, config, confirmed=True)
        with self.assertRaises(PermissionError):
            self.service.upsert_kol_config(Role.ADMIN, config, confirmed=False)

        self.service.upsert_kol_config(Role.ADMIN, config, confirmed=True)
        saved = self.store.get_kol_config("kol-beta")

        self.assertEqual(saved.channel_id, "channel-beta")
        self.assertEqual(saved.execution_mode, ExecutionMode.AUTO)
        self.assertEqual(saved.max_loss_per_trade, 25.0)
        self.assertEqual(saved.default_sl_percent, 0.03)
        self.assertEqual(saved.rr_template, (1.5, 3.0))
        routed = self.service.process_discord_message(
            message_id="msg-beta-config",
            channel_id="channel-beta",
            author="kol",
            content="ETH long entry 1000",
        )
        self.assertTrue(routed.accepted)
        self.assertEqual(routed.signal.stop_loss, 970.0)
        self.assertEqual(routed.signal.take_profits, [1045.0, 1090.0])
        self.assertTrue(any(row["event_type"] == "KOL_CONFIG_UPSERTED" for row in self.store.iter_audit_logs()))

    def test_kol_pause_and_resume_emit_notifications(self):
        self.service.set_kol_enabled(Role.ADMIN, "kol-alpha", False, confirmed=True)
        self.service.set_kol_enabled(Role.ADMIN, "kol-alpha", True, confirmed=True)

        notifications = self.store.iter_notifications()
        events = [row["event_type"] for row in notifications]
        self.assertIn("KOL_PAUSED", events)
        self.assertIn("KOL_RESUMED", events)
        self.assertEqual(notifications[-2]["payload"]["kol_id"], "kol-alpha")
        self.assertEqual(notifications[-1]["payload"]["enabled"], True)

    def test_kol_enablement_missing_config_rejects_with_audit_and_notification(self):
        result = self.service.set_kol_enabled(Role.ADMIN, "missing-kol", False, confirmed=True)

        audit = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertFalse(result["accepted"])
        self.assertEqual(result["reject_reason"], "KOL_CONFIG_NOT_FOUND")
        self.assertEqual(audit[-1]["event_type"], "KOL_ENABLEMENT_REJECTED")
        self.assertEqual(audit[-1]["actor_role"], Role.ADMIN)
        self.assertEqual(audit[-1]["target_id"], "missing-kol")
        self.assertEqual(audit[-1]["details"]["reason"], "KOL_CONFIG_NOT_FOUND")
        self.assertEqual(audit[-1]["details"]["enabled"], False)
        self.assertEqual(notifications[-1]["event_type"], "KOL_ENABLEMENT_REJECTED")
        self.assertEqual(notifications[-1]["target_id"], "missing-kol")
        self.assertEqual(notifications[-1]["payload"]["reason"], "KOL_CONFIG_NOT_FOUND")
        self.assertEqual(notifications[-1]["payload"]["enabled"], False)

    def test_audit_log_delete_requires_confirmation_and_keeps_deletion_record(self):
        self.service.process_discord_message(
            message_id="msg-audit-delete",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        before_count = len(self.store.iter_audit_logs())
        self.assertGreater(before_count, 0)

        with self.assertRaises(PermissionError):
            self.service.delete_audit_logs(Role.ADMIN, reason="cleanup", confirmed=False)

        result = self.service.delete_audit_logs(Role.ADMIN, reason="cleanup", confirmed=True)
        remaining = self.store.iter_audit_logs()
        self.assertEqual(result["deleted_count"], before_count)
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["event_type"], "AUDIT_LOGS_DELETED")
        self.assertEqual(remaining[0]["details"]["reason"], "cleanup")
        self.assertEqual(remaining[0]["details"]["scope"], "all_audit_logs")

    def test_backup_and_restore_preserve_action_trace(self):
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
        opened = self.service.process_discord_message(
            message_id="msg-backup",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        backup_path = Path(self.tmp.name) / "backup.sqlite3"
        restored_path = Path(self.tmp.name) / "restored.sqlite3"
        manager = BackupManager(self.store)

        manager.create_backup(backup_path)
        self.store.close()
        BackupManager.restore_backup(backup_path, restored_path)
        restored = StateStore(restored_path)
        try:
            trace = restored.get_action_trace(opened.trade_action.action_id)
        finally:
            restored.close()

        self.assertEqual(trace["raw_message"]["message_id"], "msg-backup")
        self.assertEqual(trace["action"]["action_id"], opened.trade_action.action_id)

    def test_backup_manager_writes_manifest_and_verifies_backup_integrity(self):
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
        self.service.process_discord_message(
            message_id="msg-backup-manifest",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        backup_path = Path(self.tmp.name) / "manifest-backup.sqlite3"
        manager = BackupManager(self.store)

        manifest_path = manager.create_backup_manifest(backup_path)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        verification = BackupManager.verify_backup(backup_path, manifest_path)

        self.assertEqual(manifest["backup_path"], str(backup_path))
        self.assertEqual(manifest["tables"]["trade_actions"], 1)
        self.assertEqual(verification["status"], "ok")
        self.assertEqual(verification["manifest_path"], str(manifest_path))

        backup_path.write_bytes(backup_path.read_bytes() + b"tampered")
        tampered = BackupManager.verify_backup(backup_path, manifest_path)
        self.assertEqual(tampered["status"], "failed")
        self.assertIn("SHA256_MISMATCH", tampered["reasons"])

    def test_rollback_drill_verifies_backup_before_restore(self):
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
        opened = self.service.process_discord_message(
            message_id="msg-rollback-drill",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        backup_path = Path(self.tmp.name) / "rollback-source.sqlite3"
        restore_target = Path(self.tmp.name) / "rollback-target.sqlite3"
        manager = BackupManager(self.store)
        manifest_path = manager.create_backup_manifest(backup_path)

        dry_run = RollbackDrill(backup_path, restore_target, manifest_path).run(execute=False)

        self.assertEqual(dry_run["status"], "verified")
        self.assertFalse(restore_target.exists())
        executed = RollbackDrill(backup_path, restore_target, manifest_path).run(execute=True)
        self.assertEqual(executed["status"], "restored")
        self.assertEqual(executed["verification"]["status"], "ok")
        restored = StateStore(restore_target)
        try:
            trace = restored.get_action_trace(opened.trade_action.action_id)
        finally:
            restored.close()
        self.assertEqual(trace["raw_message"]["message_id"], "msg-rollback-drill")

    def test_rollback_drill_rejects_invalid_backup(self):
        backup_path = Path(self.tmp.name) / "missing.sqlite3"
        restore_target = Path(self.tmp.name) / "rollback-target.sqlite3"

        result = RollbackDrill(backup_path, restore_target).run(execute=True)

        self.assertEqual(result["status"], "failed")
        self.assertIn("BACKUP_MISSING", result["verification"]["reasons"])
        self.assertFalse(restore_target.exists())

    def test_admin_can_trigger_account_position_reconciliation_with_notification(self):
        engine = ReconciliationEngine({"updated": 1, "closed": 1, "failed": 0})
        service = CopyTradeService(self.store, execution_engine=engine)

        with self.assertRaises(PermissionError):
            service.reconcile_account_positions(Role.READONLY, confirmed=True)
        with self.assertRaises(PermissionError):
            service.reconcile_account_positions(Role.ADMIN, confirmed=False)

        result = service.reconcile_account_positions(Role.ADMIN, confirmed=True)

        audit = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertEqual(engine.calls, 1)
        self.assertEqual(result, {"updated": 1, "closed": 1, "failed": 0})
        self.assertTrue(any(row["event_type"] == "ACCOUNT_POSITIONS_RECONCILED" for row in audit))
        self.assertTrue(any(row["event_type"] == "ACCOUNT_POSITIONS_RECONCILED" for row in notifications))

    def test_account_position_reconciliation_failures_emit_failure_notification(self):
        engine = ReconciliationEngine({"updated": 0, "closed": 0, "failed": 1})
        service = CopyTradeService(self.store, execution_engine=engine)

        result = service.reconcile_account_positions(Role.ADMIN, confirmed=True)

        notifications = self.store.iter_notifications()
        self.assertEqual(result["failed"], 1)
        self.assertTrue(any(row["event_type"] == "ACCOUNT_POSITION_RECONCILIATION_FAILED" for row in notifications))

    def test_account_position_reconciliation_unavailable_is_audited_and_notified(self):
        with self.assertRaises(RuntimeError) as raised:
            self.service.reconcile_account_positions(Role.ADMIN, confirmed=True)

        audit = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertEqual(str(raised.exception), "ACCOUNT_POSITION_RECONCILIATION_UNAVAILABLE")
        self.assertEqual(audit[-1]["event_type"], "ACCOUNT_POSITION_RECONCILIATION_REJECTED")
        self.assertEqual(audit[-1]["actor_role"], Role.ADMIN)
        self.assertEqual(audit[-1]["details"]["reason"], "ACCOUNT_POSITION_RECONCILIATION_UNAVAILABLE")
        self.assertEqual(notifications[-1]["event_type"], "ACCOUNT_POSITION_RECONCILIATION_REJECTED")
        self.assertEqual(notifications[-1]["payload"]["reason"], "ACCOUNT_POSITION_RECONCILIATION_UNAVAILABLE")

    def test_fill_reconciliation_unavailable_is_audited_and_notified(self):
        with self.assertRaises(RuntimeError) as raised:
            self.service.reconcile_action_fills(Role.ADMIN, "act-missing-fill-reconcile", confirmed=True)

        audit = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertEqual(str(raised.exception), "BINANCE_FILL_RECONCILIATION_UNAVAILABLE")
        self.assertEqual(audit[-1]["event_type"], "BINANCE_FILL_RECONCILIATION_REJECTED")
        self.assertEqual(audit[-1]["actor_role"], Role.ADMIN)
        self.assertEqual(audit[-1]["target_id"], "act-missing-fill-reconcile")
        self.assertEqual(audit[-1]["details"]["reason"], "BINANCE_FILL_RECONCILIATION_UNAVAILABLE")
        self.assertEqual(notifications[-1]["event_type"], "BINANCE_FILL_RECONCILIATION_REJECTED")
        self.assertEqual(notifications[-1]["target_id"], "act-missing-fill-reconcile")
        self.assertEqual(notifications[-1]["payload"]["reason"], "BINANCE_FILL_RECONCILIATION_UNAVAILABLE")

    def test_fill_reconciliation_missing_action_is_audited_and_notified(self):
        service = CopyTradeService(self.store, execution_engine=MissingFillActionEngine())

        with self.assertRaises(KeyError):
            service.reconcile_action_fills(Role.ADMIN, "act-missing-fill-action", confirmed=True)

        audit = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertEqual(audit[-1]["event_type"], "BINANCE_FILL_RECONCILIATION_REJECTED")
        self.assertEqual(audit[-1]["actor_role"], Role.ADMIN)
        self.assertEqual(audit[-1]["target_id"], "act-missing-fill-action")
        self.assertEqual(audit[-1]["details"]["reason"], "TRADE_ACTION_NOT_FOUND")
        self.assertEqual(notifications[-1]["event_type"], "BINANCE_FILL_RECONCILIATION_REJECTED")
        self.assertEqual(notifications[-1]["target_id"], "act-missing-fill-action")
        self.assertEqual(notifications[-1]["payload"]["reason"], "TRADE_ACTION_NOT_FOUND")

    def test_service_notification_sink_receives_redacted_payloads(self):
        sink = RecordingNotificationSink()
        service = CopyTradeService(self.store, notification_sink=sink)

        service.notifier.dispatch(
            "BINANCE_ERROR",
            "act-sensitive",
            {"symbol": "BTCUSDT", "api_secret": "plain-secret"},
        )

        stored = self.store.iter_notifications()[-1]
        self.assertEqual(sink.calls[0]["event_type"], "BINANCE_ERROR")
        self.assertEqual(sink.calls[0]["payload"]["api_secret"], "[REDACTED]")
        self.assertEqual(stored["payload"]["api_secret"], "[REDACTED]")


if __name__ == "__main__":
    unittest.main()
