"""Transparent, research-only signal analysis from closed OHLC candles.

Evidence confidence is a heuristic strength-of-evidence score, NOT a win
probability. Historical win rates are deliberately unavailable until a
contract-specific, out-of-sample backtest has verified outcomes.
"""
from __future__ import annotations

import math
from typing import Any

SUPPORTED_PRODUCTS = {"digital", "accumulator", "multiplier", "vanilla", "turbo", "cfd"}


def _ema(values: list[float], period: int) -> float:
    alpha = 2.0 / (period + 1.0)
    value = sum(values[:period]) / period
    for item in values[period:]:
        value = alpha * item + (1.0 - alpha) * value
    return value


def _rsi(closes: list[float], period: int = 14) -> float:
    changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(x, 0.0) for x in changes]
    losses = [max(-x, 0.0) for x in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for gain, loss in zip(gains[period:], losses[period:]):
        avg_gain = ((period - 1) * avg_gain + gain) / period
        avg_loss = ((period - 1) * avg_loss + loss) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def _atr(candles: list[dict[str, float]], period: int = 14) -> float:
    ranges = []
    for i, candle in enumerate(candles):
        previous = candles[i - 1]["close"] if i else candle["close"]
        ranges.append(max(candle["high"] - candle["low"],
                          abs(candle["high"] - previous),
                          abs(candle["low"] - previous)))
    value = sum(ranges[:period]) / period
    for item in ranges[period:]:
        value = ((period - 1) * value + item) / period
    return value


def analyze_candles(symbol: str, raw_candles: Any, product: str = "digital") -> dict[str, Any]:
    """Return a directional research signal; never claim a calibrated probability."""
    if not isinstance(product, str) or product not in SUPPORTED_PRODUCTS:
        raise ValueError("Unsupported trading product.")
    if product == "cfd":
        return {
            "symbol": symbol.strip() if isinstance(symbol, str) else "",
            "product": product, "signal": "NO TRADE", "bias": "UNAVAILABLE",
            "evidence_confidence": None, "estimated_win_probability": None,
            "historical_win_rate": None, "historical_win_rate_status": "NOT VALIDATED",
            "reason": "CFD analysis requires an integrated MT5 feed and CFD-specific risk model.",
            "evidence": [], "mode": "research_only",
        }
    if not isinstance(symbol, str) or not symbol.strip() or len(symbol) > 40:
        raise ValueError("A valid market symbol is required.")
    if not isinstance(raw_candles, list) or len(raw_candles) < 35:
        raise ValueError("At least 35 closed candles are required.")
    if len(raw_candles) > 500:
        raise ValueError("A maximum of 500 candles can be analysed.")

    candles: list[dict[str, float]] = []
    previous_epoch = -math.inf
    for index, raw in enumerate(raw_candles):
        if not isinstance(raw, dict):
            raise ValueError(f"Candle {index + 1} must be an object.")
        try:
            epoch = float(raw["epoch"])
            o, h, low, close = (float(raw[k]) for k in ("open", "high", "low", "close"))
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"Candle {index + 1} has missing or invalid OHLC values.")
        if not all(math.isfinite(x) for x in (epoch, o, h, low, close)):
            raise ValueError(f"Candle {index + 1} contains a non-finite value.")
        if epoch <= previous_epoch:
            raise ValueError("Candles must be ordered by strictly increasing epoch.")
        if min(o, h, low, close) <= 0 or h < max(o, close, low) or low > min(o, close, h):
            raise ValueError(f"Candle {index + 1} has an invalid OHLC range.")
        candles.append({"epoch": epoch, "open": o, "high": h, "low": low, "close": close})
        previous_epoch = epoch

    closes = [c["close"] for c in candles]
    fast, slow = _ema(closes, 12), _ema(closes, 26)
    rsi, atr = _rsi(closes, 14), _atr(candles, 14)
    recent_return = (closes[-1] / closes[-6] - 1.0) * 100.0
    atr_pct = atr / closes[-1] * 100.0
    score, evidence = 0, []

    if fast > slow:
        score += 1
        evidence.append("EMA 12 is above EMA 26: positive trend evidence.")
    elif fast < slow:
        score -= 1
        evidence.append("EMA 12 is below EMA 26: negative trend evidence.")
    else:
        evidence.append("EMA 12 and EMA 26 are aligned.")

    if recent_return > 0.05:
        score += 1
        evidence.append("Five-candle momentum is positive.")
    elif recent_return < -0.05:
        score -= 1
        evidence.append("Five-candle momentum is negative.")
    else:
        evidence.append("Five-candle momentum is muted.")

    if 50 < rsi < 70:
        score += 1
        evidence.append("RSI supports upward momentum.")
    elif 30 < rsi < 50:
        score -= 1
        evidence.append("RSI supports downward momentum.")
    elif rsi >= 70:
        evidence.append("RSI is elevated; upside may be stretched.")
    else:
        evidence.append("RSI is low; downside may be stretched.")

    if score >= 2:
        signal, bias = "UP", "BULLISH"
    elif score <= -2:
        signal, bias = "DOWN", "BEARISH"
    else:
        signal, bias = "NO TRADE", "NEUTRAL / MIXED"

    # A transparent heuristic only. It is not a probability of winning.
    confidence = min(86, 50 + abs(score) * 12) if signal != "NO TRADE" else 0
    if atr_pct >= 1.5:
        volatility = "HIGH"
    elif atr_pct <= 0.25:
        volatility = "LOW"
    else:
        volatility = "MODERATE"
    if volatility == "HIGH":
        signal, bias, confidence = "NO TRADE", "HIGH VOLATILITY", 0
        evidence.append("High measured volatility activates the NO TRADE safety filter.")

    return {
        "symbol": symbol.strip(), "product": product, "mode": "research_only",
        "signal": signal, "bias": bias,
        "evidence_score": score, "evidence_scale": "-3 to +3; not a probability",
        "evidence_confidence": confidence,
        "confidence_label": "HEURISTIC EVIDENCE STRENGTH — NOT WIN PROBABILITY",
        "estimated_win_probability": None,
        "historical_win_rate": None,
        "historical_win_rate_status": "NOT VALIDATED — contract-specific out-of-sample testing required",
        "indicators": {
            "ema_12": round(fast, 8), "ema_26": round(slow, 8),
            "rsi_14": round(rsi, 2), "atr_14": round(atr, 8),
            "atr_percent": round(atr_pct, 4),
            "five_candle_return_percent": round(recent_return, 4),
        },
        "volatility_regime": volatility, "last_close": candles[-1]["close"],
        "candles_analysed": len(candles), "evidence": evidence,
        "limitations": [
            "Evidence confidence is a heuristic, not a chance of winning.",
            "No verified win percentage is published until contract-specific out-of-sample tests are completed.",
            "Product payouts, contract rules, expiry, spread and execution costs affect real outcomes.",
            "A signal is research only and does not place an order.",
        ],
    }


