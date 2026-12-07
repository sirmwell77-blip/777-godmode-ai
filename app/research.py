"""Transparent, research-only signal analysis from closed OHLC candles.

Evidence confidence is a heuristic strength-of-evidence score, NOT a win
probability. Historical win rates are deliberately unavailable until a
contract-specific, out-of-sample backtest has verified outcomes.
"""
from __future__ import annotations

import math
from typing import Any
from datetime import datetime, timezone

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



def backtest_digital_contract(symbol: str, raw_ticks: Any, contract_type: str,
                              expiry_ticks: int = 5, digit: int | None = None,
                              barrier: float | None = None, barrier2: float | None = None,
                              pip_size: int = 2) -> dict[str, Any]:
    """Measure historical tick-path outcomes for one exact Digital contract setup.

    This is an unconditional historical base-rate study, not a predictive model.
    Non-overlapping expiry windows reduce (but do not eliminate) dependence.
    """
    if not isinstance(symbol, str) or not symbol.strip() or len(symbol) > 40:
        raise ValueError("A valid market symbol is required.")
    if contract_type not in DIGITAL_CONTRACTS:
        raise ValueError("Unsupported Digital Options contract.")
    if not isinstance(expiry_ticks, int) or isinstance(expiry_ticks, bool) or not 1 <= expiry_ticks <= 1000:
        raise ValueError("Expiry must be a whole number from 1 to 1000 ticks.")
    if not isinstance(pip_size, int) or isinstance(pip_size, bool) or not 0 <= pip_size <= 10:
        raise ValueError("Invalid market pip precision.")
    if not isinstance(raw_ticks, list):
        raise ValueError("Historical ticks must be supplied as a list.")
    if len(raw_ticks) > 5000:
        raw_ticks = raw_ticks[-5000:]

    from decimal import Decimal, InvalidOperation
    from math import sqrt

    ticks = []
    previous_epoch = -math.inf
    for index, raw in enumerate(raw_ticks):
        if not isinstance(raw, dict):
            raise ValueError(f"Tick {index + 1} must contain epoch and quote.")
        try:
            epoch, quote = float(raw["epoch"]), float(raw["quote"])
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"Tick {index + 1} has missing or invalid epoch/quote.")
        if not math.isfinite(epoch) or not math.isfinite(quote) or quote <= 0:
            raise ValueError(f"Tick {index + 1} contains an invalid value.")
        if epoch < previous_epoch:
            raise ValueError("Ticks must be ordered by non-decreasing epoch.")
        ticks.append({"epoch": epoch, "quote": quote, "raw_quote": str(raw["quote"])})
        previous_epoch = epoch

    if contract_type in {"DIGITMATCH", "DIGITDIFF", "DIGITOVER", "DIGITUNDER"}:
        if not isinstance(digit, int) or isinstance(digit, bool) or not 0 <= digit <= 9:
            raise ValueError("Select a digit or digit barrier from 0 to 9.")
    if contract_type in {"ONETOUCH", "NOTOUCH", "CALL", "PUT"}:
        if barrier is None or not math.isfinite(float(barrier)):
            raise ValueError("Enter the required price barrier for this contract.")
    if contract_type in {"RANGE", "EXPIRYRANGE"}:
        if barrier is None or barrier2 is None or not math.isfinite(float(barrier)) or not math.isfinite(float(barrier2)) or float(barrier) == float(barrier2):
            raise ValueError("Enter two distinct price barriers for this contract.")

    def last_digit(tick):
        try:
            formatted = f"{Decimal(tick['raw_quote']):.{pip_size}f}"
            fractional = formatted.split(".")[1] if "." in formatted else ""
            return int(fractional[-1]) if fractional else 0
        except (InvalidOperation, ValueError):
            return None

    if len(ticks) <= expiry_ticks:
        raise ValueError(f"Need more than {expiry_ticks} ticks to test this expiry.")

    wins = losses = pushes = up_moves = down_moves = 0
    tested = 0
    # Use non-overlapping windows to reduce serial dependence between samples.
    for start in range(0, len(ticks) - expiry_ticks, expiry_ticks):
        entry = ticks[start]["quote"]
        path = [row["quote"] for row in ticks[start + 1:start + expiry_ticks + 1]]
        expiry = path[-1]
        outcome = None

        if contract_type == "UPORDOWN":
            if expiry > entry:
                up_moves += 1
            elif expiry < entry:
                down_moves += 1
            else:
                pushes += 1
            tested += 1
            continue
        elif contract_type == "CALL":
            outcome = "WIN" if expiry > float(barrier) else ("PUSH" if expiry == float(barrier) else "LOSS")
        elif contract_type == "PUT":
            outcome = "WIN" if expiry < float(barrier) else ("PUSH" if expiry == float(barrier) else "LOSS")
        elif contract_type in {"DIGITMATCH", "DIGITDIFF", "DIGITOVER", "DIGITUNDER", "DIGITODD", "DIGITEVEN"}:
            final_digit = last_digit(ticks[start + expiry_ticks])
            if final_digit is None:
                continue
            if contract_type == "DIGITMATCH":
                won = final_digit == digit
            elif contract_type == "DIGITDIFF":
                won = final_digit != digit
            elif contract_type == "DIGITOVER":
                won = final_digit > digit
            elif contract_type == "DIGITUNDER":
                won = final_digit < digit
            elif contract_type == "DIGITODD":
                won = final_digit % 2 == 1
            else:
                won = final_digit % 2 == 0
            outcome = "WIN" if won else "LOSS"
        elif contract_type in {"ONETOUCH", "NOTOUCH"}:
            touched = any((q >= float(barrier) if float(barrier) >= entry else q <= float(barrier)) for q in path)
            won = touched if contract_type == "ONETOUCH" else not touched
            outcome = "WIN" if won else "LOSS"
        elif contract_type in {"RANGE", "EXPIRYRANGE"}:
            low, high = sorted((float(barrier), float(barrier2)))
            stayed_inside = all(low <= q <= high for q in path)
            won = stayed_inside if contract_type == "RANGE" else not stayed_inside
            outcome = "WIN" if won else "LOSS"

        tested += 1
        if outcome == "WIN":
            wins += 1
        elif outcome == "LOSS":
            losses += 1
        elif outcome == "PUSH":
            pushes += 1

    decided = wins + losses
    minimum = 100
    rate = (100.0 * wins / decided) if decided else None
    interval = None
    if decided:
        # Wilson score interval, 95% confidence; descriptive interval only.
        z = 1.96
        p = wins / decided
        denom = 1 + z*z/decided
        centre = (p + z*z/(2*decided)) / denom
        margin = z * sqrt((p*(1-p) + z*z/(4*decided))/decided) / denom
        interval = [round(max(0.0, centre-margin)*100, 2), round(min(1.0, centre+margin)*100, 2)]

    result = {
        "symbol": symbol.strip(), "contract_type": contract_type,
        "expiry_ticks": expiry_ticks, "ticks_supplied": len(ticks),
        "test_windows": tested, "wins": wins, "losses": losses, "pushes": pushes,
        "decided_contracts": decided,
        "historical_win_rate_percent": round(rate, 2) if rate is not None and decided >= minimum else None,
        "confidence_interval_95_percent": interval if decided >= minimum else None,
        "minimum_sample_for_rate": minimum,
        "status": "HISTORICAL BASE RATE ONLY" if decided >= minimum else "INSUFFICIENT SAMPLE — RATE HIDDEN",
        "method": "chronological historical tick replay using non-overlapping expiry windows",
        "sample_start_epoch": ticks[0]["epoch"], "sample_end_epoch": ticks[-1]["epoch"],
        "mode": "research_only",
        "limitations": [
            "This is an unconditional historical outcome frequency, not a prediction of the next contract.",
            "It does not use proposal payout, stake, spread, commission, or execution price; it cannot establish profitability.",
            "Historical ticks are the ticks collected in this browser session, not a multi-day archive.",
            "Non-overlapping windows reduce dependence but do not make market observations independent.",
            "A historical rate is not a guarantee and must not be treated as a future win probability."
        ],
    }
    if contract_type == "UPORDOWN":
        result.update({
            "up_move_frequency_percent": round(100*up_moves/tested, 2) if tested >= minimum else None,
            "down_move_frequency_percent": round(100*down_moves/tested, 2) if tested >= minimum else None,
            "pushes": pushes,
            "historical_win_rate_percent": None,
            "status": "DIRECTIONAL BASE-RATE ONLY" if tested >= minimum else "INSUFFICIENT SAMPLE — RATE HIDDEN",
            "interpretation": "Rise/Fall up/down frequencies are directional base rates, not a strategy win rate."
        })
    if contract_type in {"DIGITMATCH", "DIGITDIFF", "DIGITOVER", "DIGITUNDER"}:
        result["digit"] = digit
    if barrier is not None:
        result["barrier"] = float(barrier)
    if barrier2 is not None:
        result["barrier2"] = float(barrier2)
    result["sample_period_utc"] = {
        "start": datetime.fromtimestamp(ticks[0]["epoch"], timezone.utc).isoformat(),
        "end": datetime.fromtimestamp(ticks[-1]["epoch"], timezone.utc).isoformat()
    }
    return result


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




