import math


class MT5MultiPairScanner:
    """Scans supported Forex pairs and returns the strongest preflight-approved candidate.

    This class never authorizes or submits orders.
    """

    def __init__(self, bot_state, executor, symbols=None):
        self.bot_state = bot_state
        self.executor = executor
        supported = tuple(executor.SYMBOLS.keys())

        if symbols is None:
            self.symbols = supported
        else:
            requested = tuple(symbols)
            unsupported = set(requested) - set(supported)
            if unsupported:
                raise ValueError(
                    f"Unsupported Forex symbols: {sorted(unsupported)}"
                )
            self.symbols = requested

    @staticmethod
    def _positive_number(value):
        try:
            number = float(value)
            if math.isfinite(number) and number > 0:
                return number
        except (TypeError, ValueError):
            pass
        return None

    @classmethod
    def _calculate_reward_risk(cls, proposal, request):
        entry = cls._positive_number(request.get("price"))
        stop = cls._positive_number(request.get("sl"))
        target = cls._positive_number(request.get("tp"))
        direction = str(proposal.get("direction", "")).upper()

        if not all((entry, stop, target)):
            return None

        if direction == "BUY":
            risk = entry - stop
            reward = target - entry
        elif direction == "SELL":
            risk = stop - entry
            reward = entry - target
        else:
            return None

        if risk <= 0 or reward <= 0:
            return None

        ratio = reward / risk
        return ratio if math.isfinite(ratio) else None

    def scan(self):
        results = []
        candidates = []

        for symbol in self.symbols:
            record = {
                "symbol": symbol,
                "status": "BLOCKED",
                "reason": "",
            }

            try:
                market_price = self.bot_state.refresh_market_data(symbol)

                with self.bot_state.lock:
                    market = self.bot_state.market_data.get(symbol, {})
                    market_error = market.get("error")
                    stored_price = market.get("current_price")
                    market_time = market.get("last_update")

                if market_error:
                    raise RuntimeError(str(market_error))

                if (
                    self._positive_number(market_price) is None
                    or self._positive_number(stored_price) is None
                    or self._positive_number(market_time) is None
                ):
                    raise RuntimeError(
                        "Market data is missing or invalid."
                    )

                proposal_result = self.executor.prepare_proposal(symbol)

                if (
                    not isinstance(proposal_result, dict)
                    or proposal_result.get("status") != "PROPOSAL_READY"
                    or proposal_result.get("order_submitted") is not False
                ):
                    reason = (
                        proposal_result.get("reason")
                        or proposal_result.get("message")
                        or "Proposal was not approved."
                        if isinstance(proposal_result, dict)
                        else "Invalid proposal response."
                    )
                    record["reason"] = str(reason)
                    results.append(record)
                    continue

                preflight_result = self.executor.preflight_proposal(
                    proposal_result
                )

                if (
                    not isinstance(preflight_result, dict)
                    or preflight_result.get("status") != "PREFLIGHT_PASSED"
                    or preflight_result.get("order_submitted") is not False
                ):
                    reason = (
                        preflight_result.get("reason")
                        or preflight_result.get("message")
                        or "Broker preflight did not pass."
                        if isinstance(preflight_result, dict)
                        else "Invalid preflight response."
                    )
                    record["reason"] = str(reason)
                    results.append(record)
                    continue

                proposal = preflight_result.get("proposal")
                preflight = preflight_result.get("preflight")
                request = (
                    preflight.get("request")
                    if isinstance(preflight, dict)
                    else None
                )

                if not isinstance(proposal, dict) or not isinstance(request, dict):
                    record["reason"] = (
                        "Preflight response is missing its proposal or request."
                    )
                    results.append(record)
                    continue

                if proposal.get("symbol") != symbol:
                    record["reason"] = (
                        "Preflight proposal symbol does not match scanned symbol."
                    )
                    results.append(record)
                    continue

                ratio = self._calculate_reward_risk(proposal, request)

                if (
                    ratio is None
                    or ratio < self.executor.MIN_REWARD_RISK_RATIO
                ):
                    record["reason"] = (
                        "Validated reward-to-risk ratio is invalid or below "
                        f"{self.executor.MIN_REWARD_RISK_RATIO}:1."
                    )
                    results.append(record)
                    continue

                confidence = self._positive_number(
                    proposal.get("confidence")
                )
                if confidence is None or confidence > 1:
                    confidence = 0.0

                spread = self._positive_number(
                    proposal.get("spread_points")
                )
                if spread is None:
                    spread = float("inf")

                candidate = {
                    "symbol": symbol,
                    "proposal_result": proposal_result,
                    "preflight_result": preflight_result,
                    "reward_risk_ratio": ratio,
                    "confidence": confidence,
                    "spread_points": spread,
                }

                candidates.append(candidate)

                record["status"] = "PREFLIGHT_PASSED"
                record["reason"] = "Validated candidate."
                record["reward_risk_ratio"] = ratio
                record["confidence"] = confidence
                record["spread_points"] = spread
                results.append(record)

            except Exception as exc:
                record["reason"] = (
                    f"{type(exc).__name__}: {exc}"
                )
                results.append(record)

        candidates.sort(
            key=lambda item: (
                -item["reward_risk_ratio"],
                -item["confidence"],
                item["spread_points"],
            )
        )

        selected = candidates[0] if candidates else None

        return {
            "status": "CANDIDATE_SELECTED" if selected else "NO_VALID_TRADE",
            "selected": selected,
            "candidates": candidates,
            "results": results,
            "order_submitted": False,
        }
