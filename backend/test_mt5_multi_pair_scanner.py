import unittest
from types import SimpleNamespace

from mt5_multi_pair_scanner import MT5MultiPairScanner


class FakeBotState:
    def __init__(self, failing_symbols=None):
        self.lock = __import__("threading").RLock()
        self.market_data = {}
        self.failing_symbols = set(failing_symbols or [])
        self.refreshed = []

    def refresh_market_data(self, symbol):
        self.refreshed.append(symbol)

        if symbol in self.failing_symbols:
            raise RuntimeError("Simulated market data failure")

        self.market_data[symbol] = {
            "current_price": 1.1000,
            "last_update": 1800000000.0,
            "error": None,
        }
        return 1.1000


class FakeExecutor:
    SYMBOLS = {
        "EUR/USD": "EURUSD",
        "GBP/USD": "GBPUSD",
        "USD/JPY": "USDJPY",
        "GBP/JPY": "GBPJPY",
    }
    MIN_REWARD_RISK_RATIO = 1.5

    def __init__(self, blocked=None, failed_preflight=None, ratios=None):
        self.blocked = set(blocked or [])
        self.failed_preflight = set(failed_preflight or [])
        self.ratios = ratios or {}
        self.prepared = []
        self.preflighted = []
        self.submission_calls = 0

    def prepare_proposal(self, symbol):
        self.prepared.append(symbol)

        if symbol in self.blocked:
            return {
                "status": "BLOCKED",
                "reason": "Simulated HOLD signal",
                "order_submitted": False,
            }

        return {
            "status": "PROPOSAL_READY",
            "order_submitted": False,
            "proposal": {"symbol": symbol},
        }

    def preflight_proposal(self, proposal_result):
        symbol = proposal_result["proposal"]["symbol"]
        self.preflighted.append(symbol)

        if symbol in self.failed_preflight:
            return {
                "status": "BLOCKED",
                "reason": "Simulated broker rejection",
                "order_submitted": False,
            }

        ratio = self.ratios.get(symbol, 2.0)
        direction = "BUY"
        entry = 1.1000
        risk = 0.0010
        reward = risk * ratio

        return {
            "status": "PREFLIGHT_PASSED",
            "order_submitted": False,
            "proposal": {
                "symbol": symbol,
                "direction": direction,
                "confidence": 0.8,
                "spread_points": 10,
            },
            "preflight": {
                "request": {
                    "price": entry,
                    "sl": entry - risk,
                    "tp": entry + reward,
                }
            },
        }


class TestMT5MultiPairScanner(unittest.TestCase):

    def setUp(self):
        self.bot_state = FakeBotState()
        self.executor = FakeExecutor()
        self.scanner = MT5MultiPairScanner(
            self.bot_state,
            self.executor,
        )

    def test_scans_all_supported_pairs(self):
        result = self.scanner.scan()

        self.assertEqual(
            self.bot_state.refreshed,
            list(self.executor.SYMBOLS.keys()),
        )
        self.assertEqual(len(result["results"]), 4)
        self.assertEqual(result["status"], "CANDIDATE_SELECTED")

    def test_selects_highest_reward_risk_candidate(self):
        self.executor.ratios = {
            "EUR/USD": 1.8,
            "GBP/USD": 2.5,
            "USD/JPY": 2.0,
            "GBP/JPY": 1.6,
        }

        result = self.scanner.scan()

        self.assertEqual(result["selected"]["symbol"], "GBP/USD")
        self.assertAlmostEqual(
            result["selected"]["reward_risk_ratio"],
            2.5,
        )

    def test_blocked_pair_does_not_stop_other_pairs(self):
        self.executor.blocked = {"EUR/USD"}

        result = self.scanner.scan()

        self.assertEqual(len(self.bot_state.refreshed), 4)
        self.assertEqual(result["selected"]["symbol"], "GBP/USD")
        self.assertEqual(
            result["results"][0]["status"],
            "BLOCKED",
        )

    def test_market_data_failure_does_not_stop_other_pairs(self):
        self.bot_state.failing_symbols = {"EUR/USD"}

        result = self.scanner.scan()

        self.assertEqual(len(self.bot_state.refreshed), 4)
        self.assertEqual(result["status"], "CANDIDATE_SELECTED")
        self.assertEqual(result["results"][0]["status"], "BLOCKED")

    def test_failed_preflight_is_rejected(self):
        self.executor.failed_preflight = {"EUR/USD"}

        result = self.scanner.scan()

        self.assertNotEqual(result["selected"]["symbol"], "EUR/USD")
        self.assertEqual(result["results"][0]["status"], "BLOCKED")

    def test_below_minimum_reward_risk_is_rejected(self):
        self.executor.ratios = {
            symbol: 1.4
            for symbol in self.executor.SYMBOLS
        }

        result = self.scanner.scan()

        self.assertEqual(result["status"], "NO_VALID_TRADE")
        self.assertIsNone(result["selected"])
        self.assertEqual(result["candidates"], [])

    def test_no_valid_candidate_returns_safe_wait(self):
        self.executor.blocked = set(self.executor.SYMBOLS)

        result = self.scanner.scan()

        self.assertEqual(result["status"], "NO_VALID_TRADE")
        self.assertIsNone(result["selected"])
        self.assertFalse(result["order_submitted"])

    def test_unsupported_symbol_is_rejected(self):
        with self.assertRaises(ValueError):
            MT5MultiPairScanner(
                self.bot_state,
                self.executor,
                symbols=["BTC/USD"],
            )

    def test_scanner_never_submits_orders(self):
        self.scanner.scan()

        self.assertEqual(self.executor.submission_calls, 0)


if __name__ == "__main__":
    unittest.main()
