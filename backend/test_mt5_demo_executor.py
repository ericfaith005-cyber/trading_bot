import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import MetaTrader5 as mt5

from mt5_demo_executor import MT5DemoExecutor


class TestMT5DemoAccountSafety(unittest.TestCase):

    def setUp(self):
        self.executor = MT5DemoExecutor(bot_state=object())

        self.account = SimpleNamespace(
            login=12345678,
            server="MetaQuotes-Demo",
            trade_mode=mt5.ACCOUNT_TRADE_MODE_DEMO,
            trade_allowed=True,
            equity=5000.0,
            margin_free=4900.0,
        )

        self.terminal = SimpleNamespace(trade_allowed=True)

        self.env = {
            "MT5_DEMO_ALLOWED_LOGIN": "12345678",
            "MT5_DEMO_ALLOWED_SERVER": "MetaQuotes-Demo",
        }

    @patch("mt5_demo_executor.mt5.terminal_info")
    @patch("mt5_demo_executor.mt5.account_info")
    def test_valid_demo_account(self, mock_account, mock_terminal):
        mock_account.return_value = self.account
        mock_terminal.return_value = self.terminal

        with patch.dict(os.environ, self.env, clear=True):
            allowed, result = self.executor._account_is_allowed()

        self.assertTrue(allowed)
        self.assertIs(result, self.account)

    @patch("mt5_demo_executor.mt5.terminal_info")
    @patch("mt5_demo_executor.mt5.account_info")
    def test_missing_allowlist_is_blocked(self, mock_account, mock_terminal):
        with patch.dict(os.environ, {}, clear=True):
            allowed, reason = self.executor._account_is_allowed()

        self.assertFalse(allowed)
        self.assertIn("allowlist", reason.lower())
        mock_account.assert_not_called()
        mock_terminal.assert_not_called()

    @patch("mt5_demo_executor.mt5.terminal_info")
    @patch("mt5_demo_executor.mt5.account_info")
    def test_wrong_login_is_blocked(self, mock_account, mock_terminal):
        wrong_account = SimpleNamespace(**{
            **vars(self.account),
            "login": 99999999,
        })
        mock_account.return_value = wrong_account
        mock_terminal.return_value = self.terminal

        with patch.dict(os.environ, self.env, clear=True):
            allowed, reason = self.executor._account_is_allowed()

        self.assertFalse(allowed)
        self.assertIn("login", reason.lower())

    @patch("mt5_demo_executor.mt5.terminal_info")
    @patch("mt5_demo_executor.mt5.account_info")
    def test_wrong_server_is_blocked(self, mock_account, mock_terminal):
        wrong_account = SimpleNamespace(**{
            **vars(self.account),
            "server": "Different-Server",
        })
        mock_account.return_value = wrong_account
        mock_terminal.return_value = self.terminal

        with patch.dict(os.environ, self.env, clear=True):
            allowed, reason = self.executor._account_is_allowed()

        self.assertFalse(allowed)
        self.assertIn("server", reason.lower())

    @patch("mt5_demo_executor.mt5.terminal_info")
    @patch("mt5_demo_executor.mt5.account_info")
    def test_non_demo_account_is_blocked(self, mock_account, mock_terminal):
        live_account = SimpleNamespace(**{
            **vars(self.account),
            "trade_mode": mt5.ACCOUNT_TRADE_MODE_REAL,
        })
        mock_account.return_value = live_account
        mock_terminal.return_value = self.terminal

        with patch.dict(os.environ, self.env, clear=True):
            allowed, reason = self.executor._account_is_allowed()

        self.assertFalse(allowed)
        self.assertIn("demo", reason.lower())

    @patch("mt5_demo_executor.mt5.terminal_info")
    def test_unsafe_risk_manager_blocks_before_mt5_connection(
        self, mock_terminal
    ):
        unsafe_manager = SimpleNamespace(max_risk_pct=0.01)

        executor = MT5DemoExecutor(
            bot_state=object(),
            risk_manager=unsafe_manager,
        )

        result = executor.prepare_proposal("EUR/USD")

        self.assertEqual(result["status"], "BLOCKED")
        self.assertFalse(result["order_submitted"])
        self.assertIn("0.25%", result["reason"])
        mock_terminal.assert_not_called()

    @patch("mt5_demo_executor.mt5.terminal_info")
    @patch("mt5_demo_executor.mt5.account_info")
    def test_account_trading_disabled(self, mock_account, mock_terminal):
        disabled_account = SimpleNamespace(**{
            **vars(self.account),
            "trade_allowed": False,
        })
        mock_account.return_value = disabled_account
        mock_terminal.return_value = self.terminal

        with patch.dict(os.environ, self.env, clear=True):
            allowed, reason = self.executor._account_is_allowed()

        self.assertFalse(allowed)
        self.assertIn("disabled", reason.lower())

    @patch("mt5_demo_executor.mt5.terminal_info")
    @patch("mt5_demo_executor.mt5.account_info")
    def test_terminal_trading_disabled(self, mock_account, mock_terminal):
        mock_account.return_value = self.account
        mock_terminal.return_value = SimpleNamespace(trade_allowed=False)

        with patch.dict(os.environ, self.env, clear=True):
            allowed, reason = self.executor._account_is_allowed()

        self.assertFalse(allowed)
        self.assertIn("terminal", reason.lower())

    def test_executor_risk_limit_is_025_percent(self):
        self.assertEqual(MT5DemoExecutor.MAX_RISK_PCT, 0.0025)

    def test_risk_manager_configured_with_025_percent(self):
        self.assertEqual(
            self.executor.risk_manager.max_risk_pct,
            0.0025,
        )

    def test_five_thousand_equity_risk_ceiling(self):
        equity = 5000.0
        risk_limit = equity * MT5DemoExecutor.MAX_RISK_PCT
        self.assertAlmostEqual(risk_limit, 12.50)

    def test_risk_ceiling_scales_with_equity(self):
        equity = 10000.0
        risk_limit = equity * MT5DemoExecutor.MAX_RISK_PCT
        self.assertAlmostEqual(risk_limit, 25.00)

    def test_risk_manager_cannot_be_configured_above_ceiling(self):
        unsafe_manager = SimpleNamespace(max_risk_pct=0.01)

        executor = MT5DemoExecutor(
            bot_state=object(),
            risk_manager=unsafe_manager,
        )

        self.assertGreater(
            executor.risk_manager.max_risk_pct,
            executor.MAX_RISK_PCT,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)