def backtest_directional_proxy(symbol: str, raw_candles: Any, product: str,
                               horizon: int = 5) -> dict[str, Any]:
    """Walk-forward directional proxy test; not an actual options payoff backtest."""
    if product not in {"digital", "accumulator", "multiplier", "vanilla", "turbo"}:
        raise ValueError("Backtesting is available only for the five Options research products.")
    if not isinstance(horizon, int) or isinstance(horizon, bool) or not 1 <= horizon <= 30:
        raise ValueError("Horizon must be a whole number from 1 to 30 candles.")
    if not isinstance(raw_candles, list) or len(raw_candles) < 80:
        raise ValueError("At least 80 candles are required for a holdout backtest.")
    if len(raw_candles) > 500:
        raise ValueError("A maximum of 500 candles can be backtested.")

    # Reuse strict OHLC and chronology validation without leaking future candles.
    validated = _validated_candles(symbol, raw_candles)
    total = len(validated)
    split = max(60, int(total * 0.70))
    if split + horizon >= total:
        raise ValueError("Not enough out-of-sample candles for this horizon.")

    outcomes = []
    for index in range(split, total - horizon):
        history = validated[max(0, index - 120):index]
        if len(history) < 35:
            continue
        analysis = analyze_candles(symbol, history, product)
        signal = analysis["signal"]
        if signal not in {"UP", "DOWN"}:
            continue
        entry = validated[index]["close"]
        exit_price = validated[index + horizon]["close"]
        if exit_price == entry:
            outcome = "PUSH"
        elif (exit_price > entry and signal == "UP") or (exit_price < entry and signal == "DOWN"):
            outcome = "WIN"
        else:
            outcome = "LOSS"
        outcomes.append({"signal": signal, "outcome": outcome})

    wins = sum(1 for row in outcomes if row["outcome"] == "WIN")
    losses = sum(1 for row in outcomes if row["outcome"] == "LOSS")
    pushes = sum(1 for row in outcomes if row["outcome"] == "PUSH")
    decided = wins + losses
    return {
        "symbol": symbol, "product": product, "method": "chronological walk-forward holdout",
        "training_candles": split, "out_of_sample_candles": total - split,
        "horizon_candles": horizon, "signals_tested": len(outcomes),
        "wins": wins, "losses": losses, "pushes": pushes,
        "directional_win_rate_percent": round(100 * wins / decided, 2) if decided else None,
        "status": "INSUFFICIENT SIGNALS" if decided < 20 else "DIRECTIONAL PROXY ONLY",
        "minimum_sample_for_display": 20,
        "interpretation": (
            "This measures whether the predicted direction matched the future close. "
            "It does NOT measure actual contract profitability, payout, premium, spread, "
            "barrier, volatility decay, or broker execution. Product-specific win rates "
            "must not be inferred from this directional proxy."
        ),
        "mode": "research_only",
    }


