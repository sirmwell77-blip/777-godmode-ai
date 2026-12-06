"""Transparent, research-only technical analysis for OHLC candle sequences.

This module deliberately reports indicator evidence, not calibrated probabilities
or trade instructions. Input candles must be chronological and closed.
"""
from __future__ import annotations

import math
from typing import Any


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
    true_ranges = []
    for i, candle in enumerate(candles):
        previous_close = candles[i - 1]["close"] if i else candle["close"]
        true_ranges.append(max(
            candle["high"] - candle["low"],
            abs(candle["high"] - previous_close),
            abs(candle["low"] - previous_close),
        ))
    value = sum(true_ranges[:period]) / period
    for item in true_ranges[period:]:
        value = ((period - 1) * value + item) / period
    return value


def analyze_candles(symbol: str, raw_candles: Any) -> dict[str, Any]:
    """Return transparent indicator readings from at least 35 closed candles."""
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
    ema_fast = _ema(closes, 12)
    ema_slow = _ema(closes, 26)
    rsi = _rsi(closes, 14)
    atr = _atr(candles, 14)
    last = candles[-1]
    recent_return = (closes[-1] / closes[-6] - 1.0) * 100.0
    atr_pct = (atr / closes[-1]) * 100.0 if closes[-1] else 0.0

    score = 0
    evidence = []
    if ema_fast > ema_slow:
        score += 1
        evidence.append("EMA 12 is above EMA 26 (positive trend structure).")
    elif ema_fast < ema_slow:
        score -= 1
        evidence.append("EMA 12 is below EMA 26 (negative trend structure).")
    else:
        evidence.append("EMA 12 and EMA 26 are aligned.")

    if recent_return > 0.05:
        score += 1
        evidence.append("Five-candle price momentum is positive.")
    elif recent_return < -0.05:
        score -= 1
        evidence.append("Five-candle price momentum is negative.")
    else:
        evidence.append("Five-candle price momentum is muted.")

    if 50 < rsi < 70:
        score += 1
        evidence.append("RSI supports upward momentum without being overbought.")
    elif 30 < rsi < 50:
        score -= 1
        evidence.append("RSI supports downward momentum without being oversold.")
    elif rsi >= 70:
        evidence.append("RSI is elevated; upside may be stretched.")
    else:
        evidence.append("RSI is low; downside may be stretched.")

    if score >= 2:
        bias = "BULLISH"
    elif score <= -2:
        bias = "BEARISH"
    else:
        bias = "NEUTRAL / MIXED"

    if atr_pct >= 1.5:
        volatility = "HIGH"
    elif atr_pct <= 0.25:
        volatility = "LOW"
    else:
        volatility = "MODERATE"

    return {
        "symbol": symbol.strip(),
        "mode": "research_only",
        "bias": bias,
        "evidence_score": score,
        "evidence_scale": "-3 to +3; not a probability",
        "indicators": {
            "ema_12": round(ema_fast, 8),
            "ema_26": round(ema_slow, 8),
            "rsi_14": round(rsi, 2),
            "atr_14": round(atr, 8),
            "atr_percent": round(atr_pct, 4),
            "five_candle_return_percent": round(recent_return, 4),
        },
        "volatility_regime": volatility,
        "last_close": last["close"],
        "candles_analysed": len(candles),
        "evidence": evidence,
        "limitations": [
            "Technical indicators describe past prices and do not predict guaranteed outcomes.",
            "This is not a calibrated win probability or an options entry recommendation.",
            "Validate with out-of-sample testing, execution costs and contract-specific pricing.",
        ],
    }
