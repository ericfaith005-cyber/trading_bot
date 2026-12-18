import unittest
from types import SimpleNamespace
from unittest.mock import patch

from mt5_risk import MT5RiskManager


class TestMT5RiskSizing(unittest.TestCase):

    def setUp(self):
        self.risk = MT5RiskManager(max_risk_pct=0.0025)

        self.symbol_info = SimpleNamespace(
            volume_min=0.01,
            volume_max=1.00,
            volume_step=0.01,
        )

    def test_five_thousand_equity_allows_12_50_risk(self):
        allowed = 5000.0 * self.risk.max_risk_pct
        self.assertAlmostEqual(allowed, 12.50)

    def test_ten_thousand_equity_allows_25_risk(self):
        allowed = 10000.0 * self.risk.max_risk_pct
        self.assertAlmostEqual(allowed, 25.00)

    def test_volume_floors_to_broker_step(self):
        result = self.risk._floor_to_step(0.027, 0.01, 0.01)
        self.assertAlmostEqual(result, 0.02)

    def test_volume_below_minimum_returns_zero(self):
        result = self.risk._floor_to_step(0.005, 0.01, 0.01)
        self.assertEqual(result, 0.0)

    def test_max_safe_volume_respects_risk_and_margin(self):
        with (
            patch.object(
                self.risk,
                "get_symbol_info",
                return_value=self.symbol_info,
            ),
            patch.object(
                self.risk,
                "calculate_loss_at_stop",
                side_effect=lambda symbol, direction, volume,
                entry_price, stop_loss: volume * 500,
            ),
            patch.object(
                self.risk,
                "calculate_margin_required",
                side_effect=lambda symbol, direction, volume,
                entry_price: volume * 1000,
            ),
        ):
            result = self.risk.calculate_max_safe_volume(
                symbol="EUR/USD",
                direction="BUY",
                entry_price=1.17000,
                stop_loss=1.16900,
                account_equity=5000,
                free_margin=4000,
            )

        self.assertTrue(result["safe_volume_available"])
        self.assertAlmostEqual(result["max_safe_volume"], 0.02)
        self.assertAlmostEqual(
            result["estimated_loss_at_safe_volume"], 10.00
        )
        self.assertLessEqual(
            result["estimated_loss_at_safe_volume"], 12.50
        )

    def test_minimum_lot_exceeding_risk_is_rejected(self):
        with (
            patch.object(
                self.risk,
                "get_symbol_info",
                return_value=self.symbol_info,
            ),
            patch.object(
                self.risk,
                "calculate_loss_at_stop",
                return_value=20.00,
            ),
            patch.object(
                self.risk,
                "calculate_margin_required",
                return_value=10.00,
            ),
        ):
            result = self.risk.calculate_max_safe_volume(
                symbol="EUR/USD",
                direction="BUY",
                entry_price=1.17000,
                stop_loss=1.16900,
                account_equity=5000,
                free_margin=4000,
            )

        self.assertFalse(result["safe_volume_available"])
        self.assertEqual(result["max_safe_volume"], 0.0)

    def test_minimum_lot_exceeding_margin_is_rejected(self):
        with (
            patch.object(
                self.risk,
                "get_symbol_info",
                return_value=self.symbol_info,
            ),
            patch.object(
                self.risk,
                "calculate_loss_at_stop",
                return_value=5.00,
            ),
            patch.object(
                self.risk,
                "calculate_margin_required",
                return_value=5000.00,
            ),
        ):
            result = self.risk.calculate_max_safe_volume(
                symbol="EUR/USD",
                direction="SELL",
                entry_price=1.17000,
                stop_loss=1.17100,
                account_equity=5000,
                free_margin=4000,
            )

        self.assertFalse(result["safe_volume_available"])
        self.assertEqual(result["max_safe_volume"], 0.0)

    def test_sell_direction_is_passed_to_loss_calculation(self):
        with (
            patch.object(
                self.risk,
                "get_symbol_info",
                return_value=self.symbol_info,
            ),
            patch.object(
                self.risk,
                "calculate_loss_at_stop",
                side_effect=lambda symbol, direction, volume,
                entry_price, stop_loss: volume * 500,
            ) as loss_mock,
            patch.object(
                self.risk,
                "calculate_margin_required",
                return_value=100.0,
            ),
        ):
            self.risk.calculate_max_safe_volume(
                symbol="EUR/USD",
                direction="SELL",
                entry_price=1.17000,
                stop_loss=1.17100,
                account_equity=5000,
                free_margin=4000,
            )

        self.assertTrue(
            all(call.kwargs["direction"] == "SELL"
                for call in loss_mock.call_args_list)
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)