"""
Forex AI Trading Engine using Google Gemini.

The AI analyzes Forex technical indicators and returns a structured
trade decision. It does NOT determine the actual money risked per trade.
Position sizing is handled separately by the deterministic risk engine.
"""

import json
import logging
import math
import os

from google import genai


logger = logging.getLogger(__name__)


class AITradingEngine:
    """AI decision engine for Forex markets."""

    def __init__(self, model_name: str = "gemini-3.6-flash"):
        self.model_name = model_name
        self.client = None

        api_key = (
            os.getenv("GEMINI_API_KEY")
            or os.getenv("GOOGLE_API_KEY")
        )

        if not api_key:
            logger.info(
                "Gemini API key is not configured; using the local "
                "deterministic analysis fallback."
            )
            return

        try:
            self.client = genai.Client(api_key=api_key)
        except Exception as e:
            logger.warning(
                f"Could not initialize Gemini Client automatically: {e}"
            )

    @staticmethod
    def _finite_positive(value):
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return None

        if not math.isfinite(number) or number <= 0:
            return None

        return number

    @staticmethod
    def _safe_float(value, default):
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return default

        return number if math.isfinite(number) else default

    def analyze_market(
        self,
        symbol: str,
        current_price: float,
        indicators_summary: dict,
    ) -> dict:
        """Analyze Forex market conditions and return a decision."""

        price = self._finite_positive(current_price)

        if price is None:
            return self._hold_decision(
                "Invalid current market price.",
                "invalid",
            )

        if not isinstance(indicators_summary, dict):
            return self._hold_decision(
                "Invalid market indicators.",
                "invalid",
            )

        if not self.client:
            return self._fallback_rule_based(
                indicators_summary,
                price,
            )

        prompt = f"""
You are an institutional Forex algorithmic trader and risk manager.

Analyze the following technical market data for the Forex pair
{symbol}.

Current price: {price}

Technical indicators:
- RSI (14): {indicators_summary.get('rsi', 'N/A')}
- EMA 9: {indicators_summary.get('ema_9', 'N/A')}
- EMA 21: {indicators_summary.get('ema_21', 'N/A')}
- EMA 50: {indicators_summary.get('ema_50', 'N/A')}
- MACD Line: {indicators_summary.get('macd', 'N/A')}
- MACD Signal: {indicators_summary.get('macd_signal', 'N/A')}
- MACD Histogram: {indicators_summary.get('macd_hist', 'N/A')}
- Bollinger Upper: {indicators_summary.get('bb_upper', 'N/A')}
- Bollinger Lower: {indicators_summary.get('bb_lower', 'N/A')}
- ATR (14): {indicators_summary.get('atr', 'N/A')}
- Recent Trend: {indicators_summary.get('trend_summary', 'Neutral')}

Forex-specific instructions:
1. Evaluate trend, momentum, volatility and overbought/oversold conditions.
2. BUY means the base currency is expected to strengthen.
3. SELL means the base currency is expected to weaken.
4. HOLD when evidence is insufficient or conflicting.
5. Use ATR to estimate sensible stop-loss and take-profit distances.
6. Account for different Forex pair price scales.
7. Do not recommend excessive leverage.
8. Never determine the actual account money at risk.

Return STRICT JSON only, without markdown or code fences.

Schema:
{{
  "signal": "BUY" | "SELL" | "HOLD",
  "confidence": 0.0,
  "suggested_allocation_pct": 0.01,
  "stop_loss_price": 0.0,
  "take_profit_price": 0.0,
  "risk_reward_ratio": 1.5,
  "rationale": "Concise explanation"
}}
"""

        try:
            response = self.client.models.generate_content(
                model=self.model_name,
                contents=prompt,
            )

            raw_text = response.text

            if not isinstance(raw_text, str) or not raw_text.strip():
                raise ValueError("Gemini returned an empty response.")

            raw_text = raw_text.strip()

            if raw_text.startswith("```json"):
                raw_text = raw_text[7:]

            if raw_text.startswith("```"):
                raw_text = raw_text[3:]

            if raw_text.endswith("```"):
                raw_text = raw_text[:-3]

            data = json.loads(raw_text.strip())

            decision = self._validate_ai_response(
                data,
                symbol,
                price,
            )

            decision["signal_source"] = "gemini"
            return decision

        except Exception as e:
            logger.error("Gemini analysis failed: %s", e)

            decision = self._fallback_rule_based(
                indicators_summary,
                price,
            )

            decision["fallback_reason"] = "gemini_request_or_response_failed"
            return decision

    @staticmethod
    def _hold_decision(reason, source):
        return {
            "signal": "HOLD",
            "confidence": 0.0,
            "suggested_allocation_pct": 0.0,
            "stop_loss_price": 0.0,
            "take_profit_price": 0.0,
            "risk_reward_ratio": 0.0,
            "rationale": reason,
            "signal_source": source,
        }

    def _validate_ai_response(
        self,
        data: dict,
        symbol: str,
        price: float,
    ) -> dict:
        """Validate and normalize an AI response."""

        if not isinstance(data, dict):
            return self._hold_decision(
                "AI response must be a JSON object.",
                "gemini",
            )

        price = self._finite_positive(price)

        if price is None:
            return self._hold_decision(
                "Invalid entry reference price.",
                "gemini",
            )

        signal = str(data.get("signal", "HOLD")).strip().upper()

        if signal not in {"BUY", "SELL", "HOLD"}:
            return self._hold_decision(
                "AI returned an unsupported signal.",
                "gemini",
            )

        confidence = self._safe_float(
            data.get("confidence"),
            -1.0,
        )

        allocation = self._safe_float(
            data.get("suggested_allocation_pct"),
            -1.0,
        )

        risk_reward = self._safe_float(
            data.get("risk_reward_ratio"),
            -1.0,
        )

        stop_loss = self._finite_positive(
            data.get("stop_loss_price")
        )

        take_profit = self._finite_positive(
            data.get("take_profit_price")
        )

        rationale = str(
            data.get("rationale", "No rationale provided.")
        )

        if not 0.0 <= confidence <= 1.0:
            return self._hold_decision(
                "Invalid AI confidence value.",
                "gemini",
            )

        if not 0.01 <= allocation <= 0.05:
            return self._hold_decision(
                "Invalid AI suggested allocation.",
                "gemini",
            )

        if risk_reward <= 0:
            return self._hold_decision(
                "Invalid risk/reward value.",
                "gemini",
            )

        if signal == "HOLD":
            return {
                "signal": "HOLD",
                "confidence": confidence,
                "suggested_allocation_pct": 0.0,
                "stop_loss_price": 0.0,
                "take_profit_price": 0.0,
                "risk_reward_ratio": 0.0,
                "rationale": rationale,
                "signal_source": "gemini",
            }

        if stop_loss is None or take_profit is None:
            return self._hold_decision(
                "Missing or invalid stop-loss/take-profit.",
                "gemini",
            )

        if signal == "BUY":
            if not (stop_loss < price < take_profit):
                return self._hold_decision(
                    "BUY stop-loss or take-profit is invalid.",
                    "gemini",
                )

        elif signal == "SELL":
            if not (take_profit < price < stop_loss):
                return self._hold_decision(
                    "SELL stop-loss or take-profit is invalid.",
                    "gemini",
                )

        return {
            "signal": signal,
            "confidence": confidence,
            "suggested_allocation_pct": allocation,
            "stop_loss_price": stop_loss,
            "take_profit_price": take_profit,
            "risk_reward_ratio": risk_reward,
            "rationale": rationale,
        }

    def _fallback_rule_based(
        self,
        ind: dict,
        price: float,
    ) -> dict:
        """
        Deterministic Forex fallback.
        Uses trend, momentum, RSI and ATR.
        Never places broker orders.
        """

        price = self._finite_positive(price)

        if price is None or not isinstance(ind, dict):
            return self._hold_decision(
                "Invalid fallback market data.",
                "fallback",
            )

        rsi = self._safe_float(ind.get("rsi", 50), 50)
        ema_9 = self._safe_float(ind.get("ema_9", price), price)
        ema_21 = self._safe_float(ind.get("ema_21", price), price)
        ema_50 = self._safe_float(ind.get("ema_50", price), price)
        macd_hist = self._safe_float(ind.get("macd_hist", 0), 0)
        atr = abs(
            self._safe_float(ind.get("atr", price * 0.001),
                             price * 0.001)
        )

        if atr <= 0 or not math.isfinite(atr):
            return self._hold_decision(
                "Invalid ATR; fallback cannot calculate safe levels.",
                "fallback",
            )

        signal = "HOLD"
        confidence = 0.5
        stop_loss = 0.0
        take_profit = 0.0

        bullish_trend = ema_9 > ema_21 > ema_50
        bearish_trend = ema_9 < ema_21 < ema_50
        bullish_momentum = macd_hist > 0
        bearish_momentum = macd_hist < 0

        rationale = (
            "Trend and momentum signals are mixed; fallback remains HOLD."
        )

        if bullish_trend and bullish_momentum:
            signal = "BUY"

            if 45 <= rsi <= 70:
                confidence = 0.82
                rationale = (
                    "Bullish EMA alignment and positive MACD momentum; "
                    "RSI remains below the overbought zone."
                )
            elif rsi > 70:
                confidence = 0.70
                rationale = (
                    "Bullish trend and MACD, but RSI is overbought."
                )
            else:
                confidence = 0.75
                rationale = (
                    "Bullish trend and positive MACD support a BUY."
                )

            stop_loss = price - (2 * atr)
            take_profit = price + (3 * atr)

        elif bearish_trend and bearish_momentum:
            signal = "SELL"

            if 30 <= rsi <= 55:
                confidence = 0.82
                rationale = (
                    "Bearish EMA alignment and negative MACD momentum; "
                    "RSI remains above the oversold zone."
                )
            elif rsi < 30:
                confidence = 0.70
                rationale = (
                    "Bearish trend and MACD, but RSI is oversold."
                )
            else:
                confidence = 0.75
                rationale = (
                    "Bearish trend and negative MACD support a SELL."
                )

            stop_loss = price + (2 * atr)
            take_profit = price - (3 * atr)

        decision = {
            "signal": signal,
            "confidence": confidence,
            "suggested_allocation_pct": 0.05,
            "stop_loss_price": stop_loss,
            "take_profit_price": take_profit,
            "risk_reward_ratio": 1.5,
            "rationale": rationale,
            "signal_source": "fallback",
        }

        if signal == "BUY":
            if not (0 < stop_loss < price < take_profit):
                return self._hold_decision(
                    "Fallback BUY levels failed validation.",
                    "fallback",
                )

        elif signal == "SELL":
            if not (0 < take_profit < price < stop_loss):
                return self._hold_decision(
                    "Fallback SELL levels failed validation.",
                    "fallback",
                )

        return decision