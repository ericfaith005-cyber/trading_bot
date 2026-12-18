import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import MetaTrader5 as mt5

from mt5_demo_executor import MT5DemoExecutor
from mt5_order_ledger import MT5OrderLedger


class TestMT5ExecutionSafety(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.ledger = MT5OrderLedger(
            os.path.join(self.temp_dir.name, "orders.sqlite3")
        )
        self.executor = MT5DemoExecutor(
            bot_state=object(),
            order_ledger=self.ledger,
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
            "comment": "AI-Demo-Preflight",
        }

        self.login = "12345678"
        self.server = "MetaQuotes-Demo"

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_ledger_authorization_starts_authorized(self):
        auth = self.ledger.authorize(
            self.request, self.login, self.server
        )

        record = self.ledger.get(auth["authorization_id"])

        self.assertEqual(record["state"], "AUTHORIZED")
        self.assertEqual(record["request"], self.request)

    def test_authorization_can_only_be_claimed_once(self):
        auth = self.ledger.authorize(
            self.request, self.login, self.server
        )

        first = self.ledger.claim_submission(
            auth["authorization_id"],
            self.request,
            self.login,
            self.server,
        )

        second = self.ledger.claim_submission(
            auth["authorization_id"],
            self.request,
            self.login,
            self.server,
        )

        self.assertTrue(first[0])
        self.assertFalse(second[0])

    def test_changed_request_is_rejected(self):
        auth = self.ledger.authorize(
            self.request, self.login, self.server
        )

        changed = dict(self.request)
        changed["volume"] = 0.02

        claimed, reason = self.ledger.claim_submission(
            auth["authorization_id"],
            changed,
            self.login,
            self.server,
        )

        self.assertFalse(claimed)
        self.assertIn("fingerprint", reason.lower())

    def test_wrong_account_is_rejected(self):
        auth = self.ledger.authorize(
            self.request, self.login, self.server
        )

        claimed, reason = self.ledger.claim_submission(
            auth["authorization_id"],
            self.request,
            "99999999",
            self.server,
        )

        self.assertFalse(claimed)
        self.assertIn("login", reason.lower())

    def test_wrong_server_is_rejected(self):
        auth = self.ledger.authorize(
            self.request, self.login, self.server
        )

        claimed, reason = self.ledger.claim_submission(
            auth["authorization_id"],
            self.request,
            self.login,
            "Wrong-Server",
        )

        self.assertFalse(claimed)
        self.assertIn("server", reason.lower())
    @patch.dict(os.environ, {
        "MT5_DEMO_ALLOWED_LOGIN": "12345678",
        "MT5_DEMO_ALLOWED_SERVER": "MetaQuotes-Demo",
    })
    def test_authorization_rejects_disallowed_account(self):
        auth = self.ledger.authorize(
            self.request, self.login, self.server
        )

        preflight_result = {
            "status": "PREFLIGHT_PASSED",
            "preflight": {
                "request": self.request,
            },
        }

        with patch.object(
            self.executor,
            "_ensure_connected",
            return_value=True,
        ), patch.object(
            self.executor,
            "_account_is_allowed",
            return_value=(False, "Wrong demo account"),
        ), patch.object(
            self.ledger,
            "authorize",
        ) as ledger_authorize:

            result = self.executor.authorize_preflight(
                preflight_result,
                f"APPROVE DEMO ORDER {self.ledger.fingerprint(self.request)[:12]}",
            )

        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("Wrong demo account", result["reason"])
        ledger_authorize.assert_not_called()
        self.assertEqual(
            self.ledger.get(auth["authorization_id"])["state"],
            "AUTHORIZED",
        )

    def test_unknown_state_remains_unresolved(self):
        auth = self.ledger.authorize(
            self.request, self.login, self.server
        )

        claimed, _ = self.ledger.claim_submission(
            auth["authorization_id"],
            self.request,
            self.login,
            self.server,
        )
        self.assertTrue(claimed)

        updated = self.ledger.update_state(
            auth["authorization_id"],
            "UNKNOWN",
            error="Simulated uncertain broker response",
        )

        self.assertTrue(updated)

        record = self.ledger.get(auth["authorization_id"])
        self.assertEqual(record["state"], "UNKNOWN")

        unresolved_ids = {
            item["authorization_id"]
            for item in self.ledger.list_unresolved()
        }
        self.assertIn(auth["authorization_id"], unresolved_ids)


if __name__ == "__main__":
    unittest.main(verbosity=2)