def _validated_candles(symbol: str, raw_candles: Any) -> list[dict[str, float]]:
    """Validate candle data once for the backtest and return normalized OHLC."""
    if not isinstance(symbol, str) or not symbol.strip() or len(symbol) > 40:
        raise ValueError("A valid market symbol is required.")
    if not isinstance(raw_candles, list):
        raise ValueError("Candles must be a list.")
    candles = []
    previous_epoch = -math.inf
    for index, raw in enumerate(raw_candles):
        if not isinstance(raw, dict):
            raise ValueError(f"Candle {index + 1} must be an object.")
        try:
            epoch = float(raw["epoch"])
            o, h, low, close = (float(raw[k]) for k in ("open", "high", "low", "close"))
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"Candle {index + 1} has missing or invalid OHLC values.")
        if not all(math.isfinite(x) for x in (epoch, o, h, low, close)):
            raise ValueError(f"Candle {index + 1} contains a non-finite value.")
        if epoch <= previous_epoch:
            raise ValueError("Candles must be ordered by strictly increasing epoch.")
        if min(o, h, low, close) <= 0 or h < max(o, close, low) or low > min(o, close, h):
            raise ValueError(f"Candle {index + 1} has an invalid OHLC range.")
        candles.append({"epoch": epoch, "open": o, "high": h, "low": low, "close": close})
        previous_epoch = epoch
    return candles



DIGITAL_CONTRACTS = {
    "UPORDOWN", "CALL", "PUT", "ONETOUCH", "NOTOUCH",
    "DIGITMATCH", "DIGITDIFF", "DIGITOVER", "DIGITUNDER",
    "DIGITODD", "DIGITEVEN", "RANGE", "EXPIRYRANGE",
}