DIGIT_CONTRACT_TYPES = {"DIGITMATCH", "DIGITDIFF", "DIGITOVER", "DIGITUNDER", "DIGITODD", "DIGITEVEN"}


def _digit_event(contract_type: str, observed: int, digit: int | None) -> bool:
    if contract_type == "DIGITMATCH":
        return observed == digit
    if contract_type == "DIGITDIFF":
        return observed != digit
    if contract_type == "DIGITOVER":
        return observed > digit
    if contract_type == "DIGITUNDER":
        return observed < digit
    if contract_type == "DIGITODD":
        return observed % 2 == 1
    if contract_type == "DIGITEVEN":
        return observed % 2 == 0
    raise ValueError("Unsupported digit contract.")


def _wilson_interval(wins: int, total: int) -> tuple[float, float] | None:
    if total <= 0:
        return None
    z = 1.96
    p = wins / total
    denom = 1 + z*z/total
    centre = (p + z*z/(2*total)) / denom
    margin = z * math.sqrt((p*(1-p) + z*z/(4*total))/total) / denom
    return max(0.0, centre-margin), min(1.0, centre+margin)


def _validated_digit_ticks(raw_ticks: Any, pip_size: int) -> list[dict[str, Any]]:
    from decimal import Decimal, InvalidOperation
    if not isinstance(raw_ticks, list):
        raise ValueError("Historical ticks must be supplied as a list.")
    if len(raw_ticks) > 5000:
        raw_ticks = raw_ticks[-5000:]
    rows = []
    previous_epoch = -math.inf
    for index, raw in enumerate(raw_ticks):
        if not isinstance(raw, dict) or "quote" not in raw:
            raise ValueError(f"Tick {index + 1} must contain a quote.")
        try:
            quote = Decimal(str(raw["quote"]))
            epoch = float(raw.get("epoch", index))
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError(f"Tick {index + 1} has invalid quote or epoch.")
        if not quote.is_finite() or quote <= 0 or not math.isfinite(epoch):
            raise ValueError(f"Tick {index + 1} contains a non-finite or non-positive value.")
        if epoch < previous_epoch:
            raise ValueError("Ticks must be ordered by non-decreasing epoch.")
        formatted = f"{quote:.{pip_size}f}"
        fractional = formatted.split(".")[1] if "." in formatted else ""
        rows.append({"epoch": epoch, "quote": str(raw["quote"]),
                     "digit": int(fractional[-1]) if fractional else 0})
        previous_epoch = epoch
    return rows


def _digit_transition_counts(digits: list[int], expiry_ticks: int, end_index: int):
    from collections import Counter, defaultdict
    by_context = defaultdict(Counter)
    all_targets = Counter()
    for index in range(0, max(0, end_index - expiry_ticks)):
        target = digits[index + expiry_ticks]
        by_context[digits[index]][target] += 1
        all_targets[target] += 1
    return by_context, all_targets


