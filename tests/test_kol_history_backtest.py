import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from autotrade.kol_history import (
    DiscordChannelHistoryClient,
    KOLDiscordHistoryBacktestRunner,
    discord_snowflake_from_datetime,
)
from autotrade.models import ExecutionMode, KOLConfig, RawMessage
from autotrade.signal_parser import SignalParser
from autotrade.state_store import StateStore
from autotrade.statistics import StatisticsEngine


class FakeHTTPClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, headers=None, body=None, timeout=10):
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "body": body, "timeout": timeout})
        return self.responses.pop(0)


class FakeKlineClient:
    def __init__(self):
        self.calls = []

    def fetch_candles(self, symbol, start, end, interval="1h"):
        self.calls.append({"symbol": symbol, "start": start, "end": end, "interval": interval})
        return [
            {"open": 100.0, "high": 104.0, "low": 99.0, "close": 103.0},
            {"open": 103.0, "high": 111.0, "low": 102.0, "close": 110.0},
        ]


class FakeImageParser:
    def __init__(self):
        self.calls = []

    def parse_image(self, image_url):
        self.calls.append(image_url)
        return {
            "symbol": "ETHUSDT",
            "side": "LONG",
            "entry_prices": [100.0],
            "stop_loss": 95.0,
            "take_profits": [110.0],
            "confidence": 0.91,
        }


def _message_id(at: datetime, increment: int = 0) -> str:
    return str(discord_snowflake_from_datetime(at) + increment)


