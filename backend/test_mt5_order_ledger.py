import tempfile
import unittest
from pathlib import Path

from mt5_order_ledger import MT5OrderLedger


class TestMT5OrderLedger(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "orders.sqlite3"
        self.ledger = MT5OrderLedger(self.db_path)

        self.request = {
            "action": 1,
            "symbol": "EURUSD",
            "volume": 0.01,
            "type": 0,
            "price": 1.07002,
            "sl": 1.06950,
            "tp": 1.07100,
            "deviation": 20,
            "type_time": 0,
            "type_filling": 1,
            "comment": "AI-Demo-Preflight",
        }

    def tearDown(self):
        self.temp_dir.cleanup()

    def authorize(self):
        return self.ledger.authorize(
            self.request,
            account_login="12345678",
            account_server="MetaQuotes-Demo",
        )

    def claim(self, authorization):
        return self.ledger.claim_submission(
            authorization["authorization_id"],
            self.request,
            account_login="12345678",
            account_server="MetaQuotes-Demo",
        )

    def test_authorization_created(self):
        result = self.authorize()

        self.assertEqual(result["state"], "AUTHORIZED")
        self.assertTrue(result["authorization_id"])
        self.assertEqual(len(result["request_hash"]), 64)

    def test_request_fingerprint_is_deterministic(self):
        first = self.ledger.fingerprint(self.request)
        second = self.ledger.fingerprint(dict(self.request))

        self.assertEqual(first, second)

    def test_changed_request_is_rejected(self):
        authorization = self.authorize()

        changed = dict(self.request)
        changed["volume"] = 0.02

        allowed, reason = self.ledger.claim_submission(
            authorization["authorization_id"],
            changed,
            "12345678",
            "MetaQuotes-Demo",
        )

        self.assertFalse(allowed)
        self.assertIn("fingerprint", reason.lower())

    def test_wrong_account_is_rejected(self):
        authorization = self.authorize()

        allowed, reason = self.ledger.claim_submission(
            authorization["authorization_id"],
            self.request,
            "99999999",
            "MetaQuotes-Demo",
        )

        self.assertFalse(allowed)
        self.assertIn("login", reason.lower())

    def test_wrong_server_is_rejected(self):
        authorization = self.authorize()

        allowed, reason = self.ledger.claim_submission(
            authorization["authorization_id"],
            self.request,
            "12345678",
            "Different-Server",
        )

        self.assertFalse(allowed)
        self.assertIn("server", reason.lower())

    def test_authorization_can_only_be_consumed_once(self):
        authorization = self.authorize()

        first, _ = self.claim(authorization)
        second, reason = self.claim(authorization)

        self.assertTrue(first)
        self.assertFalse(second)
        self.assertIn("already consumed", reason.lower())

    def test_unknown_order_cannot_be_reauthorized(self):
        authorization = self.authorize()

        allowed, _ = self.claim(authorization)
        self.assertTrue(allowed)

        updated = self.ledger.update_state(
            authorization["authorization_id"],
            "UNKNOWN",
            error="Simulated uncertain broker response",
        )

        self.assertTrue(updated)

        retry, reason = self.claim(authorization)

        self.assertFalse(retry)
        self.assertIn("already consumed", reason.lower())

    def test_submission_state_survives_reopening(self):
        authorization = self.authorize()
        self.assertTrue(self.claim(authorization)[0])

        self.ledger.update_state(
            authorization["authorization_id"],
            "SUBMITTED",
            order_ticket=456789,
        )

        reopened = MT5OrderLedger(self.db_path)
        record = reopened.get(authorization["authorization_id"])

        self.assertEqual(record["state"], "SUBMITTED")
        self.assertEqual(record["order_ticket"], "456789")

    def test_unused_authorization_can_be_cancelled(self):
        authorization = self.authorize()

        cancelled, message = self.ledger.cancel_authorization(
            authorization["authorization_id"],
            "Final execution checks did not pass.",
        )

        self.assertTrue(cancelled, message)

        record = self.ledger.get(authorization["authorization_id"])
        self.assertEqual(record["state"], "CANCELLED")
        self.assertEqual(
            record["last_error"],
            "Final execution checks did not pass.",
        )
        self.assertEqual(self.ledger.list_unresolved(), [])

    def test_cancelled_authorization_cannot_be_submitted(self):
        authorization = self.authorize()

        cancelled, _ = self.ledger.cancel_authorization(
            authorization["authorization_id"],
            "User cancelled.",
        )
        self.assertTrue(cancelled)

        allowed, reason = self.claim(authorization)

        self.assertFalse(allowed)
        self.assertIn("already consumed", reason.lower())

    def test_submitting_authorization_cannot_be_cancelled(self):
        authorization = self.authorize()
        self.assertTrue(self.claim(authorization)[0])

        cancelled, reason = self.ledger.cancel_authorization(
            authorization["authorization_id"],
            "Attempted late cancellation.",
        )

        self.assertFalse(cancelled)
        self.assertIn("SUBMITTING", reason)

        record = self.ledger.get(authorization["authorization_id"])
        self.assertEqual(record["state"], "SUBMITTING")

    def test_unresolved_orders_are_listed(self):
        authorization = self.authorize()
        self.assertTrue(self.claim(authorization)[0])

        self.ledger.update_state(
            authorization["authorization_id"],
            "UNKNOWN",
        )

        unresolved = self.ledger.list_unresolved()

        self.assertEqual(len(unresolved), 1)
        self.assertEqual(unresolved[0]["state"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main(verbosity=2)