def _digit_model_probability(contract_type: str, digit: int | None,
                             context_counts, baseline_counts):
    context_total = sum(context_counts.values())
    baseline_total = sum(baseline_counts.values())
    if not context_total or not baseline_total:
        return None, None, context_total, baseline_total
    context_wins = sum(n for value, n in context_counts.items()
                       if _digit_event(contract_type, value, digit))
    baseline_wins = sum(n for value, n in baseline_counts.items()
                        if _digit_event(contract_type, value, digit))
    return (context_wins/context_total, baseline_wins/baseline_total,
            context_total, baseline_total)


def analyze_digit_contract(symbol: str, raw_ticks: Any, contract_type: str,
                            expiry_ticks: int, digit: int | None = None,
                            pip_size: int = 2) -> dict[str, Any]:
    """Research candidate from conditional last-digit transitions; never self-certifies."""
    if contract_type not in DIGIT_CONTRACT_TYPES:
        raise ValueError("Unsupported digit contract.")
    if not isinstance(expiry_ticks, int) or isinstance(expiry_ticks, bool) or not 1 <= expiry_ticks <= 1000:
        raise ValueError("Expiry must be a whole number from 1 to 1000 ticks.")
    if not isinstance(pip_size, int) or isinstance(pip_size, bool) or not 0 <= pip_size <= 10:
        raise ValueError("Invalid market pip precision.")
    if contract_type in {"DIGITMATCH", "DIGITDIFF", "DIGITOVER", "DIGITUNDER"}:
        if not isinstance(digit, int) or isinstance(digit, bool) or not 0 <= digit <= 9:
            raise ValueError("Select a digit or digit barrier from 0 to 9.")
    ticks = _validated_digit_ticks(raw_ticks, pip_size)
    result = {
        "signal": "NO TRADE", "contract_type": contract_type,
        "expiry_ticks": expiry_ticks, "ticks_available": len(ticks),
        "estimated_win_probability": None, "win_probability_status": "NOT VALIDATED",
        "historical_win_rate": None, "historical_win_rate_status": "NOT VALIDATED",
        "candidate_status": "INSUFFICIENT HISTORY",
        "model_note": "Collect more timestamped ticks. This engine compares the next expiry digit with the current last digit, using only preceding observations.",
        "evidence": [], "mode": "research_only",
    }
    minimum_ticks = max(300, expiry_ticks + 100)
    if len(ticks) < minimum_ticks:
        result["minimum_ticks_required"] = minimum_ticks
        return result

    digits = [row["digit"] for row in ticks]
    counts, baseline = _digit_transition_counts(digits, expiry_ticks, len(digits))
    context = counts.get(digits[-1], {})
    p_model, p_base, context_n, baseline_n = _digit_model_probability(
        contract_type, digit, context, baseline)
    result.update({
        "current_last_digit": digits[-1], "selected_digit": digit,
        "context_training_transitions": context_n,
        "all_training_transitions": baseline_n,
        "conditional_event_frequency_percent": round(100*p_model, 2) if p_model is not None else None,
        "unconditional_baseline_percent": round(100*p_base, 2) if p_base is not None else None,
        "conditional_confidence_interval_95_percent": (
            [round(100*x, 2) for x in _wilson_interval(
                sum(n for value, n in context.items() if _digit_event(contract_type, value, digit)),
                context_n)] if context_n else None),
        "candidate_status": "CANDIDATE EDGE — OUT-OF-SAMPLE TEST REQUIRED",
        "model_note": "A conditional last-digit transition candidate was measured against the unconditional training baseline. It is not a validated forecast; NO TRADE remains until a separate chronological holdout test confirms an edge.",
        "evidence": [
            f"Current last digit: {digits[-1]}.",
            f"Training transitions for this starting digit: {context_n}.",
            f"Conditional event frequency: {100*p_model:.2f}%." if p_model is not None else "No conditional estimate available.",
            f"Unconditional training baseline: {100*p_base:.2f}%." if p_base is not None else "No baseline available.",
        ],
    })
    lower = _wilson_interval(
        sum(n for value, n in context.items() if _digit_event(contract_type, value, digit)),
        context_n)
    upper_base = _wilson_interval(
        sum(n for value, n in baseline.items() if _digit_event(contract_type, value, digit)),
        baseline_n)
    if context_n < 40 or lower is None or upper_base is None or lower[0] <= upper_base[1] + 0.02:
        result["candidate_status"] = "NO STATISTICALLY CLEAR EDGE"
        result["model_note"] = "The conditional pattern does not clear the minimum support and 95% uncertainty-gap checks. NO TRADE."
    return result


