import unittest
from types import SimpleNamespace
from unittest.mock import patch

import MetaTrader5 as mt5

from mt5_demo_executor import MT5DemoExecutor


class TestMT5Preflight(unittest.TestCase):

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

        self.result = {
            "status": "PROPOSAL_READY",
            "order_submitted": False,
            "proposal": {
                "symbol": "EUR/USD",
                "mt5_symbol": "EURUSD",
                "direction": "BUY",
                "volume_lots": 0.01,
                "entry_price": 1.07002,
                "stop_loss": 1.06950,
                "take_profit": 1.07100,
                "estimated_loss": 5.20,
                "maximum_allowed_loss": 12.50,
                "estimated_margin": 10.70,
                "free_margin": 4900.0,
                "equity": 5000.0,
                "account_server": "MetaQuotes-Demo",
                "account_login_masked": "****5678",
            },
        }

        self.info = SimpleNamespace(
            filling_mode=1,
            trade_exemode=mt5.SYMBOL_TRADE_EXECUTION_MARKET,
            trade_mode=mt5.SYMBOL_TRADE_MODE_FULL,
            point=0.00001,
            digits=5,
            trade_stops_level=0,
            trade_freeze_level=0,
            volume_min=0.01,
            volume_max=100.0,
            volume_step=0.01,
            order_mode=127,
        )

        self.tick = SimpleNamespace(
            bid=1.07000,
            ask=1.07002,
        )

    def _mock_preflight_environment(self, order_check_result):
        self.executor._ensure_connected = lambda: True
        self.executor._account_is_allowed = lambda: (True, self.account)

        self.symbol_select_patch = patch(
            "mt5_demo_executor.mt5.symbol_select",
            return_value=True,
        )
        self.symbol_info_patch = patch(
            "mt5_demo_executor.mt5.symbol_info",
            return_value=self.info,
        )
        self.tick_patch = patch(
            "mt5_demo_executor.mt5.symbol_info_tick",
            return_value=self.tick,
        )
        self.order_check_patch = patch(
            "mt5_demo_executor.mt5.order_check",
            return_value=order_check_result,
        )
        self.loss_patch = patch(
            "mt5_demo_executor.MT5RiskManager.calculate_loss_at_stop",
            return_value=5.20,
        )
        self.order_send_patch = patch(
            "mt5_demo_executor.mt5.order_send"
        )

        self.symbol_select_patch.start()
        self.symbol_info_patch.start()
        self.tick_patch.start()
        self.order_check_patch.start()
        self.loss_patch.start()
        order_send = self.order_send_patch.start()

        self.addCleanup(self.symbol_select_patch.stop)
        self.addCleanup(self.symbol_info_patch.stop)
        self.addCleanup(self.tick_patch.stop)
        self.addCleanup(self.order_check_patch.stop)
        self.addCleanup(self.loss_patch.stop)
        self.addCleanup(self.order_send_patch.stop)

        return order_send

    def test_buy_below_minimum_reward_risk_is_blocked(self):
        self.result["proposal"]["take_profit"] = 1.07070

        order_check = self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done")
        )

        result = self.executor.preflight_proposal(self.result)

        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("reward-to-risk", result["reason"].lower())
        order_check.assert_not_called()

    def test_sell_below_minimum_reward_risk_is_blocked(self):
        proposal = self.result["proposal"]
        proposal["direction"] = "SELL"
        proposal["entry_price"] = 1.07000
        proposal["stop_loss"] = 1.07050
        proposal["take_profit"] = 1.06950

        order_check = self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done")
        )

        result = self.executor.preflight_proposal(self.result)

        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("reward-to-risk", result["reason"].lower())
        order_check.assert_not_called()

    def test_buy_at_minimum_reward_risk_passes_ratio_check(self):
        proposal = self.result["proposal"]
        proposal["entry_price"] = 1.07000
        proposal["stop_loss"] = 1.06950
        proposal["take_profit"] = 1.07075

        self._mock_preflight_environment(
            SimpleNamespace(
                retcode=0,
                comment="Done",
                margin=10.70,
                margin_free=4889.30,
                equity=5000.0,
                margin_level=46728.97,
            )
        )

        result = self.executor.preflight_proposal(self.result)

        self.assertNotEqual(
            result.get("reason", "").lower(),
            "reward-to-risk ratio below minimum",
        )

    def test_sell_at_minimum_reward_risk_passes_ratio_check(self):
        proposal = self.result["proposal"]
        proposal["direction"] = "SELL"
        proposal["entry_price"] = 1.07000
        proposal["stop_loss"] = 1.07050
        proposal["take_profit"] = 1.06925

        self._mock_preflight_environment(
            SimpleNamespace(
                retcode=0,
                comment="Done",
                margin=10.70,
                margin_free=4889.30,
                equity=5000.0,
                margin_level=46728.97,
            )
        )

        result = self.executor.preflight_proposal(self.result)

        self.assertNotEqual(
            result.get("reason", "").lower(),
            "reward-to-risk ratio below minimum",
        )

    def test_broker_rejection_blocks_preflight(self):
        self._mock_preflight_environment(
            SimpleNamespace(retcode=10030, comment="Invalid filling mode")
        )

        result = self.executor.preflight_proposal(self.result)

        self.assertEqual(result["status"], "BLOCKED")
        self.assertFalse(result["order_submitted"])
        self.assertIn("rejected", result["reason"].lower())

    def test_missing_order_check_response_blocks(self):
        self._mock_preflight_environment(None)

        result = self.executor.preflight_proposal(self.result)

        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("no result", result["reason"].lower())

    def test_unsupported_market_filling_mode_blocks(self):
        self.info.filling_mode = 0
        order_check = self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )

        result = self.executor.preflight_proposal(self.result)

        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("filling", result["reason"].lower())

        from unittest.mock import Mock
        self.assertIsInstance(order_check, Mock)
        order_check.assert_not_called()

    def test_long_only_symbol_rejects_sell(self):
        self.info.trade_mode = mt5.SYMBOL_TRADE_MODE_LONGONLY
        self.result["proposal"]["direction"] = "SELL"

        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )

        result = self.executor.preflight_proposal(self.result)

        self.assertEqual(result["status"], "BLOCKED")

    def test_short_only_symbol_rejects_buy(self):
        self.info.trade_mode = mt5.SYMBOL_TRADE_MODE_SHORTONLY

        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )

        result = self.executor.preflight_proposal(self.result)

        self.assertEqual(result["status"], "BLOCKED")

    def test_close_only_symbol_rejects_new_position(self):
        self.info.trade_mode = mt5.SYMBOL_TRADE_MODE_CLOSEONLY

        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )

        result = self.executor.preflight_proposal(self.result)

        self.assertEqual(result["status"], "BLOCKED")

    def test_quote_movement_blocks_stale_proposal(self):
        self.tick.ask = 1.07010

        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )

        result = self.executor.preflight_proposal(self.result)

        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("quote changed", result["reason"].lower())

    def test_volume_below_broker_minimum_is_rejected(self):
        self.result["proposal"]["volume_lots"] = 0.001

        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )

        result = self.executor.preflight_proposal(self.result)

        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("below", result["reason"].lower())

    def test_volume_above_broker_maximum_is_rejected(self):
        self.result["proposal"]["volume_lots"] = 100.01

        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )

        result = self.executor.preflight_proposal(self.result)

        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("maximum", result["reason"].lower())

    def test_volume_not_aligned_to_broker_step_is_rejected(self):
        self.result["proposal"]["volume_lots"] = 0.015

        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )

        result = self.executor.preflight_proposal(self.result)

        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("volume step", result["reason"].lower())

    def test_broker_minimum_volume_is_accepted(self):
        self.result["proposal"]["volume_lots"] = 0.01

        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )

        result = self.executor.preflight_proposal(self.result)

        self.assertEqual(result["status"], "PREFLIGHT_PASSED")
        self.assertEqual(
            result["preflight"]["request"]["volume"],
            0.01,
        )
        self.assertFalse(result["order_submitted"])

    def test_missing_market_order_permission_blocks(self):
        self.info.order_mode = 127 & ~1
        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )
        result = self.executor.preflight_proposal(self.result)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("market orders", result["reason"].lower())

    def test_missing_stop_loss_permission_blocks(self):
        self.info.order_mode = 127 & ~16
        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )
        result = self.executor.preflight_proposal(self.result)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("stop loss", result["reason"].lower())

    def test_missing_take_profit_permission_blocks(self):
        self.info.order_mode = 127 & ~32
        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )
        result = self.executor.preflight_proposal(self.result)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("take profit", result["reason"].lower())

    def test_invalid_broker_volume_step_blocks(self):
        self.info.volume_step = 0
        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )
        result = self.executor.preflight_proposal(self.result)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("volume", result["reason"].lower())

    def test_missing_broker_volume_limits_blocks(self):
        self.info.volume_min = None
        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )
        result = self.executor.preflight_proposal(self.result)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("volume", result["reason"].lower())

    def test_buy_stop_loss_too_close_is_rejected(self):
        self.info.trade_stops_level = 10
        self.result["proposal"]["stop_loss"] = 1.07000
        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )
        result = self.executor.preflight_proposal(self.result)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("stop distances", result["reason"].lower())

    def test_buy_take_profit_too_close_is_rejected(self):
        self.info.trade_stops_level = 10
        self.result["proposal"]["take_profit"] = 1.07005
        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )
        result = self.executor.preflight_proposal(self.result)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("stop distances", result["reason"].lower())

    def test_valid_buy_stop_distances_pass(self):
        self.info.trade_stops_level = 10
        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )
        result = self.executor.preflight_proposal(self.result)
        self.assertEqual(result["status"], "PREFLIGHT_PASSED")

    def test_sell_stop_loss_too_close_is_rejected(self):
        self.info.trade_stops_level = 10
        self.result["proposal"]["direction"] = "SELL"
        self.result["proposal"]["entry_price"] = 1.07000
        self.result["proposal"]["stop_loss"] = 1.07005
        self.result["proposal"]["take_profit"] = 1.06900
        self.tick.bid = 1.07000
        self.tick.ask = 1.07002

        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )
        result = self.executor.preflight_proposal(self.result)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("stop distances", result["reason"].lower())

    def test_sell_take_profit_too_close_is_rejected(self):
        self.info.trade_stops_level = 10
        self.result["proposal"]["direction"] = "SELL"
        self.result["proposal"]["entry_price"] = 1.07000
        self.result["proposal"]["stop_loss"] = 1.07100
        self.result["proposal"]["take_profit"] = 1.06995
        self.tick.bid = 1.07000
        self.tick.ask = 1.07002

        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )
        result = self.executor.preflight_proposal(self.result)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("stop distances", result["reason"].lower())

    def test_insufficient_free_margin_blocks(self):
        self.account.margin_free = 5.0
        self.result["proposal"]["estimated_margin"] = 10.70

        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )
        result = self.executor.preflight_proposal(self.result)

        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("margin", result["reason"].lower())

    def test_zero_free_margin_blocks(self):
        self.account.margin_free = 0.0

        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )
        result = self.executor.preflight_proposal(self.result)

        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("margin", result["reason"].lower())

    def test_invalid_estimated_margin_blocks(self):
        self.result["proposal"]["estimated_margin"] = float("nan")

        self._mock_preflight_environment(
            SimpleNamespace(retcode=0, comment="Done", margin=10.70, margin_free=4889.30, equity=5000.0, margin_level=46728.97)
        )
        result = self.executor.preflight_proposal(self.result)

        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("margin", result["reason"].lower())

    def test_missing_broker_margin_fields_blocks(self):
        result = SimpleNamespace(retcode=0, comment="Done")

        order_send = self._mock_preflight_environment(result)
        outcome = self.executor.preflight_proposal(self.result)

        self.assertEqual(outcome["status"], "BLOCKED")
        order_send.assert_not_called()

    def test_negative_broker_free_margin_blocks(self):
        result = SimpleNamespace(
            retcode=0,
            comment="Done",
            margin=10.70,
            margin_free=-1.0,
            equity=5000.0,
            margin_level=46728.97,
        )

        order_send = self._mock_preflight_environment(result)
        outcome = self.executor.preflight_proposal(self.result)

        self.assertEqual(outcome["status"], "BLOCKED")
        order_send.assert_not_called()

    def test_zero_projected_free_margin_blocks(self):
        result = SimpleNamespace(
            retcode=0,
            comment="Done",
            margin=10.70,
            margin_free=0.0,
            equity=5000.0,
            margin_level=46728.97,
        )

        order_send = self._mock_preflight_environment(result)
        outcome = self.executor.preflight_proposal(self.result)

        self.assertEqual(outcome["status"], "BLOCKED")
        order_send.assert_not_called()

    def test_broker_margin_exceeding_available_margin_blocks(self):
        result = SimpleNamespace(
            retcode=0,
            comment="Done",
            margin=5000.0,
            margin_free=100.0,
            equity=5000.0,
            margin_level=100.0,
        )

        order_send = self._mock_preflight_environment(result)
        outcome = self.executor.preflight_proposal(self.result)

        self.assertEqual(outcome["status"], "BLOCKED")
        order_send.assert_not_called()

    def test_broker_calculated_loss_above_risk_limit_blocks(self):
        order_send = self._mock_preflight_environment(
            SimpleNamespace(
                retcode=0,
                comment="Done",
                margin=10.70,
                margin_free=4889.30,
                equity=5000.0,
                margin_level=46728.97,
            )
        )

        with patch.object(
            self.executor.risk_manager,
            "calculate_loss_at_stop",
            return_value=13.00,
        ):
            outcome = self.executor.preflight_proposal(self.result)

        self.assertEqual(outcome["status"], "BLOCKED")
        self.assertFalse(outcome["order_submitted"])
        order_send.assert_not_called()

    def test_broker_calculated_loss_within_limit_passes(self):
        order_send = self._mock_preflight_environment(
            SimpleNamespace(
                retcode=0,
                comment="Done",
                margin=10.70,
                margin_free=4889.30,
                equity=5000.0,
                margin_level=46728.97,
            )
        )

        with patch.object(
            self.executor.risk_manager,
            "calculate_loss_at_stop",
            return_value=5.20,
        ):
            outcome = self.executor.preflight_proposal(self.result)

        self.assertEqual(outcome["status"], "PREFLIGHT_PASSED")
        self.assertFalse(outcome["order_submitted"])
        order_send.assert_not_called()

    def test_invalid_broker_calculated_loss_blocks(self):
        order_send = self._mock_preflight_environment(
            SimpleNamespace(
                retcode=0,
                comment="Done",
                margin=10.70,
                margin_free=4889.30,
                equity=5000.0,
                margin_level=46728.97,
            )
        )

        with patch.object(
            self.executor.risk_manager,
            "calculate_loss_at_stop",
            return_value=float("nan"),
        ):
            outcome = self.executor.preflight_proposal(self.result)

        self.assertEqual(outcome["status"], "BLOCKED")
        self.assertFalse(outcome["order_submitted"])
        order_send.assert_not_called()

    def test_broker_loss_calculation_failure_blocks(self):
        order_send = self._mock_preflight_environment(
            SimpleNamespace(
                retcode=0,
                comment="Done",
                margin=10.70,
                margin_free=4889.30,
                equity=5000.0,
                margin_level=46728.97,
            )
        )

        with patch.object(
            self.executor.risk_manager,
            "calculate_loss_at_stop",
            side_effect=RuntimeError("Simulated MT5 calculation failure"),
        ):
            outcome = self.executor.preflight_proposal(self.result)

        self.assertEqual(outcome["status"], "BLOCKED")
        self.assertFalse(outcome["order_submitted"])
        order_send.assert_not_called()

    def test_invalid_broker_digits_blocks(self):
        self.info.digits = float("nan")

        order_send = self._mock_preflight_environment(
            SimpleNamespace(
                retcode=0,
                comment="Done",
                margin=10.70,
                margin_free=4889.30,
                equity=5000.0,
                margin_level=46728.97,
            )
        )

        outcome = self.executor.preflight_proposal(self.result)

        self.assertEqual(outcome["status"], "BLOCKED")
        order_send.assert_not_called()

    def test_invalid_broker_stops_level_blocks(self):
        self.info.trade_stops_level = -1

        order_send = self._mock_preflight_environment(
            SimpleNamespace(
                retcode=0,
                comment="Done",
                margin=10.70,
                margin_free=4889.30,
                equity=5000.0,
                margin_level=46728.97,
            )
        )

        outcome = self.executor.preflight_proposal(self.result)

        self.assertEqual(outcome["status"], "BLOCKED")
        order_send.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)