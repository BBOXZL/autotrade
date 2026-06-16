import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from autotrade.adapters.binance import BinanceUSDTMAdapter
from autotrade.execution_engine import BinanceExecutionEngine
from autotrade.ops import BinanceSymbolRuleRefresher
from autotrade.models import ActionStatus, ExecutionMode, KOLConfig, Role
from autotrade.service import CopyTradeService
from autotrade.state_store import StateStore


class FakeHTTPClient:
    def __init__(self):
        self.calls = []
        self.next_order_id = 1000

    def request(self, method, url, headers=None, body=None, timeout=10):
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "body": body})
        self.next_order_id += 1
        return {"status": 200, "json": {"orderId": self.next_order_id, "status": "NEW"}}


class ExchangeInfoHTTPClient:
    def __init__(self):
        self.calls = []

    def request(self, method, url, headers=None, body=None, timeout=10):
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "body": body})
        return {
            "status": 200,
            "json": {
                "symbols": [
                    {
                        "symbol": "BTCUSDT",
                        "filters": [
                            {"filterType": "PRICE_FILTER", "tickSize": "0.10"},
                            {"filterType": "LOT_SIZE", "minQty": "0.001", "stepSize": "0.001"},
                            {"filterType": "MIN_NOTIONAL", "notional": "100"},
                        ],
                    }
                ]
            },
        }


class EmptyExchangeInfoHTTPClient:
    def __init__(self):
        self.calls = []

    def request(self, method, url, headers=None, body=None, timeout=10):
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "body": body})
        return {"status": 200, "json": {"symbols": []}}


class FailingHTTPClient:
    def __init__(self):
        self.calls = []

    def request(self, method, url, headers=None, body=None, timeout=10):
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "body": body})
        return {"status": 400, "json": {"code": -2019, "msg": "Margin is insufficient."}}


class SequenceHTTPClient:
    def __init__(self, responses):
        self.calls = []
        self.responses = list(responses)

    def request(self, method, url, headers=None, body=None, timeout=10):
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "body": body})
        return self.responses.pop(0)


class QueryOrderHTTPClient(FakeHTTPClient):
    def request(self, method, url, headers=None, body=None, timeout=10):
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "body": body})
        if "/fapi/v1/order" in url and method == "GET":
            return {"status": 200, "json": {"orderId": 1001, "status": "FILLED", "executedQty": "10"}}
        self.next_order_id += 1
        return {"status": 200, "json": {"orderId": self.next_order_id, "status": "NEW"}}


class RealizedPnlQueryHTTPClient(FakeHTTPClient):
    def request(self, method, url, headers=None, body=None, timeout=10):
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "body": body})
        if "/fapi/v1/order" in url and method == "GET":
            return {
                "status": 200,
                "json": {
                    "orderId": 1001,
                    "status": "FILLED",
                    "executedQty": "10",
                    "avgPrice": "95",
                    "realizedPnl": "-12.5",
                },
            }
        self.next_order_id += 1
        return {"status": 200, "json": {"orderId": self.next_order_id, "status": "NEW"}}


class PartialFillQueryHTTPClient(FakeHTTPClient):
    def request(self, method, url, headers=None, body=None, timeout=10):
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "body": body})
        if "/fapi/v1/order" in url and method == "GET":
            return {
                "status": 200,
                "json": {
                    "orderId": 1001,
                    "status": "PARTIALLY_FILLED",
                    "executedQty": "6.5",
                    "avgPrice": "100.25",
                },
            }
        self.next_order_id += 1
        return {"status": 200, "json": {"orderId": self.next_order_id, "status": "NEW"}}


class PositionRiskHTTPClient(FakeHTTPClient):
    def __init__(self, snapshots):
        super().__init__()
        self.snapshots = list(snapshots)

    def request(self, method, url, headers=None, body=None, timeout=10):
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "body": body})
        if "/fapi/v2/positionRisk" in url and method == "GET":
            return {"status": 200, "json": self.snapshots.pop(0)}
        return super().request(method, url, headers=headers, body=body, timeout=timeout)


class FailingPositionRiskHTTPClient(FakeHTTPClient):
    def request(self, method, url, headers=None, body=None, timeout=10):
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "body": body})
        if "/fapi/v2/positionRisk" in url and method == "GET":
            return {"status": 500, "json": {"code": -1001, "msg": "Internal error."}}
        return super().request(method, url, headers=headers, body=body, timeout=timeout)


class UserTradesHTTPClient(FakeHTTPClient):
    def __init__(self, trades_by_order_id):
        super().__init__()
        self.trades_by_order_id = trades_by_order_id

    def request(self, method, url, headers=None, body=None, timeout=10):
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "body": body})
        if "/fapi/v1/userTrades" in url and method == "GET":
            order_id = parse_qs(urlparse(url).query)["orderId"][0]
            return {"status": 200, "json": self.trades_by_order_id.get(order_id, [])}
        self.next_order_id += 1
        return {"status": 200, "json": {"orderId": self.next_order_id, "status": "NEW"}}