def backtest_digit_strategy(symbol: str, raw_ticks: Any, contract_type: str,
                            expiry_ticks: int, digit: int | None = None,
                            pip_size: int = 2) -> dict[str, Any]:
    """Fixed 70/30 chronological holdout for the conditional digit-transition candidate."""
    if not isinstance(symbol, str) or not symbol.strip() or len(symbol) > 40:
        raise ValueError("A valid market symbol is required.")
    if contract_type not in DIGIT_CONTRACT_TYPES:
        raise ValueError("This holdout engine supports the six digit contract types.")
    if not isinstance(expiry_ticks, int) or isinstance(expiry_ticks, bool) or not 1 <= expiry_ticks <= 1000:
        raise ValueError("Expiry must be a whole number from 1 to 1000 ticks.")
    if not isinstance(pip_size, int) or isinstance(pip_size, bool) or not 0 <= pip_size <= 10:
        raise ValueError("Invalid market pip precision.")
    if contract_type in {"DIGITMATCH", "DIGITDIFF", "DIGITOVER", "DIGITUNDER"}:
        if not isinstance(digit, int) or isinstance(digit, bool) or not 0 <= digit <= 9:
            raise ValueError("Select a digit or digit barrier from 0 to 9.")
    ticks = _validated_digit_ticks(raw_ticks, pip_size)
    if len(ticks) < max(500, expiry_ticks * 10 + 100):
        raise ValueError("At least 500 timestamped ticks are required for the digit holdout test.")
    digits = [row["digit"] for row in ticks]
    split = int(len(digits) * 0.70)
    if split <= expiry_ticks + 100 or len(digits) - split <= expiry_ticks:
        raise ValueError("Not enough training or holdout ticks for this expiry.")

    train_counts, train_baseline = _digit_transition_counts(digits, expiry_ticks, split)
    base_total = sum(train_baseline.values())
    base_wins = sum(n for value, n in train_baseline.items()
                    if _digit_event(contract_type, value, digit))
    base_rate = base_wins/base_total if base_total else None
    base_ci = _wilson_interval(base_wins, base_total)
    wins = losses = skipped = 0
    insufficient_context = no_training_edge = 0
    test_indices = list(range(split, len(digits)-expiry_ticks, expiry_ticks + 1))
    for index in test_indices:
        context = train_counts.get(digits[index], {})
        context_total = sum(context.values())
        if context_total < 40:
            skipped += 1
            insufficient_context += 1
            continue
        context_wins = sum(n for value, n in context.items()
                           if _digit_event(contract_type, value, digit))
        context_ci = _wilson_interval(context_wins, context_total)
        if context_ci is None or base_ci is None or context_ci[0] <= base_ci[1] + 0.02:
            skipped += 1
            no_training_edge += 1
            continue
        observed = digits[index + expiry_ticks]
        if _digit_event(contract_type, observed, digit):
            wins += 1
        else:
            losses += 1

    signals = wins + losses
    rate = wins/signals if signals else None
    test_ci = _wilson_interval(wins, signals)
    validated_edge = bool(
        signals >= 100 and test_ci and base_ci and
        test_ci[0] > base_ci[1] + 0.02
    )
    return {
        "symbol": symbol.strip(), "contract_type": contract_type,
        "expiry_ticks": expiry_ticks, "digit": digit,
        "method": "70% chronological training / 30% unseen holdout; fixed training model; non-overlapping expiry outcomes",
        "training_ticks": split, "holdout_ticks": len(digits)-split,
        "training_baseline_samples": base_total,
        "holdout_windows": len(test_indices),
        "qualified_signals": signals, "signals_tested": signals,
        "skipped_holdout_cases": skipped,
        "skip_reasons": {
            "insufficient_training_context": insufficient_context,
            "training_filter_found_no_edge": no_training_edge,
        },
        "wins": wins, "losses": losses,
        "historical_win_rate_percent": round(100*rate, 2) if rate is not None and signals >= 100 else None,
        "confidence_interval_95_percent": [round(100*x, 2) for x in test_ci] if test_ci and signals >= 100 else None,
        "baseline_win_rate_percent": round(100*base_rate, 2) if base_rate is not None else None,
        "baseline_confidence_interval_95_percent": [round(100*x, 2) for x in base_ci] if base_ci else None,
        "minimum_signals_for_validation": 100,
        "status": "OUT-OF-SAMPLE EDGE DETECTED — REQUIRES FURTHER VALIDATION" if validated_edge
                 else ("NO VALIDATED EDGE" if signals else "NO QUALIFYING SIGNALS IN HOLDOUT"),
        "validated_edge": validated_edge,
        "mode": "research_only",
        "limitations": [
            "A detected edge is a research result, not a guaranteed future win probability.",
            "Only the first 70% is used to fit the conditional digit-transition model; the final 30% is held out.",
            "Payout, proposal price, stake, execution, and expected value are not included.",
            "Walk-forward folds are shown separately; a longer multi-session archive is still required before any forecast percentage is published.",
        ],
    }



