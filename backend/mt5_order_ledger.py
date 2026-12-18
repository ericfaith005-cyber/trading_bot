from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
import uuid


class MT5OrderLedger:
    """
    Persistent, demo-order authorization and duplicate-submission protection.

    This module does not connect to MT5 or submit orders.
    """

    ACTIVE_STATES = (
        "AUTHORIZED",
        "SUBMITTING",
        "SUBMITTED",
        "UNKNOWN",
        "PARTIAL",
        "PLACED",
    )

    def __init__(self, path=None):
        if path is None:
            data_root = Path(
                os.getenv("LOCALAPPDATA", str(Path.home()))
            ) / "AITradingBot"
            data_root.mkdir(parents=True, exist_ok=True)
            path = data_root / "mt5_demo_orders.sqlite3"

        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(
            self.path,
            timeout=10,
            isolation_level=None,
        )
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA synchronous = FULL")
            yield connection
        except Exception:
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self):
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS demo_orders (
                    authorization_id TEXT PRIMARY KEY,
                    request_hash TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    account_login TEXT NOT NULL,
                    account_server TEXT NOT NULL,
                    state TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    order_ticket TEXT,
                    deal_ticket TEXT,
                    position_ticket TEXT,
                    result_json TEXT,
                    last_error TEXT
                )
            """)

            connection.execute("""
                CREATE INDEX IF NOT EXISTS
                idx_demo_orders_state
                ON demo_orders(state)
            """)

    @staticmethod
    def canonical_request(request):
        if not isinstance(request, dict) or not request:
            raise ValueError("A non-empty MT5 request is required.")

        return json.dumps(
            request,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )

    @classmethod
    def fingerprint(cls, request):
        canonical = cls.canonical_request(request)
        return hashlib.sha256(
            canonical.encode("utf-8")
        ).hexdigest()

    def authorize(self, request, account_login, account_server):
        """
        Create a unique authorization record.

        Repeated requests cannot reuse an existing authorization.
        """
        if not str(account_login).strip():
            raise ValueError("Account login is required.")

        if not str(account_server).strip():
            raise ValueError("Account server is required.")

        canonical = self.canonical_request(request)
        request_hash = hashlib.sha256(
            canonical.encode("utf-8")
        ).hexdigest()

        authorization_id = str(uuid.uuid4())
        now = time.time()

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")

            connection.execute("""
                INSERT INTO demo_orders (
                    authorization_id,
                    request_hash,
                    request_json,
                    account_login,
                    account_server,
                    state,
                    created_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, 'AUTHORIZED', ?, ?)
            """, (
                authorization_id,
                request_hash,
                canonical,
                str(account_login),
                str(account_server),
                now,
                now,
            ))

            connection.commit()

        return {
            "authorization_id": authorization_id,
            "request_hash": request_hash,
            "state": "AUTHORIZED",
        }

    def claim_submission(
        self,
        authorization_id,
        request,
        account_login,
        account_server,
    ):
        """
        Atomically consume an authorization exactly once.

        Only the AUTHORIZED state can transition to SUBMITTING.
        """
        canonical = self.canonical_request(request)
        request_hash = hashlib.sha256(
            canonical.encode("utf-8")
        ).hexdigest()

        now = time.time()

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute("""
                SELECT *
                FROM demo_orders
                WHERE authorization_id = ?
            """, (str(authorization_id),)).fetchone()

            if row is None:
                connection.rollback()
                return False, "Authorization not found."

            if row["state"] != "AUTHORIZED":
                connection.rollback()
                return False, (
                    "Authorization already consumed or blocked. "
                    f"Current state: {row['state']}"
                )

            if row["request_hash"] != request_hash:
                connection.rollback()
                return False, "Approved request fingerprint mismatch."

            if row["request_json"] != canonical:
                connection.rollback()
                return False, "Approved request does not match exactly."

            if row["account_login"] != str(account_login):
                connection.rollback()
                return False, "Approved account login mismatch."

            if row["account_server"] != str(account_server):
                connection.rollback()
                return False, "Approved account server mismatch."

            connection.execute("""
                UPDATE demo_orders
                SET state = 'SUBMITTING',
                    updated_at = ?
                WHERE authorization_id = ?
                  AND state = 'AUTHORIZED'
            """, (now, str(authorization_id)))

            connection.commit()

        return True, "Submission authorization consumed."

    def cancel_authorization(self, authorization_id, reason):
        """
        Cancel an unused authorization.

        Cancellation is permitted only while state is AUTHORIZED.
        Once submission begins, cancellation is permanently blocked.
        """
        reason = str(reason).strip()
        if not reason:
            return False, "A cancellation reason is required."

        now = time.time()
        result_json = json.dumps(
            {"cancellation_reason": reason},
            sort_keys=True,
            allow_nan=False,
        )

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute("""
                SELECT state
                FROM demo_orders
                WHERE authorization_id = ?
            """, (str(authorization_id),)).fetchone()

            if row is None:
                connection.rollback()
                return False, "Authorization not found."

            if row["state"] != "AUTHORIZED":
                connection.rollback()
                return False, (
                    "Only unused AUTHORIZED records can be cancelled. "
                    f"Current state: {row['state']}"
                )

            cursor = connection.execute("""
                UPDATE demo_orders
                SET state = 'CANCELLED',
                    updated_at = ?,
                    result_json = ?,
                    last_error = ?
                WHERE authorization_id = ?
                  AND state = 'AUTHORIZED'
            """, (
                now,
                result_json,
                reason,
                str(authorization_id),
            ))

            if cursor.rowcount != 1:
                connection.rollback()
                return False, "Authorization could not be cancelled safely."

            connection.commit()

        return True, "Unused authorization cancelled."

    def update_state(
        self,
        authorization_id,
        state,
        order_ticket=None,
        deal_ticket=None,
        position_ticket=None,
        result=None,
        error=None,
    ):
        allowed_states = {
            "SUBMITTED",
            "UNKNOWN",
            "PARTIAL",
            "PLACED",
            "REJECTED",
            "RECONCILED",
        }

        if state not in allowed_states:
            raise ValueError("Unsupported order state.")

        result_json = None
        if result is not None:
            result_json = json.dumps(
                result,
                sort_keys=True,
                allow_nan=False,
                default=str,
            )

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute("""
                SELECT state
                FROM demo_orders
                WHERE authorization_id = ?
            """, (str(authorization_id),)).fetchone()

            if row is None:
                connection.rollback()
                return False

            if row["state"] not in {
                "SUBMITTING",
                "SUBMITTED",
                "UNKNOWN",
                "PARTIAL",
                "PLACED",
            }:
                connection.rollback()
                return False

            connection.execute("""
                UPDATE demo_orders
                SET state = ?,
                    updated_at = ?,
                    order_ticket = COALESCE(?, order_ticket),
                    deal_ticket = COALESCE(?, deal_ticket),
                    position_ticket = COALESCE(?, position_ticket),
                    result_json = COALESCE(?, result_json),
                    last_error = ?
                WHERE authorization_id = ?
            """, (
                state,
                time.time(),
                str(order_ticket) if order_ticket is not None else None,
                str(deal_ticket) if deal_ticket is not None else None,
                str(position_ticket) if position_ticket is not None else None,
                result_json,
                str(error) if error is not None else None,
                str(authorization_id),
            ))

            connection.commit()

        return True

    def get(self, authorization_id):
        with self._connect() as connection:
            row = connection.execute("""
                SELECT *
                FROM demo_orders
                WHERE authorization_id = ?
            """, (str(authorization_id),)).fetchone()

        if row is None:
            return None

        record = dict(row)

        try:
            record["request"] = json.loads(record["request_json"])
        except (TypeError, ValueError):
            return None

        return record

    def list_unresolved(self):
        placeholders = ",".join(
            "?" for _ in self.ACTIVE_STATES
        )

        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT *
                FROM demo_orders
                WHERE state IN ({placeholders})
                ORDER BY created_at ASC
                """,
                self.ACTIVE_STATES,
            ).fetchall()

        return [dict(row) for row in rows]

    def list_monitorable(self):
        """Return demo orders that may need position monitoring."""
        states = (
            "SUBMITTING",
            "SUBMITTED",
            "UNKNOWN",
            "PARTIAL",
            "PLACED",
            "RECONCILED",
        )
        placeholders = ",".join("?" for _ in states)

        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT *
                FROM demo_orders
                WHERE state IN ({placeholders})
                ORDER BY created_at ASC
                """,
                states,
            ).fetchall()

        records = []
        for row in rows:
            record = dict(row)
            try:
                record["request"] = json.loads(
                    record["request_json"]
                )
            except (TypeError, ValueError):
                record["request"] = None
            records.append(record)

        return records