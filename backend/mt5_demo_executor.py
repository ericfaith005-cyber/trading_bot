import math
import os
import time
import uuid

import MetaTrader5 as mt5

from mt5_risk import MT5RiskManager
from mt5_order_ledger import MT5OrderLedger


class MT5DemoExecutor:
    """
    DEMO-ONLY supervised MT5 executor.

    This module prepares and validates demo trade proposals. Any order
    submission must pass fresh broker checks, exact one-time authorization,
    and durable execution tracking. Live-account execution is prohibited.
    """

    MAX_RISK_PCT = 0.0025
    MIN_REWARD_RISK_RATIO = 1.5
    MAX_MARKET_DATA_AGE_SECONDS = 180

    SYMBOLS = {
        "EUR/USD": "EURUSD",
        "GBP/USD": "GBPUSD",
        "USD/JPY": "USDJPY",
        "GBP/JPY": "GBPJPY",
    }

    def __init__(self, bot_state, risk_manager=None, order_ledger=None):
        self.bot_state = bot_state
        self.risk_manager = risk_manager or MT5RiskManager(
            max_risk_pct=self.MAX_RISK_PCT
        )
        self.order_ledger = order_ledger or MT5OrderLedger()
        self._owns_connection = False

    @staticmethod
    def _number(value):
        try:
            result = float(value)
            return result if math.isfinite(result) else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _blocked(reason):
        return {
            "status": "BLOCKED",
            "proposal": None,
            "reason": str(reason),
            "order_submitted": False,
        }

    def _ensure_connected(self):
        if mt5.terminal_info() is not None:
            return True

        if not self.risk_manager.connect():
            return False

        self._owns_connection = True
        return mt5.terminal_info() is not None

    def _account_is_allowed(self):
        allowed_login = os.getenv("MT5_DEMO_ALLOWED_LOGIN", "").strip()
        allowed_server = os.getenv("MT5_DEMO_ALLOWED_SERVER", "").strip()

        if not allowed_login or not allowed_server:
            return False, "Demo account allowlist is not configured."

        account = mt5.account_info()
        terminal = mt5.terminal_info()

        if account is None or terminal is None:
            return False, "MT5 account or terminal information is unavailable."

        if str(account.login) != allowed_login:
            return False, "Connected account does not match the approved demo login."

        if str(account.server) != allowed_server:
            return False, "Connected server does not match the approved demo server."

        if account.trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO:
            return False, "Blocked: this is not a demo trading account."

        if getattr(account, "trade_allowed", True) is False:
            return False, "Trading is disabled for this account."

        if getattr(terminal, "trade_allowed", True) is False:
            return False, "Terminal trading permission is disabled."

        return True, account

    def _get_fresh_market_data(self, symbol):
        if symbol not in self.SYMBOLS:
            return None, "Unsupported trading symbol."

        with self.bot_state.lock:
            market = self.bot_state.market_data.get(symbol)

            if not market:
                return None, "Market data is unavailable."

            enriched = market.get("enriched_data")
            price = self._number(market.get("current_price"))
            last_update = self._number(market.get("last_update"))

        if enriched is None or getattr(enriched, "empty", True):
            return None, "Indicator data is empty."

        if price is None or price <= 0:
            return None, "Market price is invalid."

        if last_update is None or last_update <= 0:
            return None, "Market data timestamp is invalid."

        age = time.time() - last_update

        if age < 0 or age > self.MAX_MARKET_DATA_AGE_SECONDS:
            return None, (
                f"Market data is stale ({age:.1f} seconds old). "
                "Refresh market data before requesting a proposal."
            )

        indicators = self.bot_state._indicator_summary(enriched, price)

        return {
            "price": price,
            "indicators": indicators,
            "age_seconds": age,
        }, None

    def prepare_proposal(self, symbol):
        """
        Generate a validated demo trade proposal.

        No order is submitted by this method.
        """
        configured_risk = self._number(
            getattr(self.risk_manager, "max_risk_pct", None)
        )

        if (
            configured_risk is None
            or configured_risk <= 0
            or configured_risk > self.MAX_RISK_PCT
        ):
            return self._blocked(
                "Risk manager configuration exceeds or violates "
                "the 0.25% maximum risk policy."
            )

        try:
            if not self._ensure_connected():
                return self._blocked("Could not connect to the MT5 terminal.")

            allowed, account_or_reason = self._account_is_allowed()

            if not allowed:
                return self._blocked(account_or_reason)

            account = account_or_reason

            market, error = self._get_fresh_market_data(symbol)

            if error:
                return self._blocked(error)

            decision = self.bot_state.ai_engine.analyze_market(
                symbol,
                market["price"],
                market["indicators"],
            )

            if not isinstance(decision, dict):
                return self._blocked("AI returned an invalid decision.")

            direction = str(decision.get("signal", "")).upper()

            if direction not in ("BUY", "SELL"):
                return self._blocked(
                    f"AI signal is {direction or 'INVALID'}; no trade proposal."
                )

            confidence = self._number(decision.get("confidence"))
            stop_loss = self._number(decision.get("stop_loss_price"))
            take_profit = self._number(decision.get("take_profit_price"))

            if confidence is None or not 0 <= confidence <= 1:
                return self._blocked("AI confidence is invalid.")

            if stop_loss is None or take_profit is None:
                return self._blocked("AI stop-loss or take-profit is invalid.")

            if stop_loss <= 0 or take_profit <= 0:
                return self._blocked("Stop-loss and take-profit must be positive.")

            mt5_symbol = self.SYMBOLS[symbol]

            if not mt5.symbol_select(mt5_symbol, True):
                return self._blocked("Could not select the MT5 trading symbol.")

            info = mt5.symbol_info(mt5_symbol)
            tick = mt5.symbol_info_tick(mt5_symbol)

            if info is None or tick is None:
                return self._blocked("MT5 symbol information or quote is unavailable.")

            trade_mode = info.trade_mode

            if trade_mode == mt5.SYMBOL_TRADE_MODE_DISABLED:
                return self._blocked("Symbol trading is disabled.")

            if trade_mode == mt5.SYMBOL_TRADE_MODE_CLOSEONLY:
                return self._blocked("Symbol is close-only.")

            if (
                direction == "BUY"
                and trade_mode == mt5.SYMBOL_TRADE_MODE_SHORTONLY
            ):
                return self._blocked("Symbol does not permit BUY trades.")

            if (
                direction == "SELL"
                and trade_mode == mt5.SYMBOL_TRADE_MODE_LONGONLY
            ):
                return self._blocked("Symbol does not permit SELL trades.")

            bid = self._number(tick.bid)
            ask = self._number(tick.ask)
            point = self._number(info.point)
            digits = int(info.digits)

            if (
                bid is None or ask is None or point is None
                or bid <= 0 or ask <= 0 or point <= 0
                or ask < bid
            ):
                return self._blocked("MT5 bid/ask quote is invalid.")

            entry = ask if direction == "BUY" else bid

            if direction == "BUY":
                if not stop_loss < entry < take_profit:
                    return self._blocked(
                        "BUY requires stop-loss below entry and "
                        "take-profit above entry."
                    )
            else:
                if not take_profit < entry < stop_loss:
                    return self._blocked(
                        "SELL requires take-profit below entry and "
                        "stop-loss above entry."
                    )

            stops_level = max(0, int(info.trade_stops_level))
            minimum_stop_distance = stops_level * point

            if direction == "BUY":
                sl_distance = entry - stop_loss
                tp_distance = take_profit - entry
            else:
                sl_distance = stop_loss - entry
                tp_distance = entry - take_profit

            if (
                sl_distance < minimum_stop_distance
                or tp_distance < minimum_stop_distance
            ):
                return self._blocked(
                    "Stop-loss or take-profit violates the broker's "
                    "minimum stop-distance requirement."
                )

            # Risk manager uses live MT5 account equity and free margin.
            risk = self.risk_manager.check_risk(
                symbol=symbol,
                direction=direction,
                entry_price=entry,
                stop_loss=stop_loss,
            )

            if not isinstance(risk, dict) or risk.get("safe") is not True:
                reason = risk.get("reason", "Risk checks failed.") if isinstance(
                    risk, dict
                ) else "Risk manager returned invalid data."
                return self._blocked(reason)

            equity = self._number(risk.get("account_equity"))
            allowed_risk = self._number(risk.get("allowed_risk_usd"))
            volume = self._number(risk.get("maximum_safe_volume"))
            estimated_loss = self._number(
                risk.get("estimated_loss_at_safe_volume")
            )
            estimated_margin = self._number(
                risk.get("estimated_margin_at_safe_volume")
            )
            free_margin = self._number(risk.get("free_margin"))
            spread_points = self._number(risk.get("spread_points"))

            required = (
                equity, allowed_risk, volume, estimated_loss,
                estimated_margin, free_margin, spread_points,
            )

            if any(value is None for value in required):
                return self._blocked("Risk manager returned incomplete calculations.")

            if equity <= 0 or volume <= 0 or free_margin <= 0:
                return self._blocked("Account equity, volume, or free margin is invalid.")

            hard_risk_limit = equity * self.MAX_RISK_PCT

            if estimated_loss < 0 or estimated_loss > hard_risk_limit + 0.01:
                return self._blocked("Calculated loss exceeds the 0.25% risk ceiling.")

            if allowed_risk > hard_risk_limit + 0.01:
                return self._blocked("Risk manager's allowed risk exceeds the hard limit.")

            if estimated_margin < 0 or estimated_margin > free_margin:
                return self._blocked("Required margin exceeds available free margin.")

            volume_min = self._number(info.volume_min)
            volume_max = self._number(info.volume_max)
            volume_step = self._number(info.volume_step)

            if (
                volume_min is None or volume_max is None or volume_step is None
                or volume_step <= 0
                or volume < volume_min
                or volume > volume_max
            ):
                return self._blocked("Proposed volume violates broker volume limits.")

            step_count = (volume - volume_min) / volume_step

            if abs(step_count - round(step_count)) > 1e-6:
                return self._blocked("Proposed volume does not match broker volume step.")

            # Re-check account identity, equity and free margin after risk calculation.
            still_allowed, current_account = self._account_is_allowed()

            if not still_allowed:
                return self._blocked(current_account)

            if (
                current_account.login != account.login
                or current_account.server != account.server
                or current_account.trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO
            ):
                return self._blocked("MT5 account changed during proposal preparation.")

            latest_equity = self._number(
                getattr(current_account, "equity", None)
            )
            latest_free_margin = self._number(
                getattr(current_account, "margin_free", None)
            )

            if latest_equity is None or latest_equity <= 0:
                return self._blocked("Latest MT5 account equity is invalid.")

            if latest_free_margin is None or latest_free_margin <= 0:
                return self._blocked("Latest MT5 free margin is invalid.")

            latest_risk_limit = latest_equity * self.MAX_RISK_PCT

            if estimated_loss > latest_risk_limit + 0.01:
                return self._blocked(
                    "Account equity changed during validation; estimated loss "
                    "now exceeds the 0.25% risk limit."
                )

            if estimated_margin > latest_free_margin:
                return self._blocked(
                    "Free margin changed during validation; the proposed trade "
                    "no longer fits available margin."
                )

            # Use the latest account snapshot in the displayed proposal.
            equity = latest_equity
            free_margin = latest_free_margin
            hard_risk_limit = latest_risk_limit

            # Re-check quote to reduce the chance of using a moved market price.
            latest_tick = mt5.symbol_info_tick(mt5_symbol)

            if latest_tick is None:
                return self._blocked("Could not refresh the MT5 quote.")

            latest_bid = self._number(latest_tick.bid)
            latest_ask = self._number(latest_tick.ask)

            if latest_bid is None or latest_ask is None:
                return self._blocked("Refreshed MT5 quote is invalid.")

            latest_entry = latest_ask if direction == "BUY" else latest_bid

            if abs(latest_entry - entry) > (2 * point):
                return self._blocked(
                    "Market price moved during validation. Refresh and request "
                    "a new proposal."
                )

            return {
                "status": "PROPOSAL_READY",
                "order_submitted": False,
                "proposal": {
                    "symbol": symbol,
                    "mt5_symbol": mt5_symbol,
                    "direction": direction,
                    "volume_lots": volume,
                    "entry_price": round(entry, digits),
                    "stop_loss": round(stop_loss, digits),
                    "take_profit": round(take_profit, digits),
                    "estimated_loss": round(estimated_loss, 2),
                    "maximum_allowed_loss": round(hard_risk_limit, 2),
                    "estimated_margin": round(estimated_margin, 2),
                    "free_margin": round(free_margin, 2),
                    "equity": round(equity, 2),
                    "spread_points": spread_points,
                    "confidence": confidence,
                    "signal_source": decision.get("signal_source", "unknown"),
                    "market_data_age_seconds": round(
                        market["age_seconds"], 1
                    ),
                    "trade_mode": trade_mode,
                    "stops_level_points": stops_level,
                    "freeze_level_points": int(info.trade_freeze_level),
                    "account_server": current_account.server,
                    "account_login_masked": (
                        "****" + str(current_account.login)[-4:]
                    ),
                },
                "message": (
                    "Proposal validated. No order has been submitted. "
                    "A separate authorization and execution stage is required."
                ),
            }

        except Exception as exc:
            return self._blocked(
                f"Proposal preparation failed safely: {type(exc).__name__}: {exc}"
            )
    @staticmethod
    def _resolve_filling_mode(info):
        """Resolve only explicitly supported MT5 filling policies."""

        mode = getattr(info, "filling_mode", None)
        execution = getattr(info, "trade_exemode", None)

        if not isinstance(mode, int) or not isinstance(execution, int):
            return None

        if execution == mt5.SYMBOL_TRADE_EXECUTION_MARKET:
            if mode & 1:
                return mt5.ORDER_FILLING_FOK
            if mode & 2:
                return mt5.ORDER_FILLING_IOC
            return None

        if execution in (
            mt5.SYMBOL_TRADE_EXECUTION_INSTANT,
            mt5.SYMBOL_TRADE_EXECUTION_REQUEST,
        ):
            return mt5.ORDER_FILLING_RETURN

        if execution == mt5.SYMBOL_TRADE_EXECUTION_EXCHANGE:
            if mode & 1:
                return mt5.ORDER_FILLING_FOK
            if mode & 2:
                return mt5.ORDER_FILLING_IOC
            return None

        return None

    def preflight_proposal(self, result):
        """
        Validate a prepared proposal with MT5 order_check().
        This method never submits an order.
        """
        try:
            if not isinstance(result, dict):
                return self._blocked("Invalid proposal result.")

            if result.get("status") != "PROPOSAL_READY":
                return self._blocked("Proposal is not ready for preflight.")

            if result.get("order_submitted") is not False:
                return self._blocked("Proposal submission state is invalid.")

            proposal = result.get("proposal")
            if not isinstance(proposal, dict):
                return self._blocked("Proposal data is missing.")

            symbol = proposal.get("symbol")
            expected_symbol = self.SYMBOLS.get(symbol)

            if (
                not expected_symbol
                or proposal.get("mt5_symbol") != expected_symbol
            ):
                return self._blocked("Proposal symbol is invalid.")

            direction = proposal.get("direction")
            if direction not in ("BUY", "SELL"):
                return self._blocked("Invalid trade direction.")

            volume = self._number(proposal.get("volume_lots"))
            entry = self._number(proposal.get("entry_price"))
            stop_loss = self._number(proposal.get("stop_loss"))
            take_profit = self._number(proposal.get("take_profit"))
            estimated_loss = self._number(proposal.get("estimated_loss"))
            maximum_loss = self._number(
                proposal.get("maximum_allowed_loss")
            )

            values = (
                volume, entry, stop_loss, take_profit,
                estimated_loss, maximum_loss,
            )

            if any(value is None for value in values):
                return self._blocked("Proposal contains invalid numeric values.")

            if (
                volume <= 0 or entry <= 0 or stop_loss <= 0
                or take_profit <= 0 or estimated_loss < 0
                or maximum_loss <= 0
            ):
                return self._blocked("Proposal contains non-positive values.")

            if estimated_loss > maximum_loss + 0.01:
                return self._blocked("Proposal exceeds its approved risk ceiling.")

            if direction == "BUY" and not (
                stop_loss < entry < take_profit
            ):
                return self._blocked("BUY stop-loss or take-profit is invalid.")

            if direction == "SELL" and not (
                take_profit < entry < stop_loss
            ):
                return self._blocked("SELL stop-loss or take-profit is invalid.")


            connected = self._ensure_connected()
            if not connected:
                return self._blocked("MT5 connection is unavailable.")

            allowed, account = self._account_is_allowed()
            if not allowed:
                return self._blocked(account)

            if (
                str(account.login)[-4:]
                != str(proposal.get("account_login_masked", ""))[-4:]
                or account.server != proposal.get("account_server")
            ):
                return self._blocked("MT5 account differs from the proposal account.")

            equity = self._number(getattr(account, "equity", None))
            free_margin = self._number(
                getattr(account, "margin_free", None)
            )

            if equity is None or free_margin is None or equity <= 0:
                return self._blocked("Current account snapshot is invalid.")

            current_risk_limit = equity * self.MAX_RISK_PCT

            if estimated_loss > current_risk_limit + 0.01:
                return self._blocked("Current equity no longer supports this risk.")

            if estimated_loss > maximum_loss + 0.01:
                return self._blocked("Proposal risk exceeds its original limit.")

            mt5_symbol = expected_symbol

            if not mt5.symbol_select(mt5_symbol, True):
                return self._blocked("Could not select the MT5 symbol.")

            info = mt5.symbol_info(mt5_symbol)
            tick = mt5.symbol_info_tick(mt5_symbol)

            if info is None or tick is None:
                return self._blocked("MT5 symbol information or quote is unavailable.")

            trade_mode = getattr(info, "trade_mode", None)

            valid_trade_modes = {
                mt5.SYMBOL_TRADE_MODE_DISABLED,
                mt5.SYMBOL_TRADE_MODE_LONGONLY,
                mt5.SYMBOL_TRADE_MODE_SHORTONLY,
                mt5.SYMBOL_TRADE_MODE_CLOSEONLY,
                mt5.SYMBOL_TRADE_MODE_FULL,
            }

            if (
                not isinstance(trade_mode, int)
                or isinstance(trade_mode, bool)
                or trade_mode not in valid_trade_modes
            ):
                return self._blocked("Symbol trade mode is invalid or unsupported.")

            if trade_mode == mt5.SYMBOL_TRADE_MODE_DISABLED:
                return self._blocked("Symbol trading is disabled.")

            if trade_mode == mt5.SYMBOL_TRADE_MODE_CLOSEONLY:
                return self._blocked(
                    "Symbol is close-only; new positions are prohibited."
                )

            if (
                trade_mode == mt5.SYMBOL_TRADE_MODE_LONGONLY
                and direction != "BUY"
            ):
                return self._blocked(
                    "Symbol permits BUY positions only."
                )

            if (
                trade_mode == mt5.SYMBOL_TRADE_MODE_SHORTONLY
                and direction != "SELL"
            ):
                return self._blocked(
                    "Symbol permits SELL positions only."
                )

            order_mode = getattr(info, "order_mode", None)

            if (
                not isinstance(order_mode, int)
                or isinstance(order_mode, bool)
                or order_mode < 0
            ):
                return self._blocked(
                    "Broker order permissions are invalid."
                )

            required_order_flags = 1 | 16 | 32

            if (order_mode & required_order_flags) != required_order_flags:
                return self._blocked(
                    "Broker does not permit market orders, "
                    "Stop Loss and Take Profit."
                )

            # Validate broker volume limits and lot-step alignment.
            minimum_volume = self._number(
                getattr(info, "volume_min", None)
            )
            maximum_volume = self._number(
                getattr(info, "volume_max", None)
            )
            volume_step = self._number(
                getattr(info, "volume_step", None)
            )

            if (
                minimum_volume is None
                or maximum_volume is None
                or volume_step is None
                or minimum_volume <= 0
                or maximum_volume < minimum_volume
                or volume_step <= 0
            ):
                return self._blocked(
                    "Broker volume limits or volume step are invalid."
                )

            if volume < minimum_volume - 1e-9:
                return self._blocked(
                    "Proposed volume is below the broker minimum."
                )

            if volume > maximum_volume + 1e-9:
                return self._blocked(
                    "Proposed volume exceeds the broker maximum."
                )

            volume_steps = (volume - minimum_volume) / volume_step

            if abs(volume_steps - round(volume_steps)) > 1e-8:
                return self._blocked(
                    "Proposed volume does not match the broker volume step."
                )

            filling = self._resolve_filling_mode(info)
            if filling is None:
                return self._blocked("No supported filling policy is available.")

            point = self._number(info.point)
            digits_value = self._number(info.digits)
            stops_level_value = self._number(
                info.trade_stops_level
            )
            bid = self._number(tick.bid)
            ask = self._number(tick.ask)

            if (
                point is None or point <= 0
                or digits_value is None
                or not digits_value.is_integer()
                or not 0 <= digits_value <= 10
                or stops_level_value is None
                or not stops_level_value.is_integer()
                or stops_level_value < 0
                or bid is None or ask is None
                or bid <= 0 or ask <= 0 or ask < bid
            ):
                return self._blocked(
                    "Broker price precision, stop levels or quote are invalid."
                )

            digits = int(digits_value)
            stops_level = int(stops_level_value)

            if (
                point is None or point <= 0
                or bid is None or ask is None
                or bid <= 0 or ask <= 0 or ask < bid
            ):
                return self._blocked("Current MT5 quote is invalid.")

            current_entry = ask if direction == "BUY" else bid
            executable_entry = round(current_entry, digits)
            executable_stop_loss = round(stop_loss, digits)
            executable_take_profit = round(take_profit, digits)

            if abs(current_entry - entry) > 2 * point:
                return self._blocked(
                    "Quote changed since proposal creation. Generate a new proposal."
                )

            minimum_distance = stops_level * point

            if direction == "BUY":
                if (
                    current_entry - stop_loss < minimum_distance
                    or take_profit - current_entry < minimum_distance
                ):
                    return self._blocked("BUY stop distances are no longer valid.")
            else:
                if (
                    stop_loss - current_entry < minimum_distance
                    or current_entry - take_profit < minimum_distance
                ):
                    return self._blocked("SELL stop distances are no longer valid.")

            if direction == "BUY":
                reward_distance = take_profit - current_entry
                risk_distance = current_entry - stop_loss
            else:
                reward_distance = current_entry - take_profit
                risk_distance = stop_loss - current_entry

            if risk_distance <= 0 or reward_distance <= 0:
                return self._blocked(
                    "Invalid reward-to-risk distances at current market price."
                )

            reward_risk_ratio = reward_distance / risk_distance

            if reward_risk_ratio < self.MIN_REWARD_RISK_RATIO:
                return self._blocked(
                    "Reward-to-risk ratio below minimum at current market price: "
                    f"{reward_risk_ratio:.2f}:1 "
                    f"(minimum {self.MIN_REWARD_RISK_RATIO:.2f}:1)."
                )

            if (
                free_margin <= 0
                or self._number(proposal.get("estimated_margin")) is None
                or proposal["estimated_margin"] > free_margin
            ):
                return self._blocked("Available free margin is insufficient.")
                # Independently verify the actual monetary loss at the stop.
            # Use the latest executable quote and actual proposed volume.
            try:
                broker_calculated_loss = (
                    self.risk_manager.calculate_loss_at_stop(
                        symbol=symbol,
                        direction=direction,
                        volume=volume,
                        entry_price=executable_entry,
                        stop_loss=executable_stop_loss,
                    )
                )
                broker_calculated_loss = self._number(
                    broker_calculated_loss
                )
            except Exception as exc:
                return self._blocked(
                    "Broker stop-loss calculation failed: "
                    f"{type(exc).__name__}: {exc}"
                )

            if (
                broker_calculated_loss is None
                or broker_calculated_loss <= 0
            ):
                return self._blocked(
                    "Broker returned an invalid stop-loss calculation."
                )

            print("\n=== FINAL BROKER RISK DIAGNOSTIC ===")
            print(f"Symbol: {symbol} ({mt5_symbol})")
            print(f"Direction: {direction}")
            print(f"Volume: {volume}")
            print(f"Proposal entry: {proposal.get('entry_price')}")
            print(f"Current entry: {current_entry}")
            print(f"Stop loss: {stop_loss}")
            print(f"Estimated loss: {proposal.get('estimated_loss')}")
            print(f"Broker calculated loss: {broker_calculated_loss}")
            print(f"Latest equity: {equity}")
            print(f"Latest risk limit: {equity * self.MAX_RISK_PCT}")
            print(f"Maximum allowed loss: {maximum_loss}")
            print("=== END DIAGNOSTIC ===\n")

            latest_risk_limit = equity * self.MAX_RISK_PCT

            if (
                broker_calculated_loss > latest_risk_limit + 0.01
                or broker_calculated_loss > maximum_loss + 0.01
            ):
                return self._blocked(
                    "Broker-calculated stop-loss exceeds the permitted "
                    "risk limit."
                )

            correlation_id = uuid.uuid4()
            order_magic = correlation_id.int & 0x7FFFFFFFFFFFFFFF
            order_comment = f"AID{correlation_id.hex[:24]}"

            request = {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": mt5_symbol,
                "volume": volume,
                "type": (
                    mt5.ORDER_TYPE_BUY
                    if direction == "BUY"
                    else mt5.ORDER_TYPE_SELL
                ),
                "price": executable_entry,
                "sl": executable_stop_loss,
                "tp": executable_take_profit,
                "deviation": 20,
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": filling,
                "magic": order_magic,
                "comment": order_comment,
            }

            check = mt5.order_check(request)

            if check is None:
                return self._blocked("MT5 order_check returned no result.")

            retcode = getattr(check, "retcode", None)

            # MT5 order_check success uses retcode 0.
            if retcode != 0:
                return self._blocked(
                    f"MT5 preflight rejected the request: "
                    f"retcode={retcode}, "
                    f"comment={getattr(check, 'comment', '')}"
                )

            # Validate broker-projected margin figures.
            broker_margin = self._number(
                getattr(check, "margin", None)
            )
            broker_free_margin = self._number(
                getattr(check, "margin_free", None)
            )
            broker_equity = self._number(
                getattr(check, "equity", None)
            )
            broker_margin_level = self._number(
                getattr(check, "margin_level", None)
            )

            if (
                broker_margin is None
                or broker_free_margin is None
                or broker_equity is None
                or broker_margin_level is None
            ):
                return self._blocked(
                    "MT5 order_check returned incomplete margin information."
                )

            if (
                broker_margin < 0
                or broker_free_margin < 0
                or broker_equity <= 0
                or broker_margin_level < 0
            ):
                return self._blocked(
                    "MT5 order_check returned invalid margin figures."
                )

            if broker_margin > free_margin:
                return self._blocked(
                    "Broker-calculated margin exceeds current free margin."
                )

            if broker_free_margin <= 0:
                return self._blocked(
                    "Broker projects insufficient free margin after the order."
                )

            return {
                "status": "PREFLIGHT_PASSED",
                "order_submitted": False,
                "proposal": proposal,
                "preflight": {
                    "retcode": retcode,
                    "comment": str(getattr(check, "comment", "")),
                    "filling_mode": filling,
                    "request": request,
                },
                "message": (
                    "MT5 preflight passed. No order has been submitted. "
                    "Separate explicit authorization is required."
                ),
            }

        except Exception as exc:
            return self._blocked(
                f"MT5 preflight failed safely: {type(exc).__name__}: {exc}"
            )

    def authorize_preflight(self, result, approval_text):
        """Authorize only the exact preflight request displayed to the user."""

        if not isinstance(result, dict):
            return self._blocked("Invalid preflight result.")

        if result.get("status") != "PREFLIGHT_PASSED":
            return self._blocked("Preflight has not passed.")

        preflight = result.get("preflight") or {}
        request = preflight.get("request")

        if not isinstance(request, dict) or not request:
            return self._blocked("Missing MT5 order request.")

        try:
            request_hash = self.order_ledger.fingerprint(request)
        except Exception:
            return self._blocked("Unable to fingerprint order request.")

        expected = f"APPROVE DEMO ORDER {request_hash[:12]}"

        if not isinstance(approval_text, str):
            return self._blocked("Explicit approval required.")

        if approval_text.strip() != expected:
            return self._blocked("Order-specific approval did not match.")

        if not self._ensure_connected():
            return self._blocked("MT5 connection unavailable.")

        allowed, account_or_reason = self._account_is_allowed()

        if not allowed:
            return self._blocked(str(account_or_reason))

        account = account_or_reason

        if account is None:
            return self._blocked("Unable to verify MT5 account.")

        try:
            authorization = self.order_ledger.authorize(
                request=request,
                account_login=str(account.login),
                account_server=str(account.server),
            )

            return {
                "status": "AUTHORIZED",
                "authorization_id": authorization["authorization_id"],
                "request_hash": authorization["request_hash"],
                "order_submitted": False,
                "message": "Exact request authorized. No order submitted.",
            }

        except Exception as exc:
            return self._blocked(
                f"Authorization recording failed: {exc}"
            )
    def close(self):
        """Shut down MT5 only if this instance initialized the connection."""
        if self._owns_connection:
            mt5.shutdown()
            self._owns_connection = False
