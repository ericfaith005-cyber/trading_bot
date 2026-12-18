"""Read-only reconciliation of supervised MT5 demo orders.

This module never submits, modifies, or closes trades.
"""

from datetime import datetime, timedelta, timezone

import MetaTrader5 as mt5


class MT5DemoReconciliation:
    DEMO_TRADE_MODE = mt5.ACCOUNT_TRADE_MODE_DEMO

    def __init__(self, ledger):
        self.ledger = ledger

    @staticmethod
    def _value(item, name, default=None):
        return getattr(item, name, default)

    @staticmethod
    def _number(value):
        try:
            result = float(value)
            if result != result or result in (float("inf"), float("-inf")):
                return None
            return result
        except (TypeError, ValueError, OverflowError):
            return None

    @staticmethod
    def _timestamp(item, seconds_field, milliseconds_field):
        milliseconds = getattr(item, milliseconds_field, None)
        if milliseconds is not None:
            try:
                return float(milliseconds) / 1000.0
            except (TypeError, ValueError):
                return None

        seconds = getattr(item, seconds_field, None)
        try:
            return float(seconds) if seconds is not None else None
        except (TypeError, ValueError):
            return None

    def _matches_common(self, item, request, created_at, magic,
                        type_field, time_field, time_msc_field):
        if self._value(item, "magic") != magic:
            return False

        if self._value(item, "symbol") != request["symbol"]:
            return False

        if self._value(item, type_field) != request["type"]:
            return False

        timestamp = self._timestamp(
            item, time_field, time_msc_field
        )
        if timestamp is None:
            return False

        if timestamp < created_at - 60:
            return False

        if timestamp > datetime.now(timezone.utc).timestamp() + 60:
            return False

        return True

    def reconcile(self, authorization_id):
        record = self.ledger.get(authorization_id)

        if record is None:
            return {
                "status": "BLOCKED",
                "message": "Authorization record was not found.",
            }

        current_state = record["state"]
        if current_state not in {
            "SUBMITTING", "SUBMITTED", "UNKNOWN", "PARTIAL", "PLACED"
        }:
            return {
                "status": "BLOCKED",
                "message": (
                    "This ledger state is not eligible for reconciliation: "
                    + str(current_state)
                ),
            }

        request = record.get("request")
        if not isinstance(request, dict):
            return self._unknown(
                authorization_id, "Stored order request is invalid."
            )

        try:
            magic = int(request["magic"])
            requested_volume = self._number(request["volume"])
            order_type = int(request["type"])
            created_at = float(record["created_at"])
            account_login = str(record["account_login"])
            account_server = str(record["account_server"])
        except (KeyError, TypeError, ValueError, OverflowError):
            return self._unknown(
                authorization_id,
                "Required account or correlation fields are missing."
            )

        if magic <= 0 or requested_volume is None or requested_volume <= 0:
            return self._unknown(
                authorization_id,
                "Invalid magic number or requested volume."
            )

        account = mt5.account_info()
        if account is None:
            return self._unknown(
                authorization_id, "MT5 account information is unavailable."
            )

        if (
            str(account.login) != account_login
            or str(account.server) != account_server
            or self._value(account, "trade_mode") != self.DEMO_TRADE_MODE
        ):
            return self._unknown(
                authorization_id,
                "Connected account does not match the recorded demo account."
            )

        start = datetime.fromtimestamp(
            created_at - 60, tz=timezone.utc
        )
        end = datetime.now(timezone.utc) + timedelta(seconds=60)

        try:
            active_orders = mt5.orders_get(symbol=request["symbol"])
            history_orders = mt5.history_orders_get(start, end)
            history_deals = mt5.history_deals_get(start, end)
        except Exception as exc:
            return self._unknown(
                authorization_id,
                f"MT5 history query raised {type(exc).__name__}."
            )

        if (
            active_orders is None
            or history_orders is None
            or history_deals is None
        ):
            return self._unknown(
                authorization_id,
                f"An MT5 query failed. Last error: {mt5.last_error()}"
            )

        matching_active = [
            item for item in active_orders
            if self._matches_common(
                item, request, created_at, magic,
                "type", "time_setup", "time_setup_msc"
            )
            and abs(
                (self._number(self._value(item, "volume_initial")) or -1)
                - requested_volume
            ) < 1e-8
        ]

        matching_history = [
            item for item in history_orders
            if self._matches_common(
                item, request, created_at, magic,
                "type", "time_setup", "time_setup_msc"
            )
            and abs(
                (self._number(self._value(item, "volume_initial")) or -1)
                - requested_volume
            ) < 1e-8
        ]

        # Map the approved order direction to the MT5 deal direction.
        if order_type == mt5.ORDER_TYPE_BUY:
            expected_deal_type = mt5.DEAL_TYPE_BUY
        elif order_type == mt5.ORDER_TYPE_SELL:
            expected_deal_type = mt5.DEAL_TYPE_SELL
        else:
            return self._unknown(
                authorization_id,
                "Unsupported order direction in stored request."
            )

        matching_deals = []
        for item in history_deals:
            timestamp = self._timestamp(
                item, "time", "time_msc"
            )
            volume = self._number(
                self._value(item, "volume")
            )

            if (
                self._value(item, "magic") != magic
                or self._value(item, "symbol") != request["symbol"]
                or self._value(item, "type") != expected_deal_type
                or timestamp is None
                or timestamp < created_at - 60
                or timestamp > datetime.now(timezone.utc).timestamp() + 60
                or volume is None
                or volume <= 0
            ):
                continue

            matching_deals.append(item)

        # Group deals by their originating order ticket.
        deal_groups = {}
        for deal in matching_deals:
            order_id = self._value(deal, "order")
            if order_id is None:
                continue
            deal_groups.setdefault(str(order_id), []).append(deal)

        # A deal group is accepted only when exactly one matching
        # historical order exists for its originating ticket.
        history_by_ticket = {}
        for order in matching_history:
            ticket = self._value(order, "ticket")
            if ticket is not None:
                history_by_ticket.setdefault(
                    str(ticket), []
                ).append(order)

        saved_ticket = record.get("order_ticket")
        if saved_ticket:
            saved_ticket = str(saved_ticket)
            deal_groups = {
                key: value
                for key, value in deal_groups.items()
                if key == saved_ticket
            }

        verified_deal_groups = {}
        for order_id, deals in deal_groups.items():
            matching_orders = history_by_ticket.get(order_id, [])
            if len(matching_orders) != 1:
                continue
            verified_deal_groups[order_id] = deals

        deal_groups = verified_deal_groups

        if saved_ticket:
            matching_history = [
                item for item in matching_history
                if str(self._value(item, "ticket")) == saved_ticket
            ]
            matching_active = [
                item for item in matching_active
                if str(self._value(item, "ticket")) == saved_ticket
            ]

        if len(deal_groups) > 1:
            return self._unknown(
                authorization_id,
                "Multiple matching deal groups found; manual review required."
            )

        if len(deal_groups) == 1:
            order_id, deals = next(iter(deal_groups.items()))
            filled_volume = sum(
                self._number(self._value(deal, "volume")) or 0.0
                for deal in deals
            )

            if filled_volume > requested_volume + 1e-8:
                return self._unknown(
                    authorization_id,
                    "Matched deal volume exceeds the approved order volume."
                )

            deal_tickets = [
                self._value(deal, "ticket") for deal in deals
            ]
            raw_position_ids = [
                self._value(deal, "position_id") for deal in deals
            ]
            try:
                position_ids = {
                    int(value) for value in raw_position_ids
                    if value is not None and int(value) > 0
                }
            except (TypeError, ValueError, OverflowError):
                position_ids = set()

            if (
                len(raw_position_ids) != len(deals)
                or any(value is None for value in raw_position_ids)
                or len(position_ids) != 1
            ):
                return self._unknown(
                    authorization_id,
                    "Deal position identifier is missing or ambiguous; "
                    "manual review required."
                )

            result = {
                "reconciliation": "DEALS_CONFIRMED",
                "order_ticket": order_id,
                "deal_tickets": deal_tickets,
                "position_id": next(iter(position_ids)),
                "filled_volume": filled_volume,
                "requested_volume": requested_volume,
                "matching_history_orders": len(matching_history),
            }

            if filled_volume >= requested_volume - 1e-8:
                new_state = "RECONCILED"
            else:
                new_state = "PARTIAL"

            saved = self.ledger.update_state(
                authorization_id,
                new_state,
                order_ticket=order_id,
                deal_ticket=deal_tickets[0] if deal_tickets else None,
                result=result,
                error=None,
            )

            if not saved:
                return {
                    "status": "UNKNOWN",
                    "message": "Broker evidence found but ledger update failed.",
                    "evidence": result,
                }

            return {
                "status": new_state,
                "message": (
                    "Broker deal history matched. Verify the account "
                    "and position independently."
                ),
                "evidence": result,
            }

        if matching_active:
            if len(matching_active) != 1:
                return self._unknown(
                    authorization_id,
                    "Multiple matching active orders found."
                )

            order = matching_active[0]
            ticket = self._value(order, "ticket")
            result = {
                "reconciliation": "ACTIVE_ORDER_CONFIRMED",
                "order_ticket": ticket,
                "state": self._value(order, "state"),
                "volume_initial": self._value(order, "volume_initial"),
                "volume_current": self._value(order, "volume_current"),
            }

            saved = self.ledger.update_state(
                authorization_id,
                "PLACED",
                order_ticket=ticket,
                result=result,
                error=None,
            )

            if not saved:
                return {
                    "status": "UNKNOWN",
                    "message": "Active order found but ledger update failed.",
                }

            return {
                "status": "PLACED",
                "message": "Active order confirmed. It is not confirmed filled.",
                "evidence": result,
            }

        return self._unknown(
            authorization_id,
            "No reliable matching order or deal found. Manual review required."
        )

    def _unknown(self, authorization_id, reason):
        try:
            saved = self.ledger.update_state(
                authorization_id,
                "UNKNOWN",
                error=reason,
            )
        except Exception:
            saved = False

        return {
            "status": "UNKNOWN",
            "message": reason,
            "ledger_updated": bool(saved),
        }