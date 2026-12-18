import threading
import time
import unittest
from types import SimpleNamespace

from mt5_demo_executor import MT5DemoExecutor


class TestMT5DemoMarketData(unittest.TestCase):

    def setUp(self):
        self.bot_state = SimpleNamespace(
            lock=threading.RLock(),
            market_data={
                "EUR/USD": {
                    "enriched_data": SimpleNamespace(empty=False),
                    "current_price": 1.17000,
                    "last_update": time.time(),
                }
            },
            _indicator_summary=lambda enriched, price: {
                "rsi": 55,
                "ema_9": price,
                "ema_21": price,
            },
        )

        self.executor = MT5DemoExecutor(self.bot_state)

    def test_fresh_market_data_accepted(self):
        market, error = self.executor._get_fresh_market_data("EUR/USD")

        self.assertIsNone(error)
        self.assertIsNotNone(market)
        self.assertAlmostEqual(market["price"], 1.17000)
        self.assertLessEqual(
            market["age_seconds"],
            MT5DemoExecutor.MAX_MARKET_DATA_AGE_SECONDS,
        )

    def test_stale_market_data_rejected(self):
        self.bot_state.market_data["EUR/USD"]["last_update"] = (
            time.time() - 300
        )

        market, error = self.executor._get_fresh_market_data("EUR/USD")

        self.assertIsNone(market)
        self.assertIn("stale", error.lower())

    def test_missing_market_data_rejected(self):
        market, error = self.executor._get_fresh_market_data("GBP/USD")

        self.assertIsNone(market)
        self.assertIn("unavailable", error.lower())

    def test_invalid_symbol_rejected(self):
        market, error = self.executor._get_fresh_market_data("BTC/USD")

        self.assertIsNone(market)
        self.assertIn("unsupported", error.lower())

    def test_empty_indicator_data_rejected(self):
        self.bot_state.market_data["EUR/USD"]["enriched_data"] = (
            SimpleNamespace(empty=True)
        )

        market, error = self.executor._get_fresh_market_data("EUR/USD")

        self.assertIsNone(market)
        self.assertIn("empty", error.lower())

    def test_invalid_price_rejected(self):
        self.bot_state.market_data["EUR/USD"]["current_price"] = float("nan")

        market, error = self.executor._get_fresh_market_data("EUR/USD")

        self.assertIsNone(market)
        self.assertIn("price", error.lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)