def backtest_digit_walk_forward(symbol: str, raw_ticks: Any, contract_type: str,
                                expiry_ticks: int, digit: int | None = None,
                                pip_size: int = 2) -> dict[str, Any]:
    """Three expanding-window, chronological out-of-sample folds for digit strategies."""
    # Reuse the strict input validation and digit extraction from the primary holdout.
    backtest_digit_strategy(symbol, raw_ticks, contract_type, expiry_ticks, digit, pip_size)
    ticks = _validated_digit_ticks(raw_ticks, pip_size)
    digits = [row["digit"] for row in ticks]
    n = len(digits)
    boundaries = [int(n * 0.50), int(n * 0.65), int(n * 0.80), n]
    folds = []
    total_wins = total_losses = total_skipped = total_windows = 0
    total_insufficient = total_no_edge = 0
    for fold_no, (train_end, test_end) in enumerate(zip(boundaries[:-1], boundaries[1:]), 1):
        train_counts, train_baseline = _digit_transition_counts(digits, expiry_ticks, train_end)
        baseline_n = sum(train_baseline.values())
        baseline_wins = sum(count for value, count in train_baseline.items()
                             if _digit_event(contract_type, value, digit))
        baseline_ci = _wilson_interval(baseline_wins, baseline_n)
        wins = losses = skipped = insufficient = no_edge = 0
        windows = list(range(train_end, test_end - expiry_ticks, expiry_ticks + 1))
        for index in windows:
            context = train_counts.get(digits[index], {})
            context_n = sum(context.values())
            if context_n < 40:
                skipped += 1
                insufficient += 1
                continue
            context_wins = sum(count for value, count in context.items()
                               if _digit_event(contract_type, value, digit))
            context_ci = _wilson_interval(context_wins, context_n)
            if context_ci is None or baseline_ci is None or context_ci[0] <= baseline_ci[1] + 0.02:
                skipped += 1
                no_edge += 1
                continue
            if _digit_event(contract_type, digits[index + expiry_ticks], digit):
                wins += 1
            else:
                losses += 1
        signals = wins + losses
        folds.append({
            "fold": fold_no, "training_ticks": train_end,
            "test_ticks": test_end - train_end, "evaluation_windows": len(windows),
            "qualified_signals": signals, "skipped_windows": skipped,
            "wins": wins, "losses": losses,
            "historical_rate_percent": round(100 * wins / signals, 2) if signals >= 100 else None,
            "skip_reasons": {
                "insufficient_training_context": insufficient,
                "training_filter_found_no_edge": no_edge,
            },
        })
        total_wins += wins
        total_losses += losses
        total_skipped += skipped
        total_windows += len(windows)
        total_insufficient += insufficient
        total_no_edge += no_edge
    signals = total_wins + total_losses
    rate = total_wins / signals if signals else None
    ci = _wilson_interval(total_wins, signals)
    # The pooled baseline is the training-only baseline from the final fold.
    final_train_end = boundaries[-2]
    _, final_baseline = _digit_transition_counts(digits, expiry_ticks, final_train_end)
    baseline_n = sum(final_baseline.values())
    baseline_wins = sum(count for value, count in final_baseline.items()
                         if _digit_event(contract_type, value, digit))
    baseline_ci = _wilson_interval(baseline_wins, baseline_n)
    repeated_edge = bool(signals >= 100 and ci and baseline_ci and ci[0] > baseline_ci[1] + 0.02)
    return {
        "method": "three expanding chronological folds (50/15/15/20); each fold trains only on earlier ticks",
        "folds": folds, "evaluation_windows": total_windows,
        "qualified_signals": signals, "skipped_windows": total_skipped,
        "skip_reasons": {
            "insufficient_training_context": total_insufficient,
            "training_filter_found_no_edge": total_no_edge,
        },
        "wins": total_wins, "losses": total_losses,
        "historical_win_rate_percent": round(100 * rate, 2) if rate is not None and signals >= 100 else None,
        "confidence_interval_95_percent": [round(100 * x, 2) for x in ci] if ci and signals >= 100 else None,
        "baseline_win_rate_percent": round(100 * baseline_wins / baseline_n, 2) if baseline_n else None,
        "minimum_signals_for_display": 100,
        "repeated_edge_candidate": repeated_edge,
        "signal": "NO TRADE",
        "status": "REPEATED OUT-OF-SAMPLE CANDIDATE — NEEDS FURTHER VALIDATION" if repeated_edge else "NO REPEATED EDGE — NO TRADE",
        "mode": "research_only",
        "limitations": [
            "These folds reuse one downloaded history and are not independent market sessions.",
            "No payout, proposal price, execution, slippage, or expected value is included.",
            "A repeated historical edge is not a future win probability or a trade recommendation.",
        ],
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
    elif contract_type in DIGIT_CONTRACT_TYPES:
        digit_result = analyze_digit_contract(symbol, ticks, contract_type, expiry_ticks, digit, pip_size)
        result.update(digit_result)
        result["model_note"] = digit_result["model_note"]
        result["evidence"] = digit_result["evidence"]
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

def backtest_higher_lower_strategy(symbol: str, raw_ticks: Any, contract_type: str,
                                   expiry_ticks: int = 5, barrier_offset: float = 0.0,
                                   pip_size: int = 2) -> dict[str, Any]:
    """Chronological holdout test for a simple tick-momentum Higher/Lower strategy.

    The supplied barrier_offset is relative to each historical entry quote, matching
    a fixed relative barrier setup. This is a research proxy, not a live quote replay.
    """
    if not isinstance(symbol, str) or not symbol.strip() or len(symbol) > 40:
        raise ValueError("A valid market symbol is required.")
    if contract_type not in {"CALL", "PUT"}:
        raise ValueError("Higher/Lower strategy supports CALL (Higher) or PUT (Lower).")
    if not isinstance(expiry_ticks, int) or isinstance(expiry_ticks, bool) or not 1 <= expiry_ticks <= 100:
        raise ValueError("Expiry must be a whole number from 1 to 100 ticks.")
    if not isinstance(pip_size, int) or isinstance(pip_size, bool) or not 0 <= pip_size <= 10:
        raise ValueError("Invalid market pip precision.")
    try:
        offset = float(barrier_offset)
    except (TypeError, ValueError):
        raise ValueError("Barrier offset must be numeric.")
    if not math.isfinite(offset):
        raise ValueError("Barrier offset must be finite.")
    if (contract_type == "CALL" and offset < 0) or (contract_type == "PUT" and offset > 0):
        raise ValueError("Barrier offset must be at or above entry for Higher, and at or below entry for Lower.")
    if not isinstance(raw_ticks, list) or len(raw_ticks) > 5000:
        raise ValueError("Supply between 500 and 5000 timestamped ticks.")
    rows = []
    previous = -math.inf
    for i, item in enumerate(raw_ticks):
        if not isinstance(item, dict):
            raise ValueError(f"Tick {i+1} must contain epoch and quote.")
        try:
            epoch, quote = float(item["epoch"]), float(item["quote"])
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"Tick {i+1} has invalid epoch or quote.")
        if not math.isfinite(epoch) or not math.isfinite(quote) or quote <= 0 or epoch < previous:
            raise ValueError("Ticks must have valid positive quotes and non-decreasing timestamps.")
        rows.append((epoch, quote))
        previous = epoch
    if len(rows) < max(500, expiry_ticks * 10 + 100):
        raise ValueError("At least 500 timestamped ticks are required for this holdout test.")

    split = int(len(rows) * 0.70)
    # Momentum lookback is fixed before the holdout is examined.
    lookback = max(2, min(5, expiry_ticks))
    training_momentum = [
        rows[i][1] - rows[i-lookback][1]
        for i in range(lookback, split-expiry_ticks)
    ]
    if len(training_momentum) < 100:
        raise ValueError("Insufficient training history for the momentum threshold.")
    threshold = sorted(abs(x) for x in training_momentum)[int(0.60 * (len(training_momentum)-1))]
    train_wins = train_losses = 0
    for start in range(lookback, split-expiry_ticks):
        momentum = rows[start][1] - rows[start-lookback][1]
        entry, expiry = rows[start][1], rows[start+expiry_ticks][1]
        barrier = entry + offset
        decided = abs(momentum) >= threshold and ((momentum > 0) if contract_type == "CALL" else (momentum < 0))
        if decided:
            won = expiry > barrier if contract_type == "CALL" else expiry < barrier
            if won: train_wins += 1
            else: train_losses += 1
    base_wins = base_losses = 0
    for start in range(split, len(rows)-expiry_ticks, expiry_ticks+1):
        entry, expiry = rows[start][1], rows[start+expiry_ticks][1]
        barrier = entry + offset
        won = expiry > barrier if contract_type == "CALL" else expiry < barrier
        if won: base_wins += 1
        else: base_losses += 1

    wins = losses = skipped = 0
    for start in range(split+lookback, len(rows)-expiry_ticks, expiry_ticks+1):
        momentum = rows[start][1] - rows[start-lookback][1]
        direction_matches = momentum > 0 if contract_type == "CALL" else momentum < 0
        if not direction_matches or abs(momentum) < threshold:
            skipped += 1
            continue
        entry, expiry = rows[start][1], rows[start+expiry_ticks][1]
        barrier = entry + offset
        won = expiry > barrier if contract_type == "CALL" else expiry < barrier
        if won: wins += 1
        else: losses += 1

    def interval(w, n):
        if not n: return None
        z=1.96; p=w/n; d=1+z*z/n
        c=(p+z*z/(2*n))/d
        margin=z*math.sqrt((p*(1-p)+z*z/(4*n))/n)/d
        return [round(max(0,c-margin)*100,2), round(min(1,c+margin)*100,2)]

    signals=wins+losses
    baseline=base_wins+base_losses
    test_ci=interval(wins,signals)
    base_ci=interval(base_wins,baseline)
    edge=bool(signals>=100 and test_ci and base_ci and test_ci[0] > base_ci[1]+2)
    return {
        "symbol":symbol.strip(),"contract_type":contract_type,"expiry_ticks":expiry_ticks,
        "barrier_offset":offset,"lookback_ticks":lookback,
        "training_ticks":split,"holdout_ticks":len(rows)-split,
        "momentum_threshold":round(threshold,10),
        "signals_tested":signals,"skipped_holdout_cases":skipped,
        "wins":wins,"losses":losses,
        "strategy_win_rate_percent":round(100*wins/signals,2) if signals>=100 else None,
        "strategy_confidence_interval_95_percent":test_ci if signals>=100 else None,
        "holdout_baseline_rate_percent":round(100*base_wins/baseline,2) if baseline else None,
        "baseline_confidence_interval_95_percent":base_ci,
        "validated_edge":edge,
        "status":"OUT-OF-SAMPLE EDGE DETECTED — REPEAT VALIDATION" if edge else "NO VALIDATED EDGE",
        "mode":"research_only",
        "limitations":[
            "The first 70% trains a fixed momentum threshold; only the final 30% is scored.",
            "Historical barrier is entry quote plus the supplied relative offset.",
            "This does not replay Deriv proposal prices, payout, commissions, or execution.",
            "A detected edge requires repeated walk-forward and multi-session validation; it is not a future win probability."
        ]
    }



