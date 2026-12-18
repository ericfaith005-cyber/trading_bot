import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import MetaTrader5 as mt5

from mt5_order_ledger import MT5OrderLedger
from mt5_demo_execution import MT5DemoExecution


class TestMT5DemoExecution(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.ledger = MT5OrderLedger(
            os.path.join(self.temp_dir.name, "orders.sqlite3")
        )

        self.account = SimpleNamespace(
            login=12345678,
            server="MetaQuotes-Demo",
            trade_mode=mt5.ACCOUNT_TRADE_MODE_DEMO,
            trade_allowed=True,
            equity=5000.0,
            margin_free=4500.0,
        )

        self.request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": "EURUSD",
            "volume": 0.01,
            "type": mt5.ORDER_TYPE_BUY,
            "price": 1.07002,
            "sl": 1.06950,
            "tp": 1.07100,
            "deviation": 20,
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_FOK,
            "magic": 123456789012345678,
            "comment": "AID0123456789abcdef01234567",
        }

        self.risk = Mock()
        self.risk.max_spread_points = 50
        self.risk.calculate_loss_at_stop.return_value = 5.20
        self.risk.calculate_margin_required.return_value = 15.0

        self.account_checker = Mock(
            return_value=(True, self.account)
        )

        self.executor = MT5DemoExecution(
            ledger=self.ledger,
            risk_manager=self.risk,
            account_checker=self.account_checker,
        )

        self.authorization = self.ledger.authorize(
            self.request,
            str(self.account.login),
            self.account.server,
        )

        self.authorization_id = self.authorization["authorization_id"]

        self.terminal = SimpleNamespace(trade_allowed=True)
        self.info = SimpleNamespace(
    point=0.00001,
    digits=5,
    trade_mode=mt5.SYMBOL_TRADE_MODE_FULL,
    order_mode=49,
    volume_min=0.01,
    volume_max=100.0,
    volume_step=0.01,
    trade_stops_level=0,
    trade_freeze_level=0,
    spread=2,
)
        self.tick = SimpleNamespace(
            bid=1.07000,
            ask=1.07002,
        )

        self.patches = [
            patch("mt5_demo_execution.mt5.terminal_info",
                  return_value=self.terminal),
            patch("mt5_demo_execution.mt5.symbol_info",
                  return_value=self.info),
            patch("mt5_demo_execution.mt5.symbol_info_tick",
                  return_value=self.tick),
            patch("mt5_demo_execution.mt5.order_check",
                  return_value=SimpleNamespace(retcode=0)),
            patch("mt5_demo_execution.mt5.symbol_select",
                return_value=True,)
        ]

        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_successful_demo_submission_occurs_once(self):
        broker_result = SimpleNamespace(
            retcode=mt5.TRADE_RETCODE_DONE,
            comment="Done",
            order=111,
            deal=222,
            volume=0.01,
            price=1.07002,
        )

        with patch(
            "mt5_demo_execution.mt5.order_send",
            return_value=broker_result,
        ) as send:
            result = self.executor.execute_authorized(
                self.authorization_id
            )

        self.assertEqual(result["status"], "SUBMITTED")
        self.assertTrue(result["order_submitted"])
        send.assert_called_once_with(self.request)

        record = self.ledger.get(self.authorization_id)
        self.assertEqual(record["state"], "SUBMITTED")
        self.assertEqual(record["order_ticket"], "111")
        self.assertEqual(record["deal_ticket"], "222")

    def test_unknown_authorization_never_sends(self):
        with patch(
            "mt5_demo_execution.mt5.order_send"
        ) as send:
            result = self.executor.execute_authorized("missing-id")

        self.assertEqual(result["status"], "BLOCKED")
        send.assert_not_called()

    def test_already_consumed_authorization_never_sends(self):
        self.ledger.claim_submission(
            self.authorization_id,
            self.request,
            str(self.account.login),
            self.account.server,
        )

        with patch(
            "mt5_demo_execution.mt5.order_send"
        ) as send:
            result = self.executor.execute_authorized(
                self.authorization_id
            )

        self.assertEqual(result["status"], "BLOCKED")
        send.assert_not_called()

    def test_wrong_account_never_sends(self):
        self.account_checker.return_value = (
            False,
            "Wrong demo account",
        )

        with patch(
            "mt5_demo_execution.mt5.order_send"
        ) as send:
            result = self.executor.execute_authorized(
                self.authorization_id
            )

        self.assertEqual(result["status"], "BLOCKED")
        send.assert_not_called()

    def test_live_account_never_sends(self):
        self.account.trade_mode = mt5.ACCOUNT_TRADE_MODE_REAL

        with patch(
            "mt5_demo_execution.mt5.order_send"
        ) as send:
            result = self.executor.execute_authorized(
                self.authorization_id
            )

        self.assertEqual(result["status"], "BLOCKED")
        send.assert_not_called()

    def test_changed_quote_never_sends(self):
        self.tick.ask = 1.07100

        with patch(
            "mt5_demo_execution.mt5.order_send"
        ) as send:
            result = self.executor.execute_authorized(
                self.authorization_id
            )

        self.assertEqual(result["status"], "BLOCKED")
        send.assert_not_called()

    def test_failed_order_check_never_sends(self):
        with patch(
            "mt5_demo_execution.mt5.order_check",
            return_value=SimpleNamespace(retcode=10013),
        ), patch(
            "mt5_demo_execution.mt5.order_send"
        ) as send:
            result = self.executor.execute_authorized(
                self.authorization_id
            )

        self.assertEqual(result["status"], "BLOCKED")
        send.assert_not_called()

    def test_none_response_becomes_unknown_without_retry(self):
        with patch(
            "mt5_demo_execution.mt5.order_send",
            return_value=None,
        ) as send:
            result = self.executor.execute_authorized(
                self.authorization_id
            )

        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(result["order_submitted"], "UNCERTAIN")
        send.assert_called_once()

        record = self.ledger.get(self.authorization_id)
        self.assertEqual(record["state"], "UNKNOWN")

    def test_order_send_exception_becomes_unknown_without_retry(self):
        with patch(
            "mt5_demo_execution.mt5.order_send",
            side_effect=RuntimeError("Simulated connection loss"),
        ) as send:
            result = self.executor.execute_authorized(
                self.authorization_id
            )

        self.assertEqual(result["status"], "UNKNOWN")
        send.assert_called_once()

        record = self.ledger.get(self.authorization_id)
        self.assertEqual(record["state"], "UNKNOWN")

    def test_partial_fill_is_recorded(self):
        broker_result = SimpleNamespace(
            retcode=mt5.TRADE_RETCODE_DONE_PARTIAL,
            comment="Partial",
            order=333,
            deal=444,
            volume=0.005,
            price=1.07002,
        )

        with patch(
            "mt5_demo_execution.mt5.order_send",
            return_value=broker_result,
        ) as send:
            result = self.executor.execute_authorized(
                self.authorization_id
            )

        self.assertEqual(result["status"], "PARTIAL")
        send.assert_called_once()

        record = self.ledger.get(self.authorization_id)
        self.assertEqual(record["state"], "PARTIAL")

    def test_placed_order_is_not_reported_as_filled(self):
        broker_result = SimpleNamespace(
            retcode=mt5.TRADE_RETCODE_PLACED,
            comment="Placed",
            order=555,
            deal=0,
            volume=0.01,
            price=1.07002,
        )

        with patch(
            "mt5_demo_execution.mt5.order_send",
            return_value=broker_result,
        ):
            result = self.executor.execute_authorized(
                self.authorization_id
            )

        self.assertEqual(result["status"], "PLACED")
        self.assertTrue(result["order_submitted"])

    def test_rejected_order_is_recorded(self):
        broker_result = SimpleNamespace(
            retcode=mt5.TRADE_RETCODE_REJECT,
            comment="Rejected",
            order=0,
            deal=0,
            volume=0.0,
            price=0.0,
        )

        with patch(
            "mt5_demo_execution.mt5.order_send",
            return_value=broker_result,
        ):
            result = self.executor.execute_authorized(
                self.authorization_id
            )

        self.assertEqual(result["status"], "REJECTED")

    def test_unknown_retcode_is_not_retried(self):
        broker_result = SimpleNamespace(
            retcode=987654,
            comment="Unmapped response",
            order=0,
            deal=0,
            volume=0.0,
            price=0.0,
        )

        with patch(
            "mt5_demo_execution.mt5.order_send",
            return_value=broker_result,
        ) as send:
            result = self.executor.execute_authorized(
                self.authorization_id
            )

        self.assertEqual(result["status"], "UNKNOWN")
        send.assert_called_once()

    def test_insufficient_margin_blocks_submission(self):
        self.risk.calculate_margin_required.return_value = 99999.0

        with patch(
            "mt5_demo_execution.mt5.order_send"
        ) as send:
            result = self.executor.execute_authorized(
                self.authorization_id
            )

        self.assertEqual(result["status"], "BLOCKED")
        send.assert_not_called()

    def test_none_response_with_ledger_failure_never_retries(self):
        with patch(
            "mt5_demo_execution.mt5.order_send",
            return_value=None,
        ) as send, patch.object(
            self.ledger,
            "update_state",
            side_effect=RuntimeError("Simulated ledger failure"),
        ):
            result = self.executor.execute_authorized(
                self.authorization_id
            )

            self.assertEqual(result["status"], "UNKNOWN")
            self.assertEqual(result["order_submitted"], "UNCERTAIN")
            self.assertFalse(result["ledger_saved"])
            send.assert_called_once()

            second_result = self.executor.execute_authorized(
                self.authorization_id
            )

            self.assertEqual(second_result["status"], "BLOCKED")
            send.assert_called_once()

    def test_order_send_exception_with_ledger_failure_never_retries(self):
        with patch(
            "mt5_demo_execution.mt5.order_send",
            side_effect=RuntimeError("Simulated connection loss"),
        ) as send, patch.object(
            self.ledger,
            "update_state",
            side_effect=RuntimeError("Simulated ledger failure"),
        ):
            result = self.executor.execute_authorized(
                self.authorization_id
            )

            self.assertEqual(result["status"], "UNKNOWN")
            self.assertEqual(result["order_submitted"], "UNCERTAIN")
            self.assertFalse(result["ledger_saved"])
            send.assert_called_once()

            second_result = self.executor.execute_authorized(
                self.authorization_id
            )

            self.assertEqual(second_result["status"], "BLOCKED")
            send.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)