class KOLHistoryBacktestTests(unittest.TestCase):
    def test_text_parser_handles_real_kol_formats_without_keyword_symbol_false_positives(self):
        parser = SignalParser()
        cases = [
            (
                "Long Limit $BTC Entry : 76 785 Stop Loss : 75 840",
                "BTCUSDT",
                "LONG",
                76785.0,
                75840.0,
            ),
            (
                "Long Limit $ETH Entry : 2099 Stop Loss : 2061 Take Profit : 2186",
                "ETHUSDT",
                "LONG",
                2099.0,
                2061.0,
            ),
            (
                "Shorted DOGE here SL: 0.10604",
                "DOGEUSDT",
                "SHORT",
                None,
                0.10604,
            ),
            (
                "> 回复 @Blasto: BTC Long is filled - Closing ETH here at almost breakeven",
                None,
                None,
                None,
                None,
            ),
            (
                "I have a high conviction of making an inducement to the poi below at 4180 here",
                None,
                None,
                None,
                None,
            ),
        ]

        for index, (content, symbol, side, entry, stop_loss) in enumerate(cases, start=1):
            raw = RawMessage(
                message_id=f"parser-real-kol-{index}",
                channel_id="channel-alpha",
                kol_id="kol-alpha",
                author="kol",
                content=content,
            )

            result = parser.parse_signal(raw, min_confidence=0.75)

            if symbol is None:
                self.assertIsNone(result.signal, content)
                self.assertEqual(result.reject_reason, "NO_VALID_SIGNAL")
                continue
            self.assertIsNotNone(result.signal, content)
            self.assertEqual(result.signal.symbol, symbol)
            self.assertEqual(result.signal.side, side)
            if entry is None:
                self.assertEqual(result.signal.entry_prices, [])
            else:
                self.assertEqual(result.signal.entry_prices[0], entry)
            self.assertEqual(result.signal.stop_loss, stop_loss)

    def test_discord_history_client_fetches_pages_and_filters_to_since_time(self):
        now = datetime(2026, 6, 16, 0, 0, tzinfo=timezone.utc)
        inside_new = now - timedelta(days=2)
        inside_old = now - timedelta(days=20)
        outside = now - timedelta(days=45)
        http = FakeHTTPClient(
            [
                {
                    "status": 200,
                    "json": [
                        {"id": _message_id(inside_new, 2), "timestamp": inside_new.isoformat(), "content": "ETH long entry 100 sl 95 tp 110"},
                        {"id": _message_id(inside_old, 1), "timestamp": inside_old.isoformat(), "content": "BTC long entry 100 sl 95 tp 110"},
                    ],
                },
                {
                    "status": 200,
                    "json": [
                        {"id": _message_id(outside, 3), "timestamp": outside.isoformat(), "content": "SOL long entry 100 sl 95 tp 110"},
                    ],
                },
            ]
        )
        client = DiscordChannelHistoryClient("discord-token", http_client=http)

        messages = client.fetch_messages_since("channel-alpha", since=now - timedelta(days=30), until=now)

        self.assertEqual([item["id"] for item in messages], [_message_id(inside_old, 1), _message_id(inside_new, 2)])
        self.assertEqual(http.calls[0]["headers"]["Authorization"], "Bot discord-token")
        self.assertIn("/channels/channel-alpha/messages?limit=100", http.calls[0]["url"])
        self.assertIn("before=", http.calls[1]["url"])

    def test_discord_history_client_falls_back_to_raw_authorization_for_self_tokens(self):
        now = datetime(2026, 6, 16, 0, 0, tzinfo=timezone.utc)
        http = FakeHTTPClient(
            [
                {"status": 403, "json": {"message": "bot auth rejected"}},
                {
                    "status": 200,
                    "json": [
                        {
                            "id": _message_id(now - timedelta(days=1), 1),
                            "timestamp": (now - timedelta(days=1)).isoformat(),
                            "content": "BTC long entry 100 sl 95 tp 110",
                        }
                    ],
                },
                {"status": 200, "json": []},
            ]
        )
        client = DiscordChannelHistoryClient("self-token", http_client=http)

        messages = client.fetch_messages_since("channel-alpha", since=now - timedelta(days=30), until=now)

        self.assertEqual(len(messages), 1)
        self.assertEqual(http.calls[0]["headers"]["Authorization"], "Bot self-token")
        self.assertEqual(http.calls[1]["headers"]["Authorization"], "self-token")
        self.assertIn("User-Agent", http.calls[1]["headers"])

    def test_kol_discord_history_backtest_saves_separate_kol_result_without_live_actions(self):
        now = datetime(2026, 6, 16, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "history.sqlite3")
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
                discord_http = FakeHTTPClient(
                    [
                        {
                            "status": 200,
                            "json": [
                                {
                                    "id": _message_id(now - timedelta(days=1), 1),
                                    "channel_id": "channel-alpha",
                                    "timestamp": (now - timedelta(days=1)).isoformat(),
                                    "author": {"username": "kol"},
                                    "content": "BTC long entry 100 sl 95 tp 110",
                                    "attachments": [],
                                },
                                {
                                    "id": _message_id(now - timedelta(days=1), 2),
                                    "channel_id": "channel-alpha",
                                    "timestamp": (now - timedelta(days=1)).isoformat(),
                                    "author": {"username": "kol"},
                                    "content": "not a trade signal",
                                    "attachments": [],
                                },
                            ],
                        },
                        {"status": 200, "json": []},
                    ]
                )
                runner = KOLDiscordHistoryBacktestRunner(
                    store,
                    discord_token="discord-token",
                    discord_http_client=discord_http,
                    kline_client=FakeKlineClient(),
                    now=lambda: now,
                )

                saved = runner.refresh_kol_backtest("kol-alpha", days=30)

                self.assertEqual(saved["result"]["kol_id"], "kol-alpha")
                self.assertEqual(saved["result"]["channel_id"], "channel-alpha")
                self.assertEqual(saved["result"]["messages_total"], 2)
                self.assertEqual(saved["result"]["signals_parsed"], 1)
                self.assertEqual(saved["result"]["parse_diagnostics"]["messages_rejected"], 1)
                self.assertEqual(saved["result"]["parse_diagnostics"]["rejections"]["NO_VALID_SIGNAL"], 1)
                self.assertEqual(saved["summary"]["trades"], 1)
                self.assertEqual(saved["summary"]["wins"], 1)
                self.assertEqual(saved["result"]["trades"][0]["kol_id"], "kol-alpha")
                self.assertIn("discord://channel/channel-alpha", saved["source"])
                self.assertEqual(store.count_trade_actions(), 0)
                self.assertEqual(store.get_active_positions(), [])

                history = StatisticsEngine(store).kol_backtest_summary("kol-alpha")
                self.assertEqual(history["backtests"][0]["backtest_id"], "bt_discord_30d_kol_alpha")
                self.assertEqual(history["backtests"][0]["trades"], 1)
                self.assertEqual(history["backtests"][0]["wins"], 1)
                self.assertEqual(history["recent_trades"][0]["symbol"], "BTCUSDT")
            finally:
                store.close()

    def test_kol_history_backtest_uses_image_parser_and_records_diagnostics(self):
        now = datetime(2026, 6, 16, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "history-images.sqlite3")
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
                discord_http = FakeHTTPClient(
                    [
                        {
                            "status": 200,
                            "json": [
                                {
                                    "id": _message_id(now - timedelta(days=1), 1),
                                    "channel_id": "channel-alpha",
                                    "timestamp": (now - timedelta(days=1)).isoformat(),
                                    "author": {"username": "kol"},
                                    "content": "",
                                    "attachments": [
                                        {
                                            "content_type": "image/png",
                                            "url": "https://cdn.example.test/chart.png",
                                        }
                                    ],
                                },
                                {
                                    "id": _message_id(now - timedelta(days=1), 2),
                                    "channel_id": "channel-alpha",
                                    "timestamp": (now - timedelta(days=1)).isoformat(),
                                    "author": {"username": "kol"},
                                    "content": "random chat",
                                    "attachments": [],
                                },
                            ],
                        },
                        {"status": 200, "json": []},
                    ]
                )
                image_parser = FakeImageParser()
                runner = KOLDiscordHistoryBacktestRunner(
                    store,
                    discord_token="discord-token",
                    discord_http_client=discord_http,
                    kline_client=FakeKlineClient(),
                    image_parser=image_parser,
                    now=lambda: now,
                )

                saved = runner.refresh_kol_backtest("kol-alpha", days=30)

                diagnostics = saved["result"]["parse_diagnostics"]
                self.assertEqual(image_parser.calls, ["https://cdn.example.test/chart.png"])
                self.assertEqual(saved["result"]["signals_parsed"], 1)
                self.assertEqual(diagnostics["image_messages"], 1)
                self.assertEqual(diagnostics["image_analysis_attempted"], 1)
                self.assertEqual(diagnostics["messages_rejected"], 1)
                self.assertEqual(diagnostics["rejections"]["NO_VALID_SIGNAL"], 1)
                self.assertEqual(diagnostics["rejected_samples"][0]["message_id"], _message_id(now - timedelta(days=1), 2))
            finally:
                store.close()

    def test_kol_discord_history_backtest_requires_configured_kol_and_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "missing.sqlite3")
            try:
                runner = KOLDiscordHistoryBacktestRunner(store, discord_token=None, kline_client=FakeKlineClient())

                with self.assertRaisesRegex(ValueError, "KOL_CONFIG_NOT_FOUND"):
                    runner.refresh_kol_backtest("missing-kol")

                store.upsert_kol_config(
                    KOLConfig(
                        kol_id="kol-alpha",
                        channel_id="channel-alpha",
                        name="Alpha KOL",
                        enabled=True,
                        execution_mode=ExecutionMode.REVIEW,
                        max_loss_per_trade=50.0,
                    )
                )
                with self.assertRaisesRegex(ValueError, "DISCORD_TOKEN_REQUIRED"):
                    runner.refresh_kol_backtest("kol-alpha")
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