def backtest_digit_archive_sessions(symbol: str, collections: Any,
                                    contract_type: str, expiry_ticks: int,
                                    digit: int | None = None,
                                    pip_size: int = 2) -> dict[str, Any]:
    """Expanding validation across archived, non-overlapping capture windows.

    Each capture is a time window, not proof of an independent market session.
    A test window is scored only against transitions from earlier accepted
    captures. Every capture is kept intact; overlaps are excluded explicitly.
    """
    if not isinstance(symbol, str) or not symbol.strip() or len(symbol) > 40:
        raise ValueError("A valid market symbol is required.")
    if contract_type not in DIGIT_CONTRACT_TYPES:
        raise ValueError("Archive validation currently supports digit contracts only.")
    if not isinstance(expiry_ticks, int) or isinstance(expiry_ticks, bool) or not 1 <= expiry_ticks <= 1000:
        raise ValueError("Expiry must be a whole number from 1 to 1000 ticks.")
    if not isinstance(pip_size, int) or isinstance(pip_size, bool) or not 0 <= pip_size <= 10:
        raise ValueError("Invalid market pip precision.")
    if contract_type in {"DIGITMATCH", "DIGITDIFF", "DIGITOVER", "DIGITUNDER"}:
        if not isinstance(digit, int) or isinstance(digit, bool) or not 0 <= digit <= 9:
            raise ValueError("Select a digit or digit barrier from 0 to 9.")
    if not isinstance(collections, list):
        raise ValueError("Archived collections must be supplied as a list.")

    from collections import Counter, defaultdict
    candidates = []
    excluded = []
    seen_ids = set()
    for item in collections:
        if not isinstance(item, dict):
            excluded.append({"id": None, "reason": "invalid collection metadata"})
            continue
        cid = item.get("id")
        if cid in seen_ids:
            excluded.append({"id": cid, "reason": "duplicate collection id"})
            continue
        seen_ids.add(cid)
        if item.get("symbol") != symbol or item.get("pip_size") != pip_size:
            excluded.append({"id": cid, "reason": "market or pip precision mismatch"})
            continue
        ticks = _validated_digit_ticks(item.get("ticks"), pip_size)
        if len(ticks) < max(100, expiry_ticks + 2):
            excluded.append({"id": cid, "reason": "too few ticks for a test window"})
            continue
        start_epoch, end_epoch = ticks[0]["epoch"], ticks[-1]["epoch"]
        if item.get("start_epoch") is not None and float(item["start_epoch"]) != start_epoch:
            excluded.append({"id": cid, "reason": "metadata start time does not match stored ticks"})
            continue
        if item.get("end_epoch") is not None and float(item["end_epoch"]) != end_epoch:
            excluded.append({"id": cid, "reason": "metadata end time does not match stored ticks"})
            continue
        candidates.append({"id": cid, "start_epoch": start_epoch, "end_epoch": end_epoch,
                           "ticks": ticks, "tick_count": len(ticks)})

    candidates.sort(key=lambda row: (row["start_epoch"], row["end_epoch"], str(row["id"])))
    accepted = []
    last_end = -math.inf
    for item in candidates:
        if item["start_epoch"] <= last_end:
            excluded.append({"id": item["id"], "reason": "overlaps an earlier accepted capture"})
            continue
        accepted.append(item)
        last_end = item["end_epoch"]

    training_context = defaultdict(Counter)
    training_baseline = Counter()
    sessions = []
    pooled_wins = pooled_losses = 0
    for item in accepted:
        digits = [row["digit"] for row in item["ticks"]]
        windows = list(range(0, len(digits) - expiry_ticks, expiry_ticks + 1))
        baseline_n = sum(training_baseline.values())
        baseline_wins = sum(n for value, n in training_baseline.items()
                            if _digit_event(contract_type, value, digit))
        baseline_ci = _wilson_interval(baseline_wins, baseline_n)
        wins = losses = skipped = insufficient = no_edge = 0
        if baseline_n < 100 or baseline_ci is None:
            reason = "insufficient earlier-session training baseline"
            skipped = len(windows)
            insufficient = len(windows)
        else:
            reason = None
            for index in windows:
                context = training_context.get(digits[index], {})
                context_n = sum(context.values())
                if context_n < 40:
                    skipped += 1
                    insufficient += 1
                    continue
                context_wins = sum(n for value, n in context.items()
                                   if _digit_event(contract_type, value, digit))
                context_ci = _wilson_interval(context_wins, context_n)
                if context_ci is None or context_ci[0] <= baseline_ci[1] + 0.02:
                    skipped += 1
                    no_edge += 1
                    continue
                if _digit_event(contract_type, digits[index + expiry_ticks], digit):
                    wins += 1
                else:
                    losses += 1
        signals = wins + losses
        pooled_wins += wins
        pooled_losses += losses
        sessions.append({
            "collection_id": item["id"], "start_epoch": item["start_epoch"],
            "end_epoch": item["end_epoch"], "test_ticks": item["tick_count"],
            "training_capture_count": sum(1 for prior in accepted if prior["end_epoch"] < item["start_epoch"]),
            "training_transitions": baseline_n, "evaluation_windows": len(windows),
            "qualified_signals": signals, "skipped_windows": skipped,
            "wins": wins, "losses": losses,
            "historical_rate_percent": round(100*wins/signals, 2) if signals >= 100 else None,
            "skip_reasons": {"insufficient_training_context": insufficient,
                             "training_filter_found_no_edge": no_edge},
            "status": reason or ("SCORED" if signals else "NO QUALIFYING SIGNALS"),
        })
        # Add transitions from this capture only after scoring it, so no future leakage.
        local_context, local_baseline = _digit_transition_counts(digits, expiry_ticks, len(digits))
        for start_digit, outcomes in local_context.items():
            training_context[start_digit].update(outcomes)
        training_baseline.update(local_baseline)

    total_signals = pooled_wins + pooled_losses
    pooled_rate = round(100 * pooled_wins / total_signals, 2) if total_signals >= 100 else None
    scored_sessions = sum(1 for row in sessions if row["qualified_signals"] > 0)
    return {
        "symbol": symbol, "contract_type": contract_type, "expiry_ticks": expiry_ticks,
        "digit": digit, "method": "expanding archive validation: each capture is tested only against earlier non-overlapping captures",
        "accepted_capture_count": len(accepted), "excluded_capture_count": len(excluded),
        "accepted_collection_ids": [row["id"] for row in accepted],
        "excluded_collections": excluded, "sessions": sessions,
        "scored_session_count": scored_sessions,
        "evaluation_windows": sum(row["evaluation_windows"] for row in sessions),
        "qualified_signals": total_signals,
        "skipped_windows": sum(row["skipped_windows"] for row in sessions),
        "wins": pooled_wins, "losses": pooled_losses,
        "historical_win_rate_percent": pooled_rate,
        "minimum_signals_for_display": 100,
        "signal": "NO TRADE",
        "status": ("INSUFFICIENT ARCHIVE — NEED MORE NON-OVERLAPPING CAPTURES"
                   if len(accepted) < 2 else
                   ("REPEATED CAPTURE EVIDENCE — REQUIRES INDEPENDENT VALIDATION"
                    if scored_sessions >= 2 and total_signals >= 100 else
                    "NO REPEATED EDGE — NO TRADE")),
        "mode": "research_only",
        "limitations": [
            "Archived captures are time-separated data windows, not verified independent market sessions.",
            "Overlapping captures and mismatched market/precision captures are excluded and listed.",
            "Each capture is scored only against earlier accepted captures; its data is added to training only afterward.",
            "A pooled historical rate is descriptive and is hidden below 100 qualified outcomes.",
            "No proposal payout, premium, execution, slippage, or expected value is included.",
            "This validation never produces a trade signal; NO TRADE remains enforced."
        ],
    }