def analyze_digital_contract(symbol: str, raw_candles: Any, raw_ticks: Any,
                             contract_type: str, expiry_ticks: int = 5,
                             digit: int | None = None, barrier: float | None = None,
                             barrier2: float | None = None, pip_size: int = 2) -> dict[str, Any]:
    """Contract-aware diagnostics. Unsupported/unvalidated edges always remain NO TRADE."""
    if contract_type not in DIGITAL_CONTRACTS:
        raise ValueError("Unsupported Digital Options contract.")
    if not isinstance(expiry_ticks, int) or isinstance(expiry_ticks, bool) or not 1 <= expiry_ticks <= 1000:
        raise ValueError("Expiry must be a whole number from 1 to 1000 ticks.")
    if not isinstance(pip_size, int) or not 0 <= pip_size <= 10:
        raise ValueError("Invalid market pip precision.")
    candles = _validated_candles(symbol, raw_candles)
    if len(candles) < 35:
        raise ValueError("At least 35 completed candles are required.")
    base = analyze_candles(symbol, raw_candles, "digital")
    ticks = raw_ticks if isinstance(raw_ticks, list) else []
    if len(ticks) > 5000:
        ticks = ticks[-5000:]
    clean_ticks = []
    for item in ticks:
        try:
            quote = float(item.get("quote")) if isinstance(item, dict) else float(item)
        except (TypeError, ValueError):
            continue
        if math.isfinite(quote) and quote > 0:
            clean_ticks.append(item if isinstance(item, dict) else {"quote": str(quote)})
    result = {
        "symbol": symbol, "contract_type": contract_type, "contract_name": {
            "UPORDOWN":"Rise / Fall","CALL":"Higher","PUT":"Lower",
            "ONETOUCH":"Touch","NOTOUCH":"No Touch","DIGITMATCH":"Matches",
            "DIGITDIFF":"Differs","DIGITOVER":"Over","DIGITUNDER":"Under",
            "DIGITODD":"Odd","DIGITEVEN":"Even","RANGE":"Stays Between",
            "EXPIRYRANGE":"Goes Outside",
        }[contract_type],
        "signal": "NO TRADE", "bias": "CONTRACT-SPECIFIC EVIDENCE ONLY",
        "expiry_ticks": expiry_ticks, "candles_analysed": len(candles),
        "ticks_available": len(clean_ticks), "evidence_confidence": None,
        "estimated_win_probability": None, "historical_win_rate": None,
        "evidence": [], "mode": "research_only",
    }
    if contract_type == "UPORDOWN":
        result.update({"signal": base["signal"], "bias": base["bias"],
                       "evidence_confidence": base["evidence_confidence"],
                       "evidence": base["evidence"],
                       "model_note": "Directional candle model; not a calibrated contract win probability."})
    elif contract_type in {"CALL", "PUT"}:
        if barrier is None or not math.isfinite(float(barrier)):
            result["model_note"] = "Enter the contract's price barrier to evaluate Higher/Lower. No barrier was supplied."
        else:
            last = candles[-1]["close"]
            distance = float(barrier) - last
            atr = base["indicators"]["atr_14"]
            result["barrier"] = float(barrier)
            result["barrier_distance"] = round(distance, 8)
            result["barrier_distance_atr"] = round(distance / atr, 3) if atr else None
            aligned = (contract_type == "CALL" and base["signal"] == "UP" and last >= float(barrier)) or (contract_type == "PUT" and base["signal"] == "DOWN" and last <= float(barrier))
            result["signal"] = "NO TRADE"
            result["model_note"] = "Barrier distance and trend are shown as diagnostics only. A validated expiry-specific Higher/Lower model is not yet available."
            result["evidence"] = base["evidence"] + [f"Current close is {abs(distance):.8g} from the selected barrier; trend alignment={bool(aligned)}."]
    elif contract_type in {"DIGITMATCH","DIGITDIFF","DIGITOVER","DIGITUNDER","DIGITODD","DIGITEVEN"}:
        if len(clean_ticks) < 100:
            result["model_note"] = "Collect at least 100 recent ticks before digit-frequency diagnostics are available."
        else:
            from collections import Counter
            from decimal import Decimal, InvalidOperation
            digits = []
            for item in clean_ticks:
                raw = str(item.get("quote", ""))
                try:
                    formatted = f"{Decimal(raw):.{pip_size}f}"
                    fractional = formatted.split(".")[1] if "." in formatted else formatted
                    digits.append(int(fractional[-1]) if fractional else 0)
                except (InvalidOperation, ValueError):
                    continue
            counts = Counter(digits)
            observed = {str(i): counts.get(i, 0) for i in range(10)}
            result["digit_distribution"] = observed
            result["digit_sample_size"] = len(digits)
            result["selected_digit"] = digit
            result["model_note"] = "Observed last-digit frequencies are descriptive, not predictive. Digit contracts remain NO TRADE until a validated, statistically significant out-of-sample model exists."
            result["evidence"] = [f"Digit {i}: {counts.get(i, 0)} of {len(digits)} ticks ({100*counts.get(i, 0)/len(digits):.2f}%)." for i in range(10)]
            if contract_type in {"DIGITMATCH","DIGITDIFF"}:
                if digit is None or isinstance(digit, bool) or not 0 <= digit <= 9:
                    raise ValueError("Select a target digit from 0 to 9.")
                result["observed_target_frequency_percent"] = round(100*counts.get(digit, 0)/len(digits), 2)
            elif contract_type in {"DIGITOVER","DIGITUNDER"}:
                if digit is None or isinstance(digit, bool) or not 0 <= digit <= 9:
                    raise ValueError("Select a digit barrier from 0 to 9.")
                n = sum(v for k,v in counts.items() if (k > digit if contract_type=="DIGITOVER" else k < digit))
                result["observed_condition_frequency_percent"] = round(100*n/len(digits), 2)
            else:
                n = sum(v for k,v in counts.items() if (k % 2 == 0 if contract_type=="DIGITEVEN" else k % 2 == 1))
                result["observed_condition_frequency_percent"] = round(100*n/len(digits), 2)
    elif contract_type in {"ONETOUCH","NOTOUCH"}:
        if barrier is None or not math.isfinite(float(barrier)):
            result["model_note"] = "Enter a price barrier to calculate its distance from the current market."
        else:
            last = candles[-1]["close"]
            atr = base["indicators"]["atr_14"]
            distance = abs(float(barrier)-last)
            result.update({"barrier":float(barrier),"barrier_distance":round(distance,8),
                           "barrier_distance_atr":round(distance/atr,3) if atr else None,
                           "atr_14":atr,"volatility_regime":base["volatility_regime"]})
            result["model_note"] = "Barrier distance and ATR are risk diagnostics, not a Touch/No Touch probability. No validated touch-path model is available; NO TRADE."
    elif contract_type in {"RANGE","EXPIRYRANGE"}:
        if barrier is None or barrier2 is None or not math.isfinite(float(barrier)) or not math.isfinite(float(barrier2)) or float(barrier)==float(barrier2):
            result["model_note"] = "Enter two distinct price barriers to inspect the selected range."
        else:
            low, high = sorted((float(barrier),float(barrier2)))
            last = candles[-1]["close"]
            result.update({"lower_barrier":low,"upper_barrier":high,
                           "inside_range":low <= last <= high,
                           "distance_to_nearest_edge":round(min(abs(last-low),abs(high-last)),8),
                           "atr_14":base["indicators"]["atr_14"]})
            result["model_note"] = "Current range position is descriptive only. No validated expiry-path probability model exists; NO TRADE."
    result["limitations"] = [
        "NO TRADE is intentional until the selected contract has a validated model.",
        "Observed frequencies and evidence scores are not winning probabilities.",
        "No live order is placed by this research endpoint.",
    ]
    return result
