import unittest

from app.research import analyze_candles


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


if __name__ == "__main__":
    unittest.main()