def backtest_digit_probability_validation(symbol: str, raw_ticks: Any, contract_type: str,
                                          expiry_ticks: int, digit: int | None = None,
                                          pip_size: int = 2) -> dict[str, Any]:
    """Score conditional digit-event probabilities against a training-only base-rate forecast.

    Uses expanding chronological folds and proper scoring rules (Brier/log loss).
    It evaluates every eligible expiry window, not just windows selected by the
    model's edge filter. Scores are research diagnostics, never trade signals.
    """
    if not isinstance(symbol, str) or not symbol.strip() or len(symbol) > 40:
        raise ValueError("A valid market symbol is required.")
    if contract_type not in DIGIT_CONTRACT_TYPES:
        raise ValueError("Probability validation supports digit contracts only.")
    if not isinstance(expiry_ticks, int) or isinstance(expiry_ticks, bool) or not 1 <= expiry_ticks <= 1000:
        raise ValueError("Expiry must be a whole number from 1 to 1000 ticks.")
    if not isinstance(pip_size, int) or isinstance(pip_size, bool) or not 0 <= pip_size <= 10:
        raise ValueError("Invalid market pip precision.")
    if contract_type in {"DIGITMATCH", "DIGITDIFF", "DIGITOVER", "DIGITUNDER"}:
        if not isinstance(digit, int) or isinstance(digit, bool) or not 0 <= digit <= 9:
            raise ValueError("Select a digit or digit barrier from 0 to 9.")
    ticks = _validated_digit_ticks(raw_ticks, pip_size)
    if len(ticks) < max(500, expiry_ticks * 10 + 100):
        raise ValueError("At least 500 timestamped ticks are required for probability validation.")
    digits = [row["digit"] for row in ticks]
    n = len(digits)
    boundaries = [int(n * .50), int(n * .65), int(n * .80), n]
    folds = []
    model_brier_sum = base_brier_sum = model_log_sum = base_log_sum = 0.0
    total = skipped = 0
    eps = 1e-9
    for fold_no, (train_end, test_end) in enumerate(zip(boundaries[:-1], boundaries[1:]), 1):
        contexts, baseline_counts = _digit_transition_counts(digits, expiry_ticks, train_end)
        baseline_total = sum(baseline_counts.values())
        baseline_wins = sum(count for value, count in baseline_counts.items()
                            if _digit_event(contract_type, value, digit))
        if baseline_total < 100:
            folds.append({"fold": fold_no, "training_ticks": train_end,
                          "test_ticks": test_end-train_end, "scored_windows": 0,
                          "skipped_windows": max(0, test_end-train_end-expiry_ticks),
                          "status": "INSUFFICIENT BASELINE HISTORY"})
            skipped += max(0, test_end-train_end-expiry_ticks)
            continue
        p_base = baseline_wins / baseline_total
        fold_model = fold_base = fold_model_log = fold_base_log = 0.0
        scored = fold_skipped = 0
        for index in range(train_end, test_end-expiry_ticks, expiry_ticks+1):
            context = contexts.get(digits[index], {})
            context_total = sum(context.values())
            if context_total < 40:
                fold_skipped += 1
                continue
            context_wins = sum(count for value, count in context.items()
                               if _digit_event(contract_type, value, digit))
            p_model = context_wins / context_total
            observed = 1.0 if _digit_event(contract_type, digits[index+expiry_ticks], digit) else 0.0
            fold_model += (p_model-observed) ** 2
            fold_base += (p_base-observed) ** 2
            fold_model_log -= observed*math.log(max(eps,p_model)) + (1-observed)*math.log(max(eps,1-p_model))
            fold_base_log -= observed*math.log(max(eps,p_base)) + (1-observed)*math.log(max(eps,1-p_base))
            scored += 1
        folds.append({
            "fold": fold_no, "training_ticks": train_end, "test_ticks": test_end-train_end,
            "scored_windows": scored, "skipped_windows": fold_skipped,
            "model_brier_score": round(fold_model/scored, 6) if scored else None,
            "baseline_brier_score": round(fold_base/scored, 6) if scored else None,
            "model_log_loss": round(fold_model_log/scored, 6) if scored else None,
            "baseline_log_loss": round(fold_base_log/scored, 6) if scored else None,
            "status": "SCORED" if scored else "NO QUALIFYING CONTEXTS",
        })
        model_brier_sum += fold_model
        base_brier_sum += fold_base
        model_log_sum += fold_model_log
        base_log_sum += fold_base_log
        total += scored
        skipped += fold_skipped
    model_brier = model_brier_sum/total if total else None
    base_brier = base_brier_sum/total if total else None
    model_log = model_log_sum/total if total else None
    base_log = base_log_sum/total if total else None
    improved_folds = sum(1 for row in folds if row.get("model_brier_score") is not None
                         and row["model_brier_score"] < row["baseline_brier_score"])
    skill = (1-model_brier/base_brier) if model_brier is not None and base_brier else None
    sufficient = total >= 300 and improved_folds >= 2 and skill is not None and skill > .01
    return {
        "symbol": symbol.strip(), "contract_type": contract_type, "digit": digit,
        "expiry_ticks": expiry_ticks, "method": "three expanding chronological folds; conditional event probability vs training-only unconditional baseline",
        "folds": folds, "scored_windows": total, "skipped_windows": skipped,
        "model_brier_score": round(model_brier, 6) if model_brier is not None else None,
        "baseline_brier_score": round(base_brier, 6) if base_brier is not None else None,
        "model_log_loss": round(model_log, 6) if model_log is not None else None,
        "baseline_log_loss": round(base_log, 6) if base_log is not None else None,
        "brier_skill_score": round(skill, 6) if skill is not None else None,
        "folds_better_than_baseline": improved_folds,
        "status": "MODEL OUTPERFORMS BASELINE IN THIS SAMPLE — RESEARCH ONLY" if sufficient else "NO RELIABLE IMPROVEMENT OVER BASELINE",
        "signal": "NO TRADE", "estimated_win_probability": None,
        "mode": "research_only",
        "limitations": [
            "Brier score and log loss assess probability forecasts; they are not contract win rates or profitability.",
            "Each fold trains only on earlier ticks; the same downloaded market history is reused across folds.",
            "The unconditional baseline is evaluated on the same eligible windows as the conditional model.",
            "No Deriv proposal payout, stake, spread, slippage, or execution is included.",
            "A better score in this sample does not establish a future edge; NO TRADE remains mandatory.",
        ],
    }