class UserDataStreamHTTPClient:
    def __init__(self):
        self.calls = []

    def request(self, method, url, headers=None, body=None, timeout=10):
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "body": body, "timeout": timeout})
        if method == "POST" and "/fapi/v1/listenKey" in url:
            return {"status": 200, "json": {"listenKey": "listen-key-123"}}
        return {"status": 200, "json": {}}


class EmergencyStopFailingEngine:
    def __init__(self, store):
        self.store = store

    def execute_open(self, action, signal):
        action.status = ActionStatus.EXECUTED
        action.exchange_order_ids.append("open-ok")
        action.position_id = "pos-emergency-fail"
        self.store.save_trade_action(action)
        self.store.open_position(
            position_id=action.position_id,
            kol_id=action.kol_id,
            channel_id=signal.source_channel_id,
            symbol=signal.symbol,
            side=signal.side,
            quantity=action.calculated_quantity,
            entry_price=signal.entry_prices[0],
            stop_loss=signal.stop_loss,
            take_profits=signal.take_profits,
            source_action_id=action.action_id,
        )
        return action

    def execute_management(self, action):
        action.status = ActionStatus.FAILED
        action.error_reason = "CANCEL_FAILED"
        self.store.save_trade_action(action)
        return action

    def execute_close(self, action):
        action.status = ActionStatus.FAILED
        action.error_reason = "CLOSE_FAILED"
        self.store.save_trade_action(action)
        return action


class BinanceLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "autotrade.sqlite3"
        self.store = StateStore(self.db_path)
        self.http = FakeHTTPClient()
        self.adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=self.http)
        self.engine = BinanceExecutionEngine(self.store, self.adapter)
        self.service = CopyTradeService(self.store, execution_engine=self.engine)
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

    def test_open_submits_entry_take_profit_and_stop_loss_orders(self):
        result = self.service.process_discord_message(
            message_id="msg-protected-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        self.assertTrue(result.accepted)
        bodies = [call["body"] for call in self.http.calls]
        self.assertEqual(len(bodies), 3)
        self.assertIn("type=LIMIT", bodies[0])
        self.assertIn("type=TAKE_PROFIT_MARKET", bodies[1])
        self.assertIn("stopPrice=110", bodies[1])
        self.assertIn("type=STOP_MARKET", bodies[2])
        self.assertIn("stopPrice=95", bodies[2])
        self.assertEqual(len(result.trade_action.exchange_order_ids), 3)

        client_order_ids = [parse_qs(body)["newClientOrderId"][0] for body in bodies]
        self.assertEqual(len(set(client_order_ids)), 3)

    def test_short_position_close_uses_buy_side(self):
        opened = self.service.process_discord_message(
            message_id="msg-short-open",
            channel_id="channel-alpha",
            author="kol",
            content="ETH short entry 1000 sl 1050 tp 900",
        )
        self.http.calls.clear()

        closed = self.service.process_management_message(
            message_id="msg-short-close",
            channel_id="channel-alpha",
            author="kol",
            content="close ETH",
        )

        self.assertTrue(opened.accepted)
        self.assertTrue(closed.accepted)
        self.assertIn("side=BUY", self.http.calls[0]["body"])

    def test_binance_partial_close_reduces_local_position_quantity(self):
        opened = self.service.process_discord_message(
            message_id="msg-binance-partial-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        original_position = self.store.get_position(opened.trade_action.position_id)
        self.http.calls.clear()

        partial = self.service.process_management_message(
            message_id="msg-binance-partial-close",
            channel_id="channel-alpha",
            author="kol",
            content="partial close BTC 50%",
        )

        updated_position = self.store.get_position(opened.trade_action.position_id)
        self.assertTrue(partial.accepted)
        self.assertEqual(partial.trade_action.action_type, "CLOSE_PARTIAL")
        self.assertEqual(partial.trade_action.calculated_quantity, original_position["quantity"] / 2)
        self.assertIn("type=MARKET", self.http.calls[0]["body"])
        self.assertIn("side=SELL", self.http.calls[0]["body"])
        self.assertIn("reduceOnly=true", self.http.calls[0]["body"])
        self.assertIn("quantity=5", self.http.calls[0]["body"])
        self.assertEqual(updated_position["status"], "ACTIVE")
        self.assertEqual(updated_position["quantity"], original_position["quantity"] / 2)

    def test_binance_add_position_increases_local_position_quantity(self):
        opened = self.service.process_discord_message(
            message_id="msg-binance-add-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        original_position = self.store.get_position(opened.trade_action.position_id)
        self.http.calls.clear()

        add = self.service.process_management_message(
            message_id="msg-binance-add",
            channel_id="channel-alpha",
            author="kol",
            content="add BTC 50%",
        )

        updated_position = self.store.get_position(opened.trade_action.position_id)
        self.assertTrue(add.accepted)
        self.assertEqual(add.trade_action.action_type, "ADD_POSITION")
        self.assertEqual(add.trade_action.calculated_quantity, original_position["quantity"] / 2)
        self.assertIn("type=MARKET", self.http.calls[0]["body"])
        self.assertIn("side=BUY", self.http.calls[0]["body"])
        self.assertIn("quantity=5", self.http.calls[0]["body"])
        self.assertNotIn("reduceOnly=true", self.http.calls[0]["body"])
        self.assertEqual(updated_position["quantity"], original_position["quantity"] * 1.5)

    def test_move_sl_and_cancel_entry_submit_binance_requests(self):
        opened = self.service.process_discord_message(
            message_id="msg-move-cancel-open",
            channel_id="channel-alpha",
            author="kol",
            content="SOL long entry 100 sl 95 tp 110",
        )
        self.http.calls.clear()

        move = self.service.process_management_message(
            message_id="msg-move-sl",
            channel_id="channel-alpha",
            author="kol",
            content="move sl SOL 98",
        )
        cancel = self.service.process_management_message(
            message_id="msg-cancel-entry",
            channel_id="channel-alpha",
            author="kol",
            content="cancel SOL",
        )

        self.assertTrue(opened.accepted)
        self.assertTrue(move.accepted)
        self.assertTrue(cancel.accepted)
        request_bodies = "\n".join(call["body"] or "" for call in self.http.calls)
        self.assertIn("type=STOP_MARKET", request_bodies)
        self.assertIn("stopPrice=98", request_bodies)
        self.assertTrue(any("/fapi/v1/allOpenOrders" in call["url"] for call in self.http.calls))

    def test_binance_open_failure_does_not_mark_signal_executed(self):
        failing_http = FailingHTTPClient()
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=failing_http)
        service = CopyTradeService(self.store, execution_engine=BinanceExecutionEngine(self.store, adapter))

        result = service.process_discord_message(
            message_id="msg-binance-open-error",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "BINANCE_EXECUTION_FAILED")
        self.assertEqual(result.signal.status, "REJECTED")
        self.assertEqual(result.trade_action.status, "FAILED")
        self.assertEqual(self.store.count_active_positions("kol-alpha", "BTCUSDT"), 0)
        self.assertTrue(any(row["event_type"] == "TRADE_ACTION_FAILED" for row in self.store.iter_audit_logs()))
        self.assertTrue(any(row["event_type"] == "BINANCE_ERROR" for row in self.store.iter_notifications()))

    def test_emergency_stop_cancels_open_orders_before_market_close(self):
        opened = self.service.process_discord_message(
            message_id="msg-emergency-binance-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        self.http.calls.clear()

        result = self.service.trigger_emergency_stop(Role.ADMIN, reason="drill", confirmed=True)

        self.assertTrue(opened.accepted)
        self.assertEqual(result["closed_positions"], 1)
        self.assertEqual(result["cancel_actions"], 1)
        self.assertIn("/fapi/v1/allOpenOrders", self.http.calls[0]["url"])
        self.assertEqual(self.http.calls[0]["method"], "DELETE")
        self.assertIn("type=MARKET", self.http.calls[1]["body"])
        self.assertIn("side=SELL", self.http.calls[1]["body"])
        self.assertEqual(self.store.count_active_positions("kol-alpha", "BTCUSDT"), 0)

    def test_emergency_stop_escalates_cancel_and_close_failures(self):
        engine = EmergencyStopFailingEngine(self.store)
        service = CopyTradeService(self.store, execution_engine=engine)
        opened = service.process_discord_message(
            message_id="msg-emergency-failure-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        result = service.trigger_emergency_stop(Role.ADMIN, reason="failure drill", confirmed=True)

        audit_logs = self.store.iter_audit_logs()
        notifications = self.store.iter_notifications()
        self.assertTrue(opened.accepted)
        self.assertEqual(result["closed_positions"], 0)
        self.assertEqual(result["cancel_actions"], 0)
        self.assertEqual(result["failed_cancel_actions"], 1)
        self.assertEqual(result["failed_close_actions"], 1)
        self.assertEqual(self.store.count_active_positions("kol-alpha", "BTCUSDT"), 1)
        self.assertTrue(any(row["event_type"] == "EMERGENCY_STOP_FAILURE" for row in audit_logs))
        self.assertTrue(any(row["event_type"] == "EMERGENCY_STOP_FAILED" for row in notifications))

    def test_binance_adapter_applies_symbol_quantity_and_price_filters(self):
        adapter = BinanceUSDTMAdapter(
            "key",
            "secret",
            testnet=True,
            symbol_rules={
                "BTCUSDT": {
                    "stepSize": "0.001",
                    "tickSize": "0.1",
                    "minQty": "0.001",
                    "minNotional": "5",
                }
            },
        )
        opened = self.service.process_discord_message(
            message_id="msg-filter-source",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        action = opened.trade_action
        action.calculated_quantity = 0.01234567

        request = adapter.build_order_request(
            action,
            side="BUY",
            order_type="LIMIT",
            extra_params={"price": 100.987},
        )

        self.assertIn("quantity=0.012", request["body"])
        self.assertIn("price=100.9", request["body"])

    def test_local_exchange_filter_failure_rejects_before_http_request(self):
        filtered_http = FakeHTTPClient()
        adapter = BinanceUSDTMAdapter(
            "key",
            "secret",
            testnet=True,
            http_client=filtered_http,
            symbol_rules={
                "BTCUSDT": {
                    "stepSize": "0.001",
                    "tickSize": "0.1",
                    "minQty": "0.001",
                    "minNotional": "5",
                }
            },
        )
        self.store.upsert_kol_config(
            KOLConfig(
                kol_id="kol-alpha",
                channel_id="channel-alpha",
                name="Alpha KOL",
                enabled=True,
                execution_mode=ExecutionMode.AUTO,
                max_loss_per_trade=0.001,
                min_quantity=0.0,
                min_notional=0.0,
            )
        )
        service = CopyTradeService(self.store, execution_engine=BinanceExecutionEngine(self.store, adapter))

        result = service.process_discord_message(
            message_id="msg-filter-reject",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        self.assertFalse(result.accepted)
        self.assertEqual(result.reject_reason, "BINANCE_EXECUTION_FAILED")
        self.assertEqual(result.trade_action.status, "FAILED")
        self.assertEqual(filtered_http.calls, [])
        self.assertIn("LOCAL_FILTER_FAILURE", result.trade_action.error_reason)

    def test_binance_adapter_can_sync_symbol_rules_from_exchange_info(self):
        exchange_info_http = ExchangeInfoHTTPClient()
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=exchange_info_http)

        rules = adapter.sync_symbol_rules()

        self.assertEqual(rules["BTCUSDT"]["tickSize"], "0.10")
        self.assertEqual(rules["BTCUSDT"]["stepSize"], "0.001")
        self.assertEqual(rules["BTCUSDT"]["minQty"], "0.001")
        self.assertEqual(rules["BTCUSDT"]["minNotional"], "100")
        self.assertEqual(adapter.symbol_rules["BTCUSDT"], rules["BTCUSDT"])
        self.assertIn("/fapi/v1/exchangeInfo", exchange_info_http.calls[0]["url"])
        self.assertIsNotNone(adapter.last_symbol_rules_sync_at)
        self.assertEqual(adapter.symbol_rules_health(max_age_seconds=60)["status"], "fresh")

    def test_binance_symbol_rules_health_reports_missing_and_stale_rules(self):
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=EmptyExchangeInfoHTTPClient())

        missing = adapter.symbol_rules_health(max_age_seconds=60, now=1000.0)

        self.assertEqual(missing["status"], "missing")
        self.assertFalse(missing["has_rules"])
        adapter.sync_symbol_rules(now=10.0)
        stale = adapter.symbol_rules_health(max_age_seconds=60, now=1000.0)
        self.assertEqual(stale["status"], "stale")
        self.assertEqual(stale["age_seconds"], 990.0)

    def test_binance_symbol_rule_refresher_refreshes_only_when_due(self):
        exchange_info_http = ExchangeInfoHTTPClient()
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=exchange_info_http)
        refresher = BinanceSymbolRuleRefresher(adapter, refresh_interval_seconds=60)

        first = refresher.refresh_if_due(now=100.0)
        second = refresher.refresh_if_due(now=120.0)
        third = refresher.refresh_if_due(now=161.0)

        self.assertEqual(first["status"], "refreshed")
        self.assertEqual(second["status"], "skipped")
        self.assertEqual(third["status"], "refreshed")
        self.assertEqual(len(exchange_info_http.calls), 2)

    def test_binance_account_position_reconciler_runs_only_when_due(self):
        from autotrade.ops import BinanceAccountPositionReconciler

        class FakeReconciliationEngine:
            def __init__(self):
                self.calls = 0

            def reconcile_account_positions(self):
                self.calls += 1
                return {"updated": self.calls, "closed": 0, "failed": 0}

        engine = FakeReconciliationEngine()
        reconciler = BinanceAccountPositionReconciler(engine, reconciliation_interval_seconds=60)

        first = reconciler.reconcile_if_due(now=100.0)
        second = reconciler.reconcile_if_due(now=120.0)
        third = reconciler.reconcile_if_due(now=161.0)

        self.assertEqual(first["status"], "reconciled")
        self.assertEqual(first["result"], {"updated": 1, "closed": 0, "failed": 0})
        self.assertEqual(second["status"], "skipped")
        self.assertEqual(second["last_result"], first)
        self.assertEqual(third["status"], "reconciled")
        self.assertEqual(third["result"], {"updated": 2, "closed": 0, "failed": 0})
        self.assertEqual(engine.calls, 2)

    def test_binance_account_position_reconciler_contains_job_failures(self):
        from autotrade.ops import BinanceAccountPositionReconciler

        class FailingReconciliationEngine:
            def reconcile_account_positions(self):
                raise RuntimeError("position snapshot unavailable")

        reconciler = BinanceAccountPositionReconciler(FailingReconciliationEngine(), reconciliation_interval_seconds=60)

        result = reconciler.reconcile_if_due(now=100.0)

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["failed"], 1)
        self.assertIn("position snapshot unavailable", result["error"])

    def test_binance_adapter_retries_transient_signed_request_errors(self):
        http = SequenceHTTPClient(
            [
                {"status": 500, "json": {"code": -1001, "msg": "Internal error."}},
                {"status": 429, "json": {"code": -1003, "msg": "Too many requests."}},
                {"status": 200, "json": {"orderId": 4242, "status": "NEW"}},
            ]
        )
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=http, max_attempts=3)
        action = self.service.process_discord_message(
            message_id="msg-retry-source",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        ).trade_action

        response = adapter.submit_order(action, side="BUY", order_type="MARKET")

        self.assertEqual(response["status"], 200)
        self.assertEqual(response["json"]["orderId"], 4242)
        self.assertEqual(len(http.calls), 3)
        self.assertNotIn("secret", repr(http.calls))

    def test_binance_adapter_applies_backoff_between_retryable_errors(self):
        http = SequenceHTTPClient(
            [
                {"status": 500, "json": {"code": -1001, "msg": "Internal error."}},
                {"status": 429, "json": {"code": -1003, "msg": "Too many requests."}},
                {"status": 200, "json": {"orderId": 4242, "status": "NEW"}},
            ]
        )
        sleeps = []
        adapter = BinanceUSDTMAdapter(
            "key",
            "secret",
            testnet=True,
            http_client=http,
            max_attempts=3,
            backoff_seconds=0.5,
            sleep=sleeps.append,
        )
        action = self.service.process_discord_message(
            message_id="msg-retry-backoff-source",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        ).trade_action

        response = adapter.submit_order(action, side="BUY", order_type="MARKET")

        self.assertEqual(response["status"], 200)
        self.assertEqual(sleeps, [0.5, 1.0])

    def test_binance_adapter_does_not_retry_permanent_signed_request_errors(self):
        http = SequenceHTTPClient(
            [
                {"status": 400, "json": {"code": -2019, "msg": "Margin is insufficient."}},
                {"status": 200, "json": {"orderId": 4242, "status": "NEW"}},
            ]
        )
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=http, max_attempts=3)
        action = self.service.process_discord_message(
            message_id="msg-no-retry-source",
            channel_id="channel-alpha",
            author="kol",
            content="ETH long entry 1000 sl 950 tp 1100",
        ).trade_action

        response = adapter.submit_order(action, side="BUY", order_type="MARKET")

        self.assertEqual(response["status"], 400)
        self.assertEqual(response["json"]["code"], -2019)
        self.assertEqual(len(http.calls), 1)

    def test_binance_execution_engine_reconciles_order_status(self):
        http = QueryOrderHTTPClient()
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=http)
        engine = BinanceExecutionEngine(self.store, adapter)
        service = CopyTradeService(self.store, execution_engine=engine)
        opened = service.process_discord_message(
            message_id="msg-reconcile-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        updated = engine.reconcile_order_status(opened.trade_action.action_id)

        self.assertEqual(updated, 3)
        orders = self.store.iter_orders(opened.trade_action.action_id)
        self.assertTrue(all(order["status"] == "FILLED" for order in orders))
        self.assertEqual(orders[0]["response"]["json"]["executedQty"], "10")
        self.assertTrue(any(call["method"] == "GET" and "/fapi/v1/order" in call["url"] for call in http.calls))

    def test_binance_order_reconciliation_records_realized_pnl(self):
        http = RealizedPnlQueryHTTPClient()
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=http)
        engine = BinanceExecutionEngine(self.store, adapter)
        service = CopyTradeService(self.store, execution_engine=engine)
        opened = service.process_discord_message(
            message_id="msg-realized-pnl-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        updated = engine.reconcile_order_status(opened.trade_action.action_id)

        pnl_rows = self.store.iter_realized_pnl("kol-alpha")
        self.assertEqual(updated, 3)
        self.assertEqual(len(pnl_rows), 3)
        self.assertTrue(all(row["source_action_id"] == opened.trade_action.action_id for row in pnl_rows))
        self.assertEqual(sum(row["realized_pnl"] for row in pnl_rows), -37.5)

    def test_binance_fill_attribution_queries_user_trades_and_persists_fills_and_pnl(self):
        http = UserTradesHTTPClient(
            {
                "1001": [
                    {
                        "id": 501,
                        "orderId": 1001,
                        "symbol": "BTCUSDT",
                        "side": "BUY",
                        "price": "100.00",
                        "qty": "0.50",
                        "realizedPnl": "0",
                        "commission": "0.025",
                        "commissionAsset": "USDT",
                        "time": 1710000000000,
                    }
                ],
                "1002": [
                    {
                        "id": 502,
                        "orderId": 1002,
                        "symbol": "BTCUSDT",
                        "side": "SELL",
                        "price": "110.00",
                        "qty": "0.25",
                        "realizedPnl": "8.5",
                        "commission": "0.02",
                        "commissionAsset": "USDT",
                        "time": 1710000005000,
                    }
                ],
                "1003": [],
            }
        )
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=http)
        engine = BinanceExecutionEngine(self.store, adapter)
        service = CopyTradeService(self.store, execution_engine=engine)
        opened = service.process_discord_message(
            message_id="msg-user-trades-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        result = engine.reconcile_action_fills(opened.trade_action.action_id)

        fills = self.store.iter_fills(opened.trade_action.action_id)
        pnl_rows = self.store.iter_realized_pnl("kol-alpha")
        action = self.store.get_action_trace(opened.trade_action.action_id)["action"]
        self.assertEqual(result["orders_checked"], 3)
        self.assertEqual(result["fills"], 2)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(result["realized_pnl"], 8.5)
        self.assertEqual(result["commission"], 0.045)
        self.assertEqual(len(fills), 2)
        self.assertEqual(fills[1]["trade_id"], "502")
        self.assertEqual(fills[1]["realized_pnl"], 8.5)
        self.assertEqual(len(pnl_rows), 1)
        self.assertEqual(pnl_rows[0]["source_action_id"], opened.trade_action.action_id)
        self.assertEqual(pnl_rows[0]["realized_pnl"], 8.5)
        self.assertEqual(action["details"]["last_fill_attribution"]["fills"], 2)
        self.assertTrue(any(row["event_type"] == "BINANCE_FILLS_ATTRIBUTED" for row in self.store.iter_audit_logs()))
        self.assertEqual(len([call for call in http.calls if "/fapi/v1/userTrades" in call["url"]]), 3)
        self.assertNotIn("secret", repr(http.calls))

    def test_binance_adapter_builds_user_data_stream_listen_key_requests_without_secret(self):
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=FakeHTTPClient())

        create = adapter.build_user_data_stream_listen_key_request()
        keepalive = adapter.build_user_data_stream_keepalive_request("listen-key-123")
        close = adapter.build_user_data_stream_close_request("listen-key-123")

        self.assertEqual(create["method"], "POST")
        self.assertIn("/fapi/v1/listenKey", create["url"])
        self.assertEqual(create["headers"]["X-MBX-APIKEY"], "key")
        self.assertEqual(keepalive["method"], "PUT")
        self.assertIn("listenKey=listen-key-123", keepalive["body"])
        self.assertEqual(close["method"], "DELETE")
        self.assertNotIn("secret", repr([create, keepalive, close]))

    def test_binance_adapter_manages_user_data_stream_listen_key_lifecycle(self):
        http = UserDataStreamHTTPClient()
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=http)

        listen_key = adapter.create_user_data_stream_listen_key()
        keepalive = adapter.keepalive_user_data_stream("listen-key-123")
        closed = adapter.close_user_data_stream("listen-key-123")
        websocket_url = adapter.build_user_data_stream_url("listen-key-123")

        self.assertEqual(listen_key, "listen-key-123")
        self.assertEqual(keepalive["status"], 200)
        self.assertEqual(closed["status"], 200)
        self.assertEqual(
            [call["method"] for call in http.calls],
            ["POST", "PUT", "DELETE"],
        )
        self.assertTrue(websocket_url.endswith("/private/ws/listen-key-123"))
        self.assertIn("X-MBX-APIKEY", http.calls[0]["headers"])
        self.assertNotIn("secret", repr(http.calls))

    def test_binance_user_data_stream_order_trade_update_persists_fill_and_pnl(self):
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=FakeHTTPClient())
        engine = BinanceExecutionEngine(self.store, adapter)
        service = CopyTradeService(self.store, execution_engine=engine)
        opened = service.process_discord_message(
            message_id="msg-stream-fill-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        result = engine.apply_user_data_stream_event(
            {
                "e": "ORDER_TRADE_UPDATE",
                "E": 1710000020000,
                "o": {
                    "s": "BTCUSDT",
                    "i": 1002,
                    "t": 802,
                    "S": "SELL",
                    "X": "FILLED",
                    "L": "110.00",
                    "l": "0.25",
                    "rp": "8.5",
                    "n": "0.02",
                    "N": "USDT",
                    "T": 1710000020000,
                },
            }
        )

        fills = self.store.iter_fills(opened.trade_action.action_id)
        pnl_rows = self.store.iter_realized_pnl("kol-alpha")
        action = self.store.get_action_trace(opened.trade_action.action_id)["action"]
        self.assertEqual(result["status"], "attributed")
        self.assertEqual(result["action_id"], opened.trade_action.action_id)
        self.assertEqual(result["fill_id"], f"{opened.trade_action.action_id}:stream:802")
        self.assertEqual(len(fills), 1)
        self.assertEqual(fills[0]["trade_id"], "802")
        self.assertEqual(fills[0]["realized_pnl"], 8.5)
        self.assertEqual(len(pnl_rows), 1)
        self.assertEqual(pnl_rows[0]["realized_pnl"], 8.5)
        self.assertEqual(action["details"]["last_stream_fill_attribution"]["trade_id"], "802")
        self.assertTrue(any(row["event_type"] == "BINANCE_STREAM_FILL_ATTRIBUTED" for row in self.store.iter_audit_logs()))

    def test_binance_user_data_stream_ignores_unsupported_events_without_mutation(self):
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=FakeHTTPClient())
        engine = BinanceExecutionEngine(self.store, adapter)

        result = engine.apply_user_data_stream_event({"e": "ACCOUNT_UPDATE", "a": {"m": "ORDER"}})

        self.assertEqual(result["status"], "ignored")
        self.assertEqual(result["reason"], "UNSUPPORTED_EVENT")
        self.assertEqual(self.store.iter_fills(), [])
        self.assertFalse(any(row["event_type"].startswith("BINANCE_STREAM") for row in self.store.iter_audit_logs()))

    def test_binance_user_data_stream_unknown_order_is_ignored_and_audited(self):
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=FakeHTTPClient())
        engine = BinanceExecutionEngine(self.store, adapter)

        result = engine.apply_user_data_stream_event(
            {
                "e": "ORDER_TRADE_UPDATE",
                "o": {
                    "s": "BTCUSDT",
                    "i": 999999,
                    "t": 803,
                    "S": "SELL",
                    "L": "110.00",
                    "l": "0.25",
                    "rp": "8.5",
                    "n": "0.02",
                    "N": "USDT",
                    "T": 1710000020000,
                },
            }
        )

        audit_logs = self.store.iter_audit_logs()
        self.assertEqual(result["status"], "ignored")
        self.assertEqual(result["reason"], "LOCAL_ORDER_NOT_FOUND")
        self.assertEqual(result["exchange_order_id"], "999999")
        self.assertEqual(self.store.iter_fills(), [])
        self.assertTrue(any(row["event_type"] == "BINANCE_STREAM_FILL_IGNORED" for row in audit_logs))

    def test_binance_user_data_stream_duplicate_trade_event_is_idempotent(self):
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=FakeHTTPClient())
        engine = BinanceExecutionEngine(self.store, adapter)
        service = CopyTradeService(self.store, execution_engine=engine)
        opened = service.process_discord_message(
            message_id="msg-stream-idempotent-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        event = {
            "e": "ORDER_TRADE_UPDATE",
            "o": {
                "s": "BTCUSDT",
                "i": 1002,
                "t": 804,
                "S": "SELL",
                "L": "110.00",
                "l": "0.25",
                "rp": "8.5",
                "n": "0.02",
                "N": "USDT",
                "T": 1710000020000,
            },
        }

        first = engine.apply_user_data_stream_event(event)
        second = engine.apply_user_data_stream_event(event)

        fills = self.store.iter_fills(opened.trade_action.action_id)
        pnl_rows = self.store.iter_realized_pnl("kol-alpha")
        self.assertEqual(first["status"], "attributed")
        self.assertEqual(second["status"], "attributed")
        self.assertEqual(len(fills), 1)
        self.assertEqual(fills[0]["trade_id"], "804")
        self.assertEqual(len(pnl_rows), 1)
        self.assertEqual(pnl_rows[0]["realized_pnl"], 8.5)

    def test_scheduled_fill_reconciliation_is_idempotent_across_repeated_runs(self):
        from autotrade.ops import BinanceActionFillReconciler

        http = UserTradesHTTPClient(
            {
                "1001": [
                    {
                        "id": 701,
                        "orderId": 1001,
                        "symbol": "BTCUSDT",
                        "side": "BUY",
                        "price": "100.00",
                        "qty": "0.50",
                        "realizedPnl": "0",
                        "commission": "0.025",
                        "commissionAsset": "USDT",
                        "time": 1710000010000,
                    }
                ],
                "1002": [
                    {
                        "id": 702,
                        "orderId": 1002,
                        "symbol": "BTCUSDT",
                        "side": "SELL",
                        "price": "110.00",
                        "qty": "0.25",
                        "realizedPnl": "8.5",
                        "commission": "0.02",
                        "commissionAsset": "USDT",
                        "time": 1710000015000,
                    }
                ],
                "1003": [],
            }
        )
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=http)
        engine = BinanceExecutionEngine(self.store, adapter)
        service = CopyTradeService(self.store, execution_engine=engine)
        opened = service.process_discord_message(
            message_id="msg-scheduled-user-trades-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        reconciler = BinanceActionFillReconciler(self.store, engine, reconciliation_interval_seconds=60)

        first = reconciler.reconcile_if_due(now=100.0)
        skipped = reconciler.reconcile_if_due(now=120.0)
        second = reconciler.reconcile_if_due(now=161.0)

        fills = self.store.iter_fills(opened.trade_action.action_id)
        pnl_rows = self.store.iter_realized_pnl("kol-alpha")
        self.assertEqual(first["status"], "reconciled")
        self.assertEqual(first["fills"], 2)
        self.assertEqual(skipped["status"], "skipped")
        self.assertEqual(second["status"], "reconciled")
        self.assertEqual(second["fills"], 2)
        self.assertEqual(len(fills), 2)
        self.assertEqual(len(pnl_rows), 1)
        self.assertEqual(sum(row["realized_pnl"] for row in pnl_rows), 8.5)
        self.assertEqual(len([call for call in http.calls if "/fapi/v1/userTrades" in call["url"]]), 6)

    def test_binance_reconciliation_updates_partial_fill_position_quantity(self):
        http = PartialFillQueryHTTPClient()
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=http)
        engine = BinanceExecutionEngine(self.store, adapter)
        service = CopyTradeService(self.store, execution_engine=engine)
        opened = service.process_discord_message(
            message_id="msg-partial-fill-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        original_position = self.store.get_position(opened.trade_action.position_id)

        updated = engine.reconcile_order_status(opened.trade_action.action_id)

        action_trace = self.store.get_action_trace(opened.trade_action.action_id)
        updated_position = self.store.get_position(opened.trade_action.position_id)
        self.assertEqual(updated, 3)
        self.assertGreater(original_position["quantity"], 6.5)
        self.assertEqual(updated_position["quantity"], 6.5)
        self.assertEqual(action_trace["action"]["details"]["last_reconciliation"]["status"], "PARTIALLY_FILLED")
        self.assertEqual(action_trace["action"]["details"]["last_reconciliation"]["executed_quantity"], 6.5)
        self.assertTrue(any(order["status"] == "PARTIALLY_FILLED" for order in self.store.iter_orders(opened.trade_action.action_id)))

    def test_binance_account_reconciliation_closes_local_position_when_exchange_position_is_flat(self):
        http = PositionRiskHTTPClient(
            [
                [
                    {
                        "symbol": "BTCUSDT",
                        "positionAmt": "0",
                        "entryPrice": "0",
                        "positionSide": "BOTH",
                    }
                ]
            ]
        )
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=http)
        engine = BinanceExecutionEngine(self.store, adapter)
        service = CopyTradeService(self.store, execution_engine=engine)
        opened = service.process_discord_message(
            message_id="msg-account-flat-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        result = engine.reconcile_account_positions()

        position = self.store.get_position(opened.trade_action.position_id)
        audit_logs = self.store.iter_audit_logs()
        self.assertEqual(result["updated"], 0)
        self.assertEqual(result["closed"], 1)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(position["status"], "CLOSED")
        self.assertTrue(any(row["event_type"] == "POSITION_RECONCILED_CLOSED" for row in audit_logs))
        self.assertTrue(any(call["method"] == "GET" and "/fapi/v2/positionRisk" in call["url"] for call in http.calls))

    def test_binance_account_reconciliation_updates_local_quantity_and_entry_price(self):
        http = PositionRiskHTTPClient(
            [
                [
                    {
                        "symbol": "BTCUSDT",
                        "positionAmt": "3.25",
                        "entryPrice": "101.5",
                        "positionSide": "BOTH",
                    }
                ]
            ]
        )
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=http)
        engine = BinanceExecutionEngine(self.store, adapter)
        service = CopyTradeService(self.store, execution_engine=engine)
        opened = service.process_discord_message(
            message_id="msg-account-update-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        result = engine.reconcile_account_positions()

        position = self.store.get_position(opened.trade_action.position_id)
        audit_logs = self.store.iter_audit_logs()
        self.assertEqual(result["updated"], 1)
        self.assertEqual(result["closed"], 0)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(position["quantity"], 3.25)
        self.assertEqual(position["entry_price"], 101.5)
        self.assertTrue(any(row["event_type"] == "POSITION_RECONCILED_UPDATED" for row in audit_logs))

    def test_binance_account_reconciliation_failure_does_not_mutate_local_positions(self):
        http = FailingPositionRiskHTTPClient()
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=http)
        engine = BinanceExecutionEngine(self.store, adapter)
        service = CopyTradeService(self.store, execution_engine=engine)
        opened = service.process_discord_message(
            message_id="msg-account-failure-open",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )
        original_position = self.store.get_position(opened.trade_action.position_id)

        result = engine.reconcile_account_positions()

        position = self.store.get_position(opened.trade_action.position_id)
        audit_logs = self.store.iter_audit_logs()
        self.assertEqual(result["updated"], 0)
        self.assertEqual(result["closed"], 0)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(position["status"], original_position["status"])
        self.assertEqual(position["quantity"], original_position["quantity"])
        self.assertEqual(position["entry_price"], original_position["entry_price"])
        self.assertTrue(any(row["event_type"] == "POSITION_RECONCILIATION_FAILED" for row in audit_logs))


if __name__ == "__main__":
    unittest.main()
