"""Supervised, demo-only MT5 order submission.

This module is deliberately separate from the web server.
It consumes a one-time ledger authorization and makes one submission attempt.
"""

import math
import MetaTrader5 as mt5


class MT5DemoExecution:
    """One-time execution of an already-authorized demo request."""

    DEMO_TRADE_MODE = mt5.ACCOUNT_TRADE_MODE_DEMO

    def __init__(self, ledger, risk_manager, account_checker):
        self.ledger = ledger
        self.risk_manager = risk_manager
        self.account_checker = account_checker

    @staticmethod
    def _number(value):
        try:
            result = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return result if math.isfinite(result) else None

    @staticmethod
    def _blocked(reason):
        return {
            "status": "BLOCKED",
            "order_submitted": False,
            "reason": str(reason),
        }

    def _validate_broker_conditions(
        self, request, direction, volume, current_price,
        stop_loss, take_profit, point, info, tick
    ):
        """Validate current broker permissions, spread, volume and stops."""

        if not mt5.symbol_select(request["symbol"], True):
            return False, "Could not select the MT5 trading symbol."

        trade_mode = getattr(info, "trade_mode", None)

        valid_modes = {
            mt5.SYMBOL_TRADE_MODE_DISABLED,
            mt5.SYMBOL_TRADE_MODE_LONGONLY,
            mt5.SYMBOL_TRADE_MODE_SHORTONLY,
            mt5.SYMBOL_TRADE_MODE_CLOSEONLY,
            mt5.SYMBOL_TRADE_MODE_FULL,
        }

        if (
            not isinstance(trade_mode, int)
            or isinstance(trade_mode, bool)
            or trade_mode not in valid_modes
        ):
            return False, "Broker symbol trade mode is invalid."

        if trade_mode in (
            mt5.SYMBOL_TRADE_MODE_DISABLED,
            mt5.SYMBOL_TRADE_MODE_CLOSEONLY,
        ):
            return False, "Broker does not permit opening this position."

        if (
            direction == "BUY"
            and trade_mode == mt5.SYMBOL_TRADE_MODE_SHORTONLY
        ):
            return False, "Broker does not permit BUY positions."

        if (
            direction == "SELL"
            and trade_mode == mt5.SYMBOL_TRADE_MODE_LONGONLY
        ):
            return False, "Broker does not permit SELL positions."

        order_mode = getattr(info, "order_mode", None)

        if (
            not isinstance(order_mode, int)
            or isinstance(order_mode, bool)
            or order_mode < 0
            or (order_mode & 49) != 49
        ):
            return False, "Broker does not permit market orders with SL and TP."

        minimum = self._number(getattr(info, "volume_min", None))
        maximum = self._number(getattr(info, "volume_max", None))
        step = self._number(getattr(info, "volume_step", None))

        if (
            minimum is None or maximum is None or step is None
            or minimum <= 0 or maximum < minimum or step <= 0
        ):
            return False, "Broker volume limits are invalid."

        if volume < minimum - 1e-9 or volume > maximum + 1e-9:
            return False, "Approved volume violates broker limits."

        steps = (volume - minimum) / step

        if abs(steps - round(steps)) > 1e-8:
            return False, "Approved volume violates broker volume step."

        bid = self._number(getattr(tick, "bid", None))
        ask = self._number(getattr(tick, "ask", None))

        if bid is None or ask is None or bid <= 0 or ask < bid:
            return False, "Current broker bid/ask quote is invalid."

        max_spread = self._number(
            getattr(self.risk_manager, "max_spread_points", 50)
        )

        if (
            max_spread is None
            or max_spread <= 0
            or not max_spread.is_integer()
        ):
            return False, "Configured maximum spread is invalid."

        spread_points = (ask - bid) / point

        if not math.isfinite(spread_points) or spread_points > max_spread:
            return False, (
                f"Current spread exceeds the {int(max_spread)}-point limit."
            )

        stops_level = self._number(
            getattr(info, "trade_stops_level", None)
        )

        if (
            stops_level is None
            or stops_level < 0
            or not stops_level.is_integer()
        ):
            return False, "Broker stop-distance setting is invalid."

        minimum_distance = stops_level * point

        if direction == "BUY":
            if (
                current_price - stop_loss < minimum_distance
                or take_profit - current_price < minimum_distance
            ):
                return False, "BUY stop distances violate broker requirements."
        else:
            if (
                stop_loss - current_price < minimum_distance
                or current_price - take_profit < minimum_distance
            ):
                return False, "SELL stop distances violate broker requirements."

        return True, "Broker conditions validated."

    def execute_authorized(self, authorization_id):
        """Submit the exact ledger request once, after fresh safety checks."""

        record = self.ledger.get(authorization_id)
        if not record:
            return self._blocked("Authorization record not found.")

        if record.get("state") != "AUTHORIZED":
            return self._blocked(
                "Authorization is not available for submission. "
                f"Ledger state: {record.get('state')}"
            )

        request = record.get("request")
        if not isinstance(request, dict) or not request:
            return self._blocked("Stored approved request is invalid.")

        allowed, account_or_reason = self.account_checker()
        if not allowed:
            return self._blocked(account_or_reason)

        account = account_or_reason
        if account is None:
            return self._blocked("Unable to verify demo account.")

        if getattr(account, "trade_mode", None) != self.DEMO_TRADE_MODE:
            return self._blocked("Execution is restricted to demo accounts.")

        if (
            str(account.login) != str(record.get("account_login"))
            or str(account.server) != str(record.get("account_server"))
        ):
            return self._blocked("Connected account differs from authorization.")

        if getattr(account, "trade_allowed", True) is False:
            return self._blocked("Account trading permission is disabled.")

        terminal = mt5.terminal_info()
        if terminal is None or getattr(terminal, "trade_allowed", True) is False:
            return self._blocked("MT5 terminal trading is unavailable.")

        symbol = request.get("symbol")
        volume = self._number(request.get("volume"))
        price = self._number(request.get("price"))
        stop_loss = self._number(request.get("sl"))
        take_profit = self._number(request.get("tp"))
        order_type = request.get("type")

        if (
            not isinstance(symbol, str)
            or not symbol
            or volume is None or volume <= 0
            or price is None or price <= 0
            or stop_loss is None or stop_loss <= 0
            or take_profit is None or take_profit <= 0
            or order_type not in (mt5.ORDER_TYPE_BUY, mt5.ORDER_TYPE_SELL)
        ):
            return self._blocked("Approved order fields are invalid.")

        direction = "BUY" if order_type == mt5.ORDER_TYPE_BUY else "SELL"

        if direction == "BUY" and not stop_loss < price < take_profit:
            return self._blocked("Approved BUY stop-loss/take-profit is invalid.")

        if direction == "SELL" and not take_profit < price < stop_loss:
            return self._blocked("Approved SELL stop-loss/take-profit is invalid.")

        info = mt5.symbol_info(symbol)
        tick = mt5.symbol_info_tick(symbol)
        if info is None or tick is None:
            return self._blocked("Current broker symbol data is unavailable.")

        point = self._number(getattr(info, "point", None))
        bid = self._number(getattr(tick, "bid", None))
        ask = self._number(getattr(tick, "ask", None))
        digits = getattr(info, "digits", None)

        if (
            point is None or point <= 0
            or bid is None or ask is None
            or bid <= 0 or ask < bid
            or not isinstance(digits, int) or isinstance(digits, bool)
            or not 0 <= digits <= 10
        ):
            return self._blocked("Current broker quote or precision is invalid.")

        current_price = ask if direction == "BUY" else bid
        if abs(current_price - price) > 2 * point:
            return self._blocked(
                "Price moved beyond the approved tolerance. "
                "Create a new proposal and authorization."
            )

        if direction == "BUY" and not stop_loss < current_price < take_profit:
            return self._blocked("Current BUY price invalidates approved stops.")

        if direction == "SELL" and not take_profit < current_price < stop_loss:
            return self._blocked("Current SELL price invalidates approved stops.")

        try:
            broker_valid, broker_reason = self._validate_broker_conditions(
                request=request,
                direction=direction,
                volume=volume,
                current_price=current_price,
                stop_loss=stop_loss,
                take_profit=take_profit,
                point=point,
                info=info,
                tick=tick,
            )
        except Exception as exc:
            return self._blocked(
                f"Broker-condition validation failed: {type(exc).__name__}"
            )

        if not broker_valid:
            return self._blocked(broker_reason)

        equity = self._number(getattr(account, "equity", None))
        free_margin = self._number(getattr(account, "margin_free", None))
        if equity is None or equity <= 0 or free_margin is None or free_margin <= 0:
            return self._blocked("Current account equity or free margin is invalid.")

        try:
            loss = self.risk_manager.calculate_loss_at_stop(
                symbol=symbol,
                direction=direction,
                volume=volume,
                entry_price=current_price,
                stop_loss=stop_loss,
            )
            margin = self.risk_manager.calculate_margin_required(
                symbol=symbol,
                direction=direction,
                volume=volume,
                entry_price=current_price,
            )
        except Exception as exc:
            return self._blocked(f"Fresh risk calculation failed: {exc}")

        loss = self._number(loss)
        margin = self._number(margin)
        if loss is None or loss <= 0 or margin is None or margin < 0:
            return self._blocked("Fresh broker risk or margin calculation is invalid.")

        if loss > equity * 0.0025 + 0.01:
            return self._blocked("Fresh stop-loss risk exceeds the 0.25% limit.")

        if margin > free_margin:
            return self._blocked("Insufficient free margin.")

        check = mt5.order_check(request)
        if check is None or getattr(check, "retcode", None) != 0:
            return self._blocked(
                "Final order_check failed; no order was submitted."
            )

        # Final independent revalidation immediately before authorization claim.
        try:
            allowed, account_or_reason = self.account_checker()
        except Exception as exc:
            return self._blocked(
                f"Final account verification failed: {type(exc).__name__}"
            )

        if not allowed:
            return self._blocked(account_or_reason)

        account = account_or_reason

        if (
            account is None
            or str(account.login) != str(record.get("account_login"))
            or str(account.server) != str(record.get("account_server"))
            or getattr(account, "trade_mode", None) != self.DEMO_TRADE_MODE
            or getattr(account, "trade_allowed", True) is False
        ):
            return self._blocked("Demo account changed or trading is disabled.")

        try:
            terminal = mt5.terminal_info()
            fresh_info = mt5.symbol_info(symbol)
            fresh_tick = mt5.symbol_info_tick(symbol)
        except Exception as exc:
            return self._blocked(
                f"Final broker-data refresh failed: {type(exc).__name__}"
            )

        if (
            terminal is None
            or getattr(terminal, "trade_allowed", True) is False
            or fresh_info is None
            or fresh_tick is None
        ):
            return self._blocked(
                "Final terminal or broker data is unavailable."
            )

        fresh_point = self._number(getattr(fresh_info, "point", None))
        fresh_bid = self._number(getattr(fresh_tick, "bid", None))
        fresh_ask = self._number(getattr(fresh_tick, "ask", None))
        fresh_digits = getattr(fresh_info, "digits", None)

        if (
            fresh_point is None
            or fresh_point <= 0
            or fresh_point != point
            or fresh_bid is None
            or fresh_ask is None
            or fresh_bid <= 0
            or fresh_ask < fresh_bid
            or fresh_digits != digits
        ):
            return self._blocked("Final broker quote or symbol precision is invalid.")

        fresh_price = fresh_ask if direction == "BUY" else fresh_bid

        if abs(fresh_price - price) > 2 * point:
            return self._blocked(
                "Price changed beyond the approved tolerance. "
                "Create a new proposal and authorization."
            )

        if direction == "BUY" and not stop_loss < fresh_price < take_profit:
            return self._blocked("Final BUY price invalidates approved stops.")

        if direction == "SELL" and not take_profit < fresh_price < stop_loss:
            return self._blocked("Final SELL price invalidates approved stops.")

        try:
            broker_valid, broker_reason = self._validate_broker_conditions(
                request=request,
                direction=direction,
                volume=volume,
                current_price=fresh_price,
                stop_loss=stop_loss,
                take_profit=take_profit,
                point=fresh_point,
                info=fresh_info,
                tick=fresh_tick,
            )
        except Exception as exc:
            return self._blocked(
                f"Final broker-condition validation failed: {type(exc).__name__}"
            )

        if not broker_valid:
            return self._blocked(broker_reason)

        fresh_equity = self._number(getattr(account, "equity", None))
        fresh_free_margin = self._number(
            getattr(account, "margin_free", None)
        )

        if (
            fresh_equity is None
            or fresh_equity <= 0
            or fresh_free_margin is None
            or fresh_free_margin <= 0
        ):
            return self._blocked("Final account equity or free margin is invalid.")

        try:
            fresh_loss = self.risk_manager.calculate_loss_at_stop(
                symbol=symbol,
                direction=direction,
                volume=volume,
                entry_price=fresh_price,
                stop_loss=stop_loss,
            )
            fresh_margin = self.risk_manager.calculate_margin_required(
                symbol=symbol,
                direction=direction,
                volume=volume,
                entry_price=fresh_price,
            )
        except Exception as exc:
            return self._blocked(
                f"Final risk calculation failed: {type(exc).__name__}"
            )

        fresh_loss = self._number(fresh_loss)
        fresh_margin = self._number(fresh_margin)

        if (
            fresh_loss is None
            or fresh_loss <= 0
            or fresh_margin is None
            or fresh_margin < 0
        ):
            return self._blocked("Final risk or margin calculation is invalid.")

        if fresh_loss > fresh_equity * 0.0025 + 0.01:
            return self._blocked("Final stop-loss risk exceeds the 0.25% limit.")

        if fresh_margin > fresh_free_margin:
            return self._blocked("Final free margin is insufficient.")

        try:
            check = mt5.order_check(request)
        except Exception as exc:
            return self._blocked(
                f"Final order_check raised {type(exc).__name__}."
            )

        if check is None or getattr(check, "retcode", None) != 0:
            return self._blocked(
                "Final order_check failed; no order was submitted."
            )

        claimed, reason = self.ledger.claim_submission(
            authorization_id,
            request,
            str(account.login),
            str(account.server),
        )
        if not claimed:
            return self._blocked(reason)

        # Exactly one broker submission attempt. Never retry an uncertain result.
        try:
            result = mt5.order_send(request)
        except Exception as exc:
            try:
                saved = self.ledger.update_state(
                    authorization_id,
                    "UNKNOWN",
                    error=f"order_send raised {type(exc).__name__}: {exc}",
                )
            except Exception:
                saved = False

            return {
                "status": "UNKNOWN",
                "order_submitted": "UNCERTAIN",
                "ledger_saved": bool(saved),
                "message": (
                    "Submission outcome is uncertain. Reconcile before any further action."
                    if saved
                    else "Submission outcome is uncertain and ledger persistence failed. Do not retry; reconcile MT5 manually."
                ),
            }

        if result is None:
            try:
                saved = self.ledger.update_state(
                    authorization_id,
                    "UNKNOWN",
                    error="MT5 order_send returned None.",
                )
            except Exception:
                saved = False

            return {
                "status": "UNKNOWN",
                "order_submitted": "UNCERTAIN",
                "ledger_saved": bool(saved),
                "message": (
                    "MT5 returned no result. Reconcile before any further action."
                    if saved
                    else "MT5 returned no result and ledger persistence failed. Do not retry; reconcile MT5 manually."
                ),
            }

        retcode = getattr(result, "retcode", None)
        states = {
            mt5.TRADE_RETCODE_DONE: "SUBMITTED",
            mt5.TRADE_RETCODE_DONE_PARTIAL: "PARTIAL",
            mt5.TRADE_RETCODE_PLACED: "PLACED",
            mt5.TRADE_RETCODE_REJECT: "REJECTED",
            mt5.TRADE_RETCODE_INVALID: "REJECTED",
            mt5.TRADE_RETCODE_NO_MONEY: "REJECTED",
        }
        state = states.get(retcode, "UNKNOWN")

        result_data = {
            "retcode": retcode,
            "comment": str(getattr(result, "comment", "")),
            "order": getattr(result, "order", None),
            "deal": getattr(result, "deal", None),
            "volume": getattr(result, "volume", None),
            "price": getattr(result, "price", None),
        }

        try:
            saved = self.ledger.update_state(
                authorization_id,
                state,
                order_ticket=result_data["order"],
                deal_ticket=result_data["deal"],
                result=result_data,
                error=None if state != "UNKNOWN" else "Unmapped MT5 response code.",
            )
        except Exception:
            saved = False

        if not saved:
            return {
                "status": "UNKNOWN",
                "order_submitted": "UNCERTAIN",
                "message": "Broker responded but ledger update failed. Do not retry; reconcile MT5 manually.",
                "broker_result": result_data,
            }

        return {
            "status": state,
            "order_submitted": state in {"SUBMITTED", "PARTIAL", "PLACED"},
            "authorization_id": authorization_id,
            "broker_result": result_data,
            "message": "Broker response recorded. Verify order, deal and position before treating it as filled.",
        }