def scan_digit_contracts(symbol: str, raw_ticks: Any, expiry_ticks: int,
                         digit: int | None = None, pip_size: int = 2) -> dict[str, Any]:
    """Run six separate digit-contract diagnostics on the same timestamped tick sample.

    Candidate frequencies are descriptive only. Every contract remains NO TRADE
    until its own unseen holdout and non-overlapping archive validation pass.
    """
    contracts = ("DIGITOVER", "DIGITUNDER", "DIGITMATCH", "DIGITDIFF",
                 "DIGITODD", "DIGITEVEN")
    results = {}
    for contract in contracts:
        target = digit if contract in {"DIGITOVER", "DIGITUNDER", "DIGITMATCH", "DIGITDIFF"} else None
        results[contract] = analyze_digit_contract(
            symbol, raw_ticks, contract, expiry_ticks, target, pip_size
        )
    return {
        "symbol": symbol,
        "expiry_ticks": expiry_ticks,
        "digit_target": digit,
        "contracts_tested": list(contracts),
        "results": results,
        "signal": "NO TRADE",
        "mode": "research_only",
        "estimated_win_probability": None,
        "execution_enabled": False,
        "live_trading_enabled": False,
        "note": "Each contract is evaluated separately against its own event definition. Conditional frequencies are candidate diagnostics, not validated forecasts or contract win probabilities.",
    }
