import os
import tempfile
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import MetaTrader5 as mt5

from mt5_order_ledger import MT5OrderLedger
from mt5_demo_reconciliation import MT5DemoReconciliation


class TestMT5DemoReconciliation(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.ledger = MT5OrderLedger(
            os.path.join(self.temp_dir.name, "orders.sqlite3")
        )

        self.account = SimpleNamespace(
            login=12345678,
            server="MetaQuotes-Demo",
            trade_mode=mt5.ACCOUNT_TRADE_MODE_DEMO,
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

        self.authorization = self.ledger.authorize(
            self.request,
            str(self.account.login),
            self.account.server,
        )
        self.authorization_id = self.authorization["authorization_id"]

        # Move the record into a state eligible for reconciliation.
        claimed, reason = self.ledger.claim_submission(
            self.authorization_id,
            self.request,
            str(self.account.login),
            self.account.server,
        )
        self.assertTrue(claimed, reason)

        self.reconciler = MT5DemoReconciliation(self.ledger)

        self.created_at = self.ledger.get(
            self.authorization_id
        )["created_at"]

        self.timestamp = int(self.created_at) + 2

        self.history_order = SimpleNamespace(
            ticket=111,
            magic=self.request["magic"],
            symbol="EURUSD",
            type=mt5.ORDER_TYPE_BUY,
            time_setup=self.timestamp,
            time_setup_msc=self.timestamp * 1000,
            volume_initial=0.01,
            volume_current=0.0,
            state=mt5.ORDER_STATE_FILLED,
        )

        self.deal = SimpleNamespace(
            ticket=222,
            order=111,
            magic=self.request["magic"],
            symbol="EURUSD",
            type=mt5.DEAL_TYPE_BUY,
            time=self.timestamp,
            time_msc=self.timestamp * 1000,
            volume=0.01,
            price=1.07002,
            position_id=333,
        )

        self.active_order = SimpleNamespace(
            ticket=444,
            magic=self.request["magic"],
            symbol="EURUSD",
            type=mt5.ORDER_TYPE_BUY,
            time_setup=self.timestamp,
            time_setup_msc=self.timestamp * 1000,
            volume_initial=0.01,
            volume_current=0.01,
            state=mt5.ORDER_STATE_PLACED,
        )

        self.patches = [
            patch(
                "mt5_demo_reconciliation.mt5.account_info",
                return_value=self.account,
            ),
            patch(
                "mt5_demo_reconciliation.mt5.orders_get",
                return_value=(),
            ),
            patch(
                "mt5_demo_reconciliation.mt5.history_orders_get",
                return_value=(),
            ),
            patch(
                "mt5_demo_reconciliation.mt5.history_deals_get",
                return_value=(),
            ),
            patch(
                "mt5_demo_reconciliation.mt5.last_error",
                return_value=(1, "No error"),
            ),
        ]

        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_matching_deal_reconciles_filled_order(self):
        with patch(
            "mt5_demo_reconciliation.mt5.history_orders_get",
            return_value=(self.history_order,),
        ), patch(
            "mt5_demo_reconciliation.mt5.history_deals_get",
            return_value=(self.deal,),
        ):
            result = self.reconciler.reconcile(
                self.authorization_id
            )

        self.assertEqual(result["status"], "RECONCILED")
        self.assertEqual(result["evidence"]["filled_volume"], 0.01)
        self.assertEqual(result["evidence"]["position_id"], 333)

        record = self.ledger.get(self.authorization_id)
        self.assertEqual(record["state"], "RECONCILED")
        self.assertEqual(record["order_ticket"], "111")

    def test_active_order_remains_placed_not_filled(self):
        with patch(
            "mt5_demo_reconciliation.mt5.orders_get",
            return_value=(self.active_order,),
        ):
            result = self.reconciler.reconcile(
                self.authorization_id
            )

        self.assertEqual(result["status"], "PLACED")
        self.assertIn("not confirmed filled", result["message"])

        record = self.ledger.get(self.authorization_id)
        self.assertEqual(record["state"], "PLACED")

    def test_no_match_remains_unknown(self):
        result = self.reconciler.reconcile(
            self.authorization_id
        )

        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(
            self.ledger.get(self.authorization_id)["state"],
            "UNKNOWN",
        )

    def test_wrong_account_remains_unknown(self):
        wrong_account = SimpleNamespace(
            login=99999999,
            server="MetaQuotes-Demo",
            trade_mode=mt5.ACCOUNT_TRADE_MODE_DEMO,
        )

        with patch(
            "mt5_demo_reconciliation.mt5.account_info",
            return_value=wrong_account,
        ):
            result = self.reconciler.reconcile(
                self.authorization_id
            )

        self.assertEqual(result["status"], "UNKNOWN")

    def test_live_account_remains_unknown(self):
        live_account = SimpleNamespace(
            login=self.account.login,
            server=self.account.server,
            trade_mode=mt5.ACCOUNT_TRADE_MODE_REAL,
        )

        with patch(
            "mt5_demo_reconciliation.mt5.account_info",
            return_value=live_account,
        ):
            result = self.reconciler.reconcile(
                self.authorization_id
            )

        self.assertEqual(result["status"], "UNKNOWN")

    def test_history_query_failure_remains_unknown(self):
        with patch(
            "mt5_demo_reconciliation.mt5.history_deals_get",
            return_value=None,
        ):
            result = self.reconciler.reconcile(
                self.authorization_id
            )

        self.assertEqual(result["status"], "UNKNOWN")

    def test_multiple_deal_groups_remain_unknown(self):
        second_deal = SimpleNamespace(
            ticket=223,
            order=112,
            magic=self.request["magic"],
            symbol="EURUSD",
            type=mt5.DEAL_TYPE_BUY,
            time=self.timestamp,
            time_msc=self.timestamp * 1000,
            volume=0.01,
            price=1.07002,
            position_id=334,
        )

        second_order = SimpleNamespace(
            ticket=112,
            magic=self.request["magic"],
            symbol="EURUSD",
            type=mt5.ORDER_TYPE_BUY,
            time_setup=self.timestamp,
            time_setup_msc=self.timestamp * 1000,
            volume_initial=0.01,
            volume_current=0.0,
            state=mt5.ORDER_STATE_FILLED,
        )

        with patch(
            "mt5_demo_reconciliation.mt5.history_orders_get",
            return_value=(self.history_order, second_order),
        ), patch(
            "mt5_demo_reconciliation.mt5.history_deals_get",
            return_value=(self.deal, second_deal),
        ):
            result = self.reconciler.reconcile(
                self.authorization_id
            )

        self.assertEqual(result["status"], "UNKNOWN")

    def test_reconciliation_never_sends_or_modifies_orders(self):
        with patch(
            "mt5_demo_reconciliation.mt5.order_send"
        ) as send, patch(
            "mt5_demo_reconciliation.mt5.order_check"
        ) as check:
            self.reconciler.reconcile(self.authorization_id)

        send.assert_not_called()
        check.assert_not_called()

    def test_authorized_record_is_not_reconciled(self):
        other = self.ledger.authorize(
            self.request,
            str(self.account.login),
            self.account.server,
        )

        result = self.reconciler.reconcile(
            other["authorization_id"]
        )

        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(
            self.ledger.get(other["authorization_id"])["state"],
            "AUTHORIZED",
        )


if __name__ == "__main__":
    unittest.main()