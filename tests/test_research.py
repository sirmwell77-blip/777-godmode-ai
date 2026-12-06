import unittest

from app.research import analyze_candles, backtest_directional_proxy


def candles_from_closes(closes):
    rows = []
    for i, close in enumerate(closes):
        rows.append({
            "epoch": i + 1,
            "open": close,
            "high": close + 0.2,
            "low": close - 0.2,
            "close": close,
        })
    return rows


class ResearchEngineTests(unittest.TestCase):
    def test_uptrend_is_evidence_bullish_not_probability(self):
        result = analyze_candles("TEST", candles_from_closes([100 + i for i in range(40)]))
        self.assertEqual(result["bias"], "BULLISH")
        self.assertIn("not a probability", result["evidence_scale"])
        self.assertEqual(result["candles_analysed"], 40)

    def test_flat_market_is_mixed(self):
        result = analyze_candles("TEST", candles_from_closes([100] * 40))
        self.assertEqual(result["bias"], "NEUTRAL / MIXED")
        self.assertEqual(result["evidence_score"], 0)

    def test_requires_minimum_history(self):
        with self.assertRaisesRegex(ValueError, "At least 35"):
            analyze_candles("TEST", candles_from_closes([100] * 34))

    def test_rejects_non_chronological_candles(self):
        rows = candles_from_closes([100] * 35)
        rows[10]["epoch"] = rows[9]["epoch"]
        with self.assertRaisesRegex(ValueError, "strictly increasing"):
            analyze_candles("TEST", rows)

    def test_rejects_invalid_ohlc(self):
        rows = candles_from_closes([100] * 35)
        rows[0]["high"] = 90
        with self.assertRaisesRegex(ValueError, "invalid OHLC"):
            analyze_candles("TEST", rows)

    def test_strong_uptrend_emits_up_signal_but_no_win_probability(self):
        result = analyze_candles("TEST", candles_from_closes([100 + i for i in range(40)]), "digital")
        self.assertEqual(result["signal"], "UP")
        self.assertGreater(result["evidence_confidence"], 0)
        self.assertIsNone(result["estimated_win_probability"])
        self.assertIsNone(result["historical_win_rate"])

    def test_mixed_market_emits_no_trade(self):
        result = analyze_candles("TEST", candles_from_closes([100] * 40), "turbo")
        self.assertEqual(result["signal"], "NO TRADE")
        self.assertEqual(result["evidence_confidence"], 0)

    def test_cfd_stops_without_mt5_integration(self):
        result = analyze_candles("TEST", [], "cfd")
        self.assertEqual(result["signal"], "NO TRADE")
        self.assertIn("MT5", result["reason"])

    def test_rejects_unknown_product(self):
        with self.assertRaisesRegex(ValueError, "Unsupported trading product"):
            analyze_candles("TEST", candles_from_closes([100] * 40), "unknown")


    def test_backtest_uses_holdout_and_reports_directional_proxy_only(self):
        rows = candles_from_closes([100 + i * 0.1 for i in range(120)])
        result = backtest_directional_proxy("TEST", rows, "digital", 5)
        self.assertEqual(result["method"], "chronological walk-forward holdout")
        self.assertEqual(result["training_candles"], 84)
        self.assertGreater(result["out_of_sample_candles"], 0)
        self.assertIn(result["status"], {"INSUFFICIENT SIGNALS", "DIRECTIONAL PROXY ONLY"})
        self.assertIn("does NOT measure actual contract profitability", result["interpretation"])

    def test_backtest_rejects_small_sample(self):
        with self.assertRaisesRegex(ValueError, "At least 80"):
            backtest_directional_proxy("TEST", candles_from_closes([100] * 79), "digital")

    def test_backtest_rejects_cfd(self):
        with self.assertRaisesRegex(ValueError, "five Options"):
            backtest_directional_proxy("TEST", candles_from_closes([100] * 100), "cfd")


if __name__ == "__main__":
    unittest.main()
