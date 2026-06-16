import json
import tempfile
import unittest
import zlib
from pathlib import Path

from autotrade.adapters.binance import BinanceUSDTMAdapter
from autotrade.discord_gateway import (
    DISCORD_GATEWAY_STATE_KEY,
    DiscordGatewaySession,
    DiscordGatewaySupervisor,
    DiscordGatewayWebSocketTransport,
    DiscordPollingClient,
    DiscordWebhookReceiver,
    make_discord_webhook_handler,
)
from autotrade.execution_engine import BinanceExecutionEngine
from autotrade.models import ActionStatus, ExecutionMode, KOLConfig
from autotrade.ops import BINANCE_USER_DATA_STREAM_STATE_KEY
from autotrade.service import CopyTradeService
from autotrade.cli import build_ai_parser, build_binance_user_data_stream_worker, build_demo_service
from autotrade.config import AppConfig
from autotrade.state_store import StateStore
from autotrade.webui import WebUI


class FakeHTTPClient:
    def __init__(self, response=None):
        self.calls = []
        self.response = response or {"status": 200, "json": {"orderId": 98765, "status": "FILLED"}}

    def request(self, method, url, headers=None, body=None, timeout=10):
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "body": body})
        return self.response


class FakeBinanceHTTPClient:
    def __init__(self):
        self.calls = []
        self.next_order_id = 1000

    def request(self, method, url, headers=None, body=None, timeout=10):
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "body": body})
        if "/fapi/v1/exchangeInfo" in url:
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
        self.next_order_id += 1
        return {"status": 200, "json": {"orderId": self.next_order_id, "status": "FILLED"}}


class FakeDiscordHTTPClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, headers=None, body=None, timeout=10):
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "body": body, "timeout": timeout})
        return self.responses.pop(0)


class FakeGatewayTransport:
    def __init__(self, payloads=None, fail=None):
        self.sent = []
        self.closed = False
        self.payloads = list(payloads or [])
        self.fail = fail

    def send_json(self, payload):
        self.sent.append(payload)

    def iter_json(self):
        if self.fail is not None:
            raise self.fail
        for payload in self.payloads:
            yield payload

    def close(self):
        self.closed = True


class FakeSocket:
    def __init__(self, chunks=None):
        self.chunks = list(chunks or [])
        self.sent = []
        self.closed = False

    def recv(self, size):
        if not self.chunks:
            return b""
        chunk = self.chunks.pop(0)
        if len(chunk) > size:
            self.chunks.insert(0, chunk[size:])
            return chunk[:size]
        return chunk

    def sendall(self, data):
        self.sent.append(data)

    def close(self):
        self.closed = True


class CapturingExecutionEngine:
    def __init__(self, store):
        self.store = store
        self.open_calls = []

    def execute_open(self, action, signal):
        self.open_calls.append((action.action_id, signal.signal_id))
        action.status = ActionStatus.EXECUTED
        action.exchange_order_ids.append("captured-order")
        self.store.save_trade_action(action)
        return action

    def execute_close(self, action):
        action.status = ActionStatus.EXECUTED
        self.store.save_trade_action(action)
        return action


class ExecutionGatewayDashboardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "autotrade.sqlite3"
        self.store = StateStore(self.db_path)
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

    def test_service_uses_injected_execution_engine_for_trade_actions(self):
        engine = CapturingExecutionEngine(self.store)
        service = CopyTradeService(self.store, execution_engine=engine)

        result = service.process_discord_message(
            message_id="msg-injected-engine",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        self.assertTrue(result.accepted)
        self.assertEqual(engine.open_calls, [(result.trade_action.action_id, result.signal.signal_id)])
        self.assertEqual(result.trade_action.exchange_order_ids, ["captured-order"])

    def test_binance_execution_engine_submits_order_and_persists_response(self):
        http = FakeHTTPClient()
        adapter = BinanceUSDTMAdapter("key", "secret", testnet=True, http_client=http)
        engine = BinanceExecutionEngine(self.store, adapter)
        service = CopyTradeService(self.store, execution_engine=engine)

        result = service.process_discord_message(
            message_id="msg-binance-engine",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        trace = self.store.get_action_trace(result.trade_action.action_id)
        self.assertTrue(result.accepted)
        self.assertEqual(result.trade_action.status, "EXECUTED")
        self.assertEqual(trace["orders"][0]["exchange_order_id"], "98765")
        self.assertEqual(len(trace["orders"]), 3)
        self.assertEqual(len(http.calls), 3)
        self.assertIn("signature=", http.calls[0]["body"])
        self.assertIn("type=TAKE_PROFIT_MARKET", http.calls[1]["body"])
        self.assertIn("type=STOP_MARKET", http.calls[2]["body"])

    def test_build_demo_service_can_select_binance_testnet_execution_engine(self):
        http = FakeBinanceHTTPClient()
        sleeps = []
        store, service, adapter = build_demo_service(
            self.db_path,
            execution_mode="binance-testnet",
            binance_api_key="key",
            binance_api_secret="secret",
            http_client=http,
            binance_max_attempts=4,
            binance_backoff_seconds=0.25,
            binance_sleep=sleeps.append,
        )
        try:
            result = service.process_discord_message(
                message_id="msg-build-binance-engine",
                channel_id="demo-channel",
                author="kol",
                content="BTC long entry 100 sl 95 tp 110",
            )
        finally:
            store.close()

        self.assertTrue(result.accepted)
        self.assertEqual(result.trade_action.status, "EXECUTED")
        self.assertEqual(adapter.max_attempts, 4)
        self.assertEqual(adapter.backoff_seconds, 0.25)
        self.assertEqual(adapter.symbol_rules_health(max_age_seconds=60)["status"], "fresh")
        self.assertEqual(len(http.calls), 4)
        self.assertIn("/fapi/v1/exchangeInfo", http.calls[0]["url"])

    def test_build_demo_service_can_select_binance_production_endpoint(self):
        http = FakeBinanceHTTPClient()
        store, service, adapter = build_demo_service(
            self.db_path,
            execution_mode="binance-testnet",
            binance_api_key="key",
            binance_api_secret="secret",
            binance_testnet=False,
            http_client=http,
        )
        try:
            self.assertIs(service.store, store)
        finally:
            store.close()

        self.assertEqual(adapter.base_url, BinanceUSDTMAdapter.PRODUCTION_BASE_URL)
        self.assertIn(BinanceUSDTMAdapter.PRODUCTION_BASE_URL, http.calls[0]["url"])

    def test_build_demo_service_wires_discord_webhook_notification_sink_with_retry_config(self):
        http = FakeDiscordHTTPClient(
            [
                {"status": 500, "json": {"message": "temporary"}},
                {"status": 204, "json": {}},
            ]
        )
        sleeps = []
        store, service, adapter = build_demo_service(
            self.db_path,
            discord_webhook_url="https://discord.example/webhook",
            notification_http_client=http,
            discord_webhook_max_attempts=2,
            discord_webhook_backoff_seconds=0.75,
            notification_sleep=sleeps.append,
        )
        try:
            service.notifier.dispatch("BINANCE_ERROR", "act-1", {"api_secret": "plain", "symbol": "BTCUSDT"})
        finally:
            store.close()

        self.assertIsNone(adapter)
        self.assertEqual(len(http.calls), 2)
        self.assertEqual(sleeps, [0.75])
        self.assertEqual(http.calls[0]["method"], "POST")
        self.assertEqual(http.calls[0]["url"], "https://discord.example/webhook")
        self.assertIn("[REDACTED]", http.calls[0]["body"])
        self.assertNotIn("plain", http.calls[0]["body"])

    def test_build_binance_stream_worker_uses_configured_backoff_without_secrets(self):
        class FakeAdapter:
            pass

        class FakeExecution:
            pass

        config = AppConfig(
            binance_api_key="stream-key",
            binance_api_secret="stream-secret",
            binance_stream_initial_backoff_seconds=2.5,
            binance_stream_max_backoff_seconds=45,
        )

        worker = build_binance_user_data_stream_worker(
            self.store,
            FakeAdapter(),
            FakeExecution(),
            config,
            max_reconnects=7,
        )

        self.assertEqual(worker.max_reconnects, 7)
        self.assertEqual(worker.initial_backoff_seconds, 2.5)
        self.assertEqual(worker.max_backoff_seconds, 45.0)
        self.assertEqual(worker.redact_values, ["stream-key", "stream-secret"])

    def test_build_ai_parser_uses_configured_vision_endpoint_and_model(self):
        config = AppConfig(
            ai_api_key="text-key",
            ai_base_url="https://llm.example/v1/chat/completions",
            ai_model="text-model",
            ai_vision_api_key="vision-key",
            ai_vision_base_url="https://vision.example/v1/chat/completions",
            ai_vision_model="vision-model",
            ai_max_attempts=4,
        )

        parser = build_ai_parser(config, http_client=FakeHTTPClient())
        missing = build_ai_parser(AppConfig())

        self.assertEqual(parser.endpoint, "https://vision.example/v1/chat/completions")
        self.assertEqual(parser.model, "vision-model")
        self.assertEqual(parser.max_attempts, 4)
        self.assertIsNone(missing)

    def test_discord_webhook_receiver_processes_json_payload(self):
        service = CopyTradeService(self.store)
        receiver = DiscordWebhookReceiver(service)

        response = receiver.handle_json(
            json.dumps(
                {
                    "id": "discord-live-1",
                    "channel_id": "channel-alpha",
                    "author": {"username": "kol"},
                    "content": "ETH long entry 1000 sl 950 tp 1100",
                    "attachments": [],
                }
            )
        )

        self.assertEqual(response["status"], 200)
        self.assertTrue(response["result"]["accepted"])
        self.assertEqual(response["result"]["action_type"], "OPEN")

    def test_discord_webhook_http_handler_returns_json_response(self):
        service = CopyTradeService(self.store)
        handler_cls = make_discord_webhook_handler(DiscordWebhookReceiver(service))
        body = json.dumps(
            {
                "id": "discord-http-1",
                "channel_id": "channel-alpha",
                "author": {"username": "kol"},
                "content": "BTC long entry 100 sl 95 tp 110",
                "attachments": [],
            }
        ).encode("utf-8")

        request = type("FakeRequest", (object,), {})()
        request.path = "/discord/webhook"
        request.headers = {"Content-Length": str(len(body))}
        request.rfile = __import__("io").BytesIO(body)
        request.wfile = __import__("io").BytesIO()
        request.status = None
        request.response_headers = {}
        request.send_response = lambda status: setattr(request, "status", status)
        request.send_header = lambda key, value: request.response_headers.__setitem__(key, value)
        request.end_headers = lambda: None
        request.send_error = lambda status: setattr(request, "status", status)
        request.__class__ = type("BoundWebhookHandler", (request.__class__, handler_cls), {})

        handler_cls.do_POST(request)

        payload = json.loads(request.wfile.getvalue().decode("utf-8"))
        self.assertEqual(request.status, 200)
        self.assertTrue(payload["result"]["accepted"])

    def test_discord_polling_client_processes_messages_oldest_first_and_tracks_cursor(self):
        service = CopyTradeService(self.store)
        http = FakeDiscordHTTPClient(
            [
                {
                    "status": 200,
                    "json": [
                        {
                            "id": "102",
                            "channel_id": "channel-alpha",
                            "author": {"username": "kol"},
                            "content": "ETH long entry 1000 sl 950 tp 1100",
                            "attachments": [],
                        },
                        {
                            "id": "101",
                            "channel_id": "channel-alpha",
                            "author": {"username": "kol"},
                            "content": "BTC long entry 100 sl 95 tp 110",
                            "attachments": [],
                        },
                    ],
                },
                {"status": 200, "json": []},
            ]
        )
        client = DiscordPollingClient(service, "discord-token", http_client=http)

        first = client.poll_once("channel-alpha", limit=25)
        second = client.poll_once("channel-alpha", limit=25)

        raw_messages = self.store.iter_raw_messages("channel-alpha")
        self.assertEqual(first, {"accepted": 2, "rejected": 0, "processed": 2, "last_message_id": "102"})
        self.assertEqual(second, {"accepted": 0, "rejected": 0, "processed": 0, "last_message_id": "102"})
        self.assertEqual([message["message_id"] for message in raw_messages], ["101", "102"])
        self.assertIn("/channels/channel-alpha/messages?limit=25", http.calls[0]["url"])
        self.assertIn("after=102", http.calls[1]["url"])
        self.assertEqual(http.calls[0]["headers"]["Authorization"], "Bot discord-token")

    def test_discord_polling_client_rejects_http_errors_without_leaking_token(self):
        service = CopyTradeService(self.store)
        http = FakeDiscordHTTPClient([{"status": 401, "json": {"message": "unauthorized"}}])
        client = DiscordPollingClient(service, "super-secret-discord-token", http_client=http)

        with self.assertRaisesRegex(RuntimeError, "Discord polling failed with status 401") as caught:
            client.poll_once("channel-alpha")

        self.assertNotIn("super-secret-discord-token", str(caught.exception))

    def test_discord_gateway_session_identifies_heartbeats_and_dispatches_message_create(self):
        service = CopyTradeService(self.store)
        transport = FakeGatewayTransport()
        session = DiscordGatewaySession(service, "discord-token", transport)

        hello_result = session.handle_gateway_payload({"op": 10, "d": {"heartbeat_interval": 41250}})
        heartbeat_result = session.send_heartbeat()
        ack_result = session.handle_gateway_payload({"op": 11, "d": None})
        dispatch_result = session.handle_gateway_payload(
            {
                "op": 0,
                "s": 7,
                "t": "MESSAGE_CREATE",
                "d": {
                    "id": "gateway-msg-1",
                    "channel_id": "channel-alpha",
                    "author": {"username": "kol"},
                    "content": "BTC long entry 100 sl 95 tp 110",
                    "attachments": [],
                },
            }
        )

        self.assertEqual(hello_result["status"], "identified")
        self.assertEqual(transport.sent[0]["op"], 2)
        self.assertEqual(transport.sent[0]["d"]["token"], "discord-token")
        self.assertNotIn("discord-token", repr(hello_result))
        self.assertEqual(heartbeat_result["status"], "heartbeat_sent")
        self.assertEqual(transport.sent[1], {"op": 1, "d": None})
        self.assertEqual(ack_result["status"], "heartbeat_ack")
        self.assertEqual(dispatch_result["status"], "message_processed")
        self.assertTrue(dispatch_result["accepted"])
        self.assertEqual(session.last_sequence, 7)
        self.assertEqual(self.store.iter_raw_messages("channel-alpha")[0]["message_id"], "gateway-msg-1")

    def test_discord_gateway_supervisor_records_runtime_observability_state(self):
        service = CopyTradeService(self.store)
        transports = [
            FakeGatewayTransport(fail=RuntimeError("temporary gateway failure")),
            FakeGatewayTransport(
                payloads=[
                    {"op": 10, "d": {"heartbeat_interval": 1000}},
                    {"op": 11, "d": None},
                    {
                        "op": 0,
                        "s": 15,
                        "t": "MESSAGE_CREATE",
                        "d": {
                            "id": "gateway-observed-1",
                            "channel_id": "channel-alpha",
                            "author": {"username": "kol"},
                            "content": "BTC long entry 100 sl 95 tp 110",
                            "attachments": [],
                        },
                    },
                ]
            ),
        ]
        supervisor = DiscordGatewaySupervisor(
            service,
            "super-secret-token",
            transport_factory=lambda: transports.pop(0),
            max_reconnects=2,
            initial_backoff_seconds=0,
        )

        result = supervisor.run_until_stopped()
        state = json.loads(self.store.get_system_state(DISCORD_GATEWAY_STATE_KEY, "{}"))

        self.assertEqual(result["status"], "stopped")
        self.assertEqual(state["status"], "stopped")
        self.assertEqual(state["attempts"], 2)
        self.assertEqual(state["failures"], 1)
        self.assertEqual(state["messages_processed"], 1)
        self.assertEqual(state["heartbeats_acknowledged"], 1)
        self.assertEqual(state["last_sequence"], 15)
        self.assertNotIn("super-secret-token", repr(state))

    def test_discord_gateway_session_resumes_after_reconnect_request(self):
        service = CopyTradeService(self.store)
        transport = FakeGatewayTransport()
        session = DiscordGatewaySession(service, "discord-token", transport)
        session.session_id = "session-123"
        session.last_sequence = 42

        result = session.handle_gateway_payload({"op": 7, "d": None})

        self.assertEqual(result["status"], "resume_requested")
        self.assertTrue(transport.closed)
        self.assertEqual(transport.sent[-1]["op"], 6)
        self.assertEqual(transport.sent[-1]["d"]["session_id"], "session-123")
        self.assertEqual(transport.sent[-1]["d"]["seq"], 42)
        self.assertNotIn("discord-token", repr(result))

    def test_discord_gateway_websocket_transport_builds_upgrade_without_token(self):
        request = DiscordGatewayWebSocketTransport.build_upgrade_request(
            host="gateway.discord.gg",
            path="/?v=10&encoding=json",
            websocket_key="test-key",
        )

        text = request.decode("ascii")
        self.assertIn("GET /?v=10&encoding=json HTTP/1.1", text)
        self.assertIn("Host: gateway.discord.gg", text)
        self.assertIn("Upgrade: websocket", text)
        self.assertIn("Sec-WebSocket-Key: test-key", text)
        self.assertNotIn("discord-token", text)

    def test_discord_gateway_websocket_transport_decodes_and_sends_json_frames(self):
        server_payload = json.dumps({"op": 10, "d": {"heartbeat_interval": 1000}}).encode("utf-8")
        server_frame = bytes([0x81, len(server_payload)]) + server_payload
        sock = FakeSocket([server_frame])
        transport = DiscordGatewayWebSocketTransport(sock)

        received = next(transport.iter_json())
        transport.send_json({"op": 1, "d": 7})

        sent_frame = b"".join(sock.sent)
        self.assertEqual(received["op"], 10)
        self.assertEqual(sent_frame[0] & 0x0F, 0x01)
        self.assertTrue(sent_frame[1] & 0x80)
        length = sent_frame[1] & 0x7F
        mask = sent_frame[2:6]
        encoded = sent_frame[6 : 6 + length]
        decoded = bytes(byte ^ mask[index % 4] for index, byte in enumerate(encoded))
        self.assertEqual(json.loads(decoded.decode("utf-8")), {"op": 1, "d": 7})

    def test_discord_gateway_websocket_transport_decodes_zlib_stream_binary_frames(self):
        server_payload = json.dumps({"op": 10, "d": {"heartbeat_interval": 1000}}).encode("utf-8")
        compressor = zlib.compressobj()
        compressed = compressor.compress(server_payload) + compressor.flush()
        server_frame = bytes([0x82, len(compressed)]) + compressed
        sock = FakeSocket([server_frame])
        transport = DiscordGatewayWebSocketTransport(sock, compressed=True)

        received = next(transport.iter_json())

        self.assertEqual(received["op"], 10)
        self.assertEqual(received["d"]["heartbeat_interval"], 1000)

    def test_discord_gateway_client_has_default_websocket_transport(self):
        from autotrade.discord_gateway import DiscordGatewayClient

        service = CopyTradeService(self.store)
        client = DiscordGatewayClient(service, "discord-token")

        self.assertIs(client.transport_factory, DiscordGatewayWebSocketTransport.connect)

    def test_discord_gateway_supervisor_retries_with_bounded_backoff(self):
        service = CopyTradeService(self.store)
        sleeps = []
        transports = [
            FakeGatewayTransport(fail=RuntimeError("temporary gateway failure")),
            FakeGatewayTransport(fail=RuntimeError("second gateway failure")),
            FakeGatewayTransport(
                payloads=[
                    {"op": 10, "d": {"heartbeat_interval": 1000}},
                    {
                        "op": 0,
                        "s": 9,
                        "t": "MESSAGE_CREATE",
                        "d": {
                            "id": "gateway-supervised-1",
                            "channel_id": "channel-alpha",
                            "author": {"username": "kol"},
                            "content": "BTC long entry 100 sl 95 tp 110",
                            "attachments": [],
                        },
                    },
                ]
            ),
        ]

        supervisor = DiscordGatewaySupervisor(
            service,
            "discord-token",
            transport_factory=lambda: transports.pop(0),
            max_reconnects=3,
            initial_backoff_seconds=1.0,
            max_backoff_seconds=3.0,
            sleep=sleeps.append,
        )
        result = supervisor.run_until_stopped()

        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["attempts"], 3)
        self.assertEqual(result["failures"], 2)
        self.assertEqual(sleeps, [1.0, 2.0])
        self.assertEqual(supervisor.last_result, result)
        self.assertEqual(self.store.iter_raw_messages("channel-alpha")[0]["message_id"], "gateway-supervised-1")
        self.assertNotIn("discord-token", repr(result))

    def test_discord_gateway_supervisor_reports_failure_after_max_reconnects_without_token(self):
        service = CopyTradeService(self.store)
        sleeps = []
        supervisor = DiscordGatewaySupervisor(
            service,
            "super-secret-token",
            transport_factory=lambda: FakeGatewayTransport(fail=RuntimeError("boom super-secret-token")),
            max_reconnects=2,
            initial_backoff_seconds=0.5,
            max_backoff_seconds=1.0,
            sleep=sleeps.append,
        )

        result = supervisor.run_until_stopped()

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(result["failures"], 2)
        self.assertEqual(sleeps, [0.5])
        self.assertNotIn("super-secret-token", repr(result))

    def test_dashboard_html_contains_operational_sections(self):
        service = CopyTradeService(self.store)
        service.process_discord_message(
            message_id="msg-dashboard",
            channel_id="channel-alpha",
            author="kol",
            content="BTC long entry 100 sl 95 tp 110",
        )

        html = WebUI(self.store, service)._dashboard_html()

        self.assertIn("仓位与订单", html)
        self.assertIn("信号列表", html)
        self.assertIn("风控与熔断", html)
        self.assertIn("审计日志", html)
        self.assertIn("BTCUSDT", html)

    def test_dashboard_html_uses_polished_responsive_console_shell(self):
        service = CopyTradeService(self.store)

        html = WebUI(self.store, service)._dashboard_html()

        self.assertIn("<title>自动跟单管理面板</title>", html)
        self.assertIn("<h1>自动跟单管理面板</h1>", html)
        self.assertNotIn("瑾撹", html)
        self.assertIn('class="app-shell"', html)
        self.assertIn('class="sidebar"', html)
        self.assertIn('class="content-shell"', html)
        self.assertIn('class="topbar"', html)
        self.assertIn('class="summary-grid"', html)
        self.assertIn('class="workbench"', html)
        self.assertIn('class="view-tabs"', html)
        self.assertIn('class="view-panel active"', html)
        self.assertIn('data-view-tab="overview"', html)
        self.assertIn('data-view="overview"', html)
        self.assertIn('data-view="config" hidden', html)
        self.assertIn('data-action="switch-view"', html)
        self.assertIn('aria-live="polite"', html)
        self.assertIn('class="skip-link"', html)
        self.assertIn(".view-panel[hidden] { display: none; }", html)
        self.assertNotIn('class="workspace-grid"', html)
        self.assertIn('class="table-wrap"', html)
        self.assertIn("grid-template-columns: repeat(auto-fit, minmax(220px, 1fr))", html)
        self.assertIn("overflow-x: auto", html)
        self.assertIn("table-layout: fixed", html)
        self.assertIn("word-break: break-word", html)
        self.assertIn("@media (max-width: 760px)", html)
        self.assertIn("管理员请求头：X-Role: ADMIN", html)
        self.assertIn("apiGet", html)
        self.assertIn("apiPost", html)
        self.assertIn('data-action="refresh-dashboard"', html)
        self.assertIn('data-action="save-kol"', html)
        self.assertIn('data-action="submit-message"', html)
        self.assertIn('data-action="evaluate-risk"', html)
        self.assertNotIn("Approve or reject pending review-mode signals through backend permission checks.", html)
        self.assertNotIn("Manual trade operations route through service methods", html)

    def test_dashboard_html_exposes_full_console_workflow_sections(self):
        service = CopyTradeService(self.store)
        self.store.record_realized_pnl(
            pnl_id="pnl-dashboard-loss",
            kol_id="kol-alpha",
            symbol="BTCUSDT",
            source_action_id="act-dashboard-loss",
            realized_pnl=-18.0,
        )
        self.store.set_system_state(
            BINANCE_USER_DATA_STREAM_STATE_KEY,
            json.dumps(
                {
                    "status": "running",
                    "events_processed": 7,
                    "events_attributed": 3,
                    "failures": 1,
                }
            ),
        )

        html = WebUI(self.store, service)._dashboard_html()

        expected_sections = [
            "系统概览",
            "配置中心",
            "信号列表",
            "待审核",
            "仓位与订单",
            "手动控制",
            "风控与熔断",
            "汇总统计",
            "运行状态",
            "审计日志",
        ]
        expected_view_hooks = [
            'data-view-tab="overview"',
            'data-view-tab="config"',
            'data-view-tab="signals"',
            'data-view-tab="positions"',
            'data-view-tab="risk"',
            'data-view-tab="stats"',
            'data-view-tab="ops"',
            'data-view-tab="audit"',
            'data-view="overview"',
            'data-view="config" hidden',
            'data-view="signals" hidden',
            'data-view="positions" hidden',
            'data-view="risk" hidden',
            'data-view="stats" hidden',
            'data-view="ops" hidden',
            'data-view="audit" hidden',
        ]
        expected_api_paths = [
            "/api/kol/config",
            "/api/message",
            "/api/signals/approve",
            "/api/signals/reject",
            "/api/positions/close",
            "/api/positions/cancel-orders",
            "/api/risk/evaluate",
            "/api/risk/settings",
            "/api/reconcile/binance-positions",
            "/api/reconcile/binance-fills",
            "/api/emergency-stop",
            "/api/emergency-stop/resume",
            "/api/audit/delete",
            "/api/backtests",
            "/api/ops/status",
            "/metrics",
        ]
        expected_metrics = [
            "实时风控指标",
            "运行风控配置",
            "已保存回测",
            "account_daily_loss",
            "account_daily_loss_limit",
            "kol_daily_loss",
            "consecutive_losses",
            "Binance 用户数据流",
            "已处理事件",
            "backtest-file --save-result",
            "18.0",
        ]
        for section in expected_sections:
            self.assertIn(section, html)
        for hook in expected_view_hooks:
            self.assertIn(hook, html)
        for path in expected_api_paths:
            self.assertIn(path, html)
        for metric in expected_metrics:
            self.assertIn(metric, html)
        self.assertIn("X-Role: ADMIN", html)
        self.assertNotIn("KOL Configuration", html)
        self.assertNotIn("Signal Ingestion", html)
        self.assertNotIn("Positions & Orders", html)

    def test_dashboard_html_adds_trade_performance_visuals_to_overview(self):
        service = CopyTradeService(self.store)
        self.store.record_realized_pnl(
            pnl_id="pnl-dashboard-win-1",
            kol_id="kol-alpha",
            symbol="BTCUSDT",
            source_action_id="act-dashboard-win-1",
            realized_pnl=25.0,
        )
        self.store.record_realized_pnl(
            pnl_id="pnl-dashboard-win-2",
            kol_id="kol-alpha",
            symbol="ETHUSDT",
            source_action_id="act-dashboard-win-2",
            realized_pnl=15.0,
        )
        self.store.record_realized_pnl(
            pnl_id="pnl-dashboard-loss-1",
            kol_id="kol-alpha",
            symbol="SOLUSDT",
            source_action_id="act-dashboard-loss-1",
            realized_pnl=-10.0,
        )

        html = WebUI(self.store, service)._dashboard_html()

        expected_chart_hooks = [
            'class="performance-grid"',
            'class="chart-card"',
            'data-chart="win-rate"',
            'data-chart="return-rate"',
            'data-chart="total-rr"',
            'data-chart="net-pnl"',
            'data-chart="kol-comparison"',
            'role="img"',
            "aria-label=\"胜率 66.7%\"",
        ]
        expected_trade_labels = [
            "胜率",
            "收益率",
            "总 RR",
            "平均 RR",
            "净盈亏",
            "交易次数",
            "KOL 表现",
            "66.7%",
            "60.0%",
            "+30.00",
            "0.60R",
            "3 笔",
        ]
        for hook in expected_chart_hooks:
            self.assertIn(hook, html)
        for label in expected_trade_labels:
            self.assertIn(label, html)

    def test_dashboard_html_exposes_kol_history_backtest_statistics(self):
        service = CopyTradeService(self.store)
        signal = service.process_discord_message(
            message_id="msg-dashboard-history",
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

        html = WebUI(self.store, service)._dashboard_html()

        expected_hooks = [
            "/api/kol/backtest-summary",
            "/api/kol/backtest-refresh",
            'data-kol-backtest-summary',
            'data-action="refresh-kol-history-backtest"',
            'data-chart="kol-backtest-win-rate"',
            'data-chart="kol-backtest-profit-factor"',
            'data-chart="kol-backtest-rr"',
            'data-chart="kol-backtest-equity"',
            'data-table="kol-backtest-results"',
            'data-table="kol-backtest-trades"',
            "loadKOLBacktestSummary",
        ]
        expected_copy = [
            "KOL 历史战绩",
            "历史回测胜率",
            "收益因子",
            "历史总 RR",
            "资金曲线",
            "对应 KOL 的已保存回测",
            "对应 KOL 的最近交易",
            "alpha history",
        ]
        for hook in expected_hooks:
            self.assertIn(hook, html)
        self.assertIn("自动拉取近 30 天 Discord 历史并回测", html)
        for copy in expected_copy:
            self.assertIn(copy, html)

    def test_dashboard_has_kol_backtest_job_polling_ui(self):
        service = CopyTradeService(self.store)
        html = WebUI(self.store, service)._dashboard_html()

        self.assertIn("/api/kol/backtest-job?job_id=", html)
        self.assertIn("/api/kol/backtest-jobs?kol_id=", html)
        self.assertIn("pollKOLBacktestJob", html)
        self.assertIn("后台任务", html)
        self.assertIn("回测状态", html)
        self.assertIn("responseText", html)
        self.assertIn("请求失败", html)

    def test_dashboard_html_supports_multi_kol_beginner_configuration(self):
        service = CopyTradeService(self.store)
        self.store.upsert_kol_config(
            KOLConfig(
                kol_id="kol-beta",
                channel_id="channel-beta",
                name="Beta KOL",
                enabled=False,
                execution_mode=ExecutionMode.REVIEW,
                max_loss_per_trade=25.0,
                default_sl_percent=0.015,
                rr_template=(1.0, 1.5, 2.0),
            )
        )

        html = WebUI(self.store, service)._dashboard_html()

        expected_multi_kol_hooks = [
            'id="kol-config-data"',
            'class="kol-config-layout"',
            'data-kol-config-list',
            'data-kol-advanced-section="risk"',
            'data-kol-advanced-section="orders"',
            'data-action="select-kol-config"',
            'data-action="new-kol-config"',
            'data-config-field="kol_id"',
            "fillKolForm",
            "selectKOLConfig",
            "renderKOLConfigList",
            "kol-beta",
            "Beta KOL",
        ]
        expected_beginner_copy = [
            "选择一个 KOL 后，只会修改这个 KOL 的配置。",
            "什么是 KOL ID",
            "频道 ID 从 Discord 频道复制",
            "自动模式会直接下单",
            "审核模式只进入人工确认",
            "单笔最大亏损",
            "默认止损比例",
            "RR 模板",
            "最低置信度",
            "最多同时持仓",
            "小白建议",
        ]
        for hook in expected_multi_kol_hooks:
            self.assertIn(hook, html)
        for copy in expected_beginner_copy:
            self.assertIn(copy, html)

    def test_config_center_prioritizes_kol_setup_and_reduces_beginner_cognitive_load(self):
        service = CopyTradeService(self.store)

        html = WebUI(self.store, service)._dashboard_html()

        self.assertIn('data-config-section="quick-start"', html)
        self.assertIn('data-config-section="kol"', html)
        self.assertIn('data-config-section="system"', html)
        self.assertIn('data-config-section="ai-learning"', html)
        self.assertLess(html.index('data-config-section="quick-start"'), html.index('data-config-section="kol"'))
        self.assertLess(html.index('data-config-section="kol"'), html.index('data-config-section="system"'))
        self.assertIn("<summary>系统连接、API 与密钥</summary>", html)
        self.assertIn("高级风控参数", html)
        self.assertIn("高级下单限制", html)
        self.assertIn("先做这 3 步", html)
        self.assertIn("第一步：连接 Discord", html)
        self.assertIn("第二步：添加 KOL", html)
        self.assertIn("第三步：先人工审核观察", html)
        self.assertIn('href="#config"', html)
        self.assertIn('href="#system-config-section"', html)
        self.assertIn('href="#ai-learning-section"', html)
        self.assertIn("sectionViewForHash", html)
        self.assertIn("revealHashTarget", html)
        self.assertIn("table.compact-table", html)
        self.assertIn("@media (max-width: 520px)", html)
        self.assertIn(".table-wrap table", html)

    def test_dashboard_html_exposes_beginner_system_api_configuration(self):
        service = CopyTradeService(self.store)
        config = AppConfig(
            environment="dev",
            database_path=str(self.db_path),
            binance_api_key="binance-secret",
            ai_api_key="ai-secret",
            ai_base_url="https://llm.example/v1/chat/completions",
            ai_model="trade-text-model",
            ai_vision_api_key="vision-secret",
            ai_vision_base_url="https://vision.example/v1/chat/completions",
            ai_vision_model="chart-vision-model",
        )

        html = WebUI(self.store, service, config=config)._dashboard_html()

        expected_hooks = [
            'id="system-config-form"',
            'data-action="save-system-config"',
            'data-system-config-field="APP_ENV"',
            'data-system-config-field="AI_BASE_URL"',
            'data-system-config-field="AI_MODEL"',
            'data-system-config-field="AI_VISION_API_KEY"',
            'data-system-config-field="AI_VISION_BASE_URL"',
            'data-system-config-field="AI_VISION_MODEL"',
            'data-secret-status="ai_api_key"',
            'data-secret-status="ai_vision_api_key"',
            "/api/system/config",
            "systemConfigPayload",
            "fillSystemConfigForm",
        ]
        expected_copy = [
            "系统连接配置",
            "大模型 API 接口",
            "识图模型 API 接口",
            "AI API Key",
            "AI 接口地址",
            "文本模型",
            "识图模型",
            "Discord Token",
            "Binance API Key",
            "留空表示不修改当前密钥",
            "新手说明",
        ]
        for hook in expected_hooks:
            self.assertIn(hook, html)
        for copy in expected_copy:
            self.assertIn(copy, html)
        self.assertIn("trade-text-model", html)
        self.assertIn("chart-vision-model", html)
        self.assertNotIn("ai-secret", html)
        self.assertNotIn("vision-secret", html)
        self.assertNotIn("binance-secret", html)

    def test_dashboard_html_exposes_ai_learning_configuration_and_safe_suggestions(self):
        service = CopyTradeService(self.store)
        config = AppConfig(
            ai_learning_api_key="learning-secret",
            ai_learning_base_url="https://learn.example/v1/chat/completions",
            ai_learning_model="trade-learning-model",
            ai_learning_enabled=True,
            ai_learning_mode="suggest_only",
        )

        html = WebUI(self.store, service, config=config)._dashboard_html()

        expected_hooks = [
            'data-config-section="ai-learning"',
            'data-system-config-field="AI_LEARNING_API_KEY"',
            'data-system-config-field="AI_LEARNING_BASE_URL"',
            'data-system-config-field="AI_LEARNING_MODEL"',
            'data-system-config-field="AI_LEARNING_ENABLED"',
            'data-system-config-field="AI_LEARNING_MODE"',
            'data-action="load-ai-learning-suggestions"',
            'data-ai-learning-output',
            'data-secret-status="ai_learning_api_key"',
            'typeof value === "boolean"',
            "/api/ai-learning/suggestions",
        ]
        expected_copy = [
            "AI 自主学习进化",
            "参数学习模型 API",
            "只生成参数建议",
            "不会自动修改实盘配置",
            "应用任何建议前都需要人工确认",
            "读取学习建议",
        ]
        for hook in expected_hooks:
            self.assertIn(hook, html)
        for copy in expected_copy:
            self.assertIn(copy, html)
        self.assertIn("trade-learning-model", html)
        self.assertNotIn("learning-secret", html)


if __name__ == "__main__":
    unittest.main()
