import unittest

from app.research import analyze_candles, backtest_directional_proxy, analyze_digital_contract, backtest_digital_contract, analyze_digit_contract, backtest_digit_strategy, backtest_higher_lower_strategy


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


    def test_digital_rise_fall_uses_directional_engine(self):
        rows = candles_from_closes([100 + i for i in range(40)])
        result = analyze_digital_contract("TEST", rows, [], "UPORDOWN", 5)
        self.assertEqual(result["signal"], "UP")
        self.assertEqual(result["contract_type"], "UPORDOWN")

    def test_digit_contract_uses_conditional_engine_without_claiming_probability(self):
        rows = candles_from_closes([100 + i * 0.01 for i in range(40)])
        ticks = [{"epoch": i, "quote": f"100.0{i % 10}"} for i in range(1000)]
        result = analyze_digital_contract("TEST", rows, ticks, "DIGITMATCH", 5, digit=5, pip_size=2)
        self.assertEqual(result["signal"], "NO TRADE")
        self.assertEqual(result["ticks_available"], 1000)
        self.assertIsNone(result["estimated_win_probability"])
        self.assertIn("candidate_status", result)

    def test_touch_requires_barrier_and_never_claims_probability(self):
        rows = candles_from_closes([100 + i * 0.1 for i in range(40)])
        result = analyze_digital_contract("TEST", rows, [], "ONETOUCH", 5)
        self.assertEqual(result["signal"], "NO TRADE")
        self.assertIn("barrier", result["model_note"].lower())
        self.assertIsNone(result["estimated_win_probability"])

    def test_range_contract_requires_two_distinct_barriers(self):
        rows = candles_from_closes([100 + i * 0.1 for i in range(40)])
        result = analyze_digital_contract("TEST", rows, [], "RANGE", 5, barrier=99, barrier2=105)
        self.assertTrue(result["inside_range"])
        self.assertEqual(result["signal"], "NO TRADE")

    def test_digit_engine_requires_sufficient_ticks(self):
        rows = candles_from_closes([100 + i * 0.1 for i in range(40)])
        ticks = [{"quote": "100.01"}] * 20
        result = analyze_digital_contract("TEST", rows, ticks, "DIGITOVER", 5, digit=5)
        self.assertEqual(result["signal"], "NO TRADE")
        self.assertIn("timestamped ticks", result["model_note"])

    def test_invalid_digital_contract_is_rejected(self):
        rows = candles_from_closes([100 + i * 0.1 for i in range(40)])
        with self.assertRaisesRegex(ValueError, "Unsupported Digital"):
            analyze_digital_contract("TEST", rows, [], "NOT_A_CONTRACT")


    def test_digital_tick_backtest_reports_contract_specific_historical_rate(self):
        ticks = [{"epoch": i, "quote": "100.01"} for i in range(201)]
        result = backtest_digital_contract("TEST", ticks, "DIGITODD", 1, pip_size=2)
        self.assertEqual(result["status"], "HISTORICAL BASE RATE ONLY")
        self.assertEqual(result["wins"], 200)
        self.assertEqual(result["losses"], 0)
        self.assertEqual(result["historical_win_rate_percent"], 100.0)
        self.assertEqual(result["minimum_sample_for_rate"], 100)
        self.assertIn("not a prediction", " ".join(result["limitations"]).lower())

    def test_digital_tick_backtest_hides_rate_for_small_sample(self):
        ticks = [{"epoch": i, "quote": "100.01"} for i in range(30)]
        result = backtest_digital_contract("TEST", ticks, "DIGITODD", 1, pip_size=2)
        self.assertEqual(result["status"], "INSUFFICIENT SAMPLE — RATE HIDDEN")
        if result["decided_contracts"] < result["minimum_sample_for_rate"]:
            self.assertIsNone(result["historical_win_rate_percent"])
        else:
            self.assertIsNotNone(result["historical_win_rate_percent"])
            self.assertGreaterEqual(result["historical_win_rate_percent"], 0)

    def test_digital_tick_backtest_requires_barrier(self):
        ticks = [{"epoch": i, "quote": "100.01"} for i in range(201)]
        with self.assertRaisesRegex(ValueError, "price barrier"):
            backtest_digital_contract("TEST", ticks, "CALL", 1)

    def test_digital_tick_backtest_rejects_out_of_order_ticks(self):
        ticks = [{"epoch": i, "quote": "100.01"} for i in range(201)]
        ticks[10]["epoch"] = 2
        with self.assertRaisesRegex(ValueError, "non-decreasing"):
            backtest_digital_contract("TEST", ticks, "DIGITODD", 1, pip_size=2)

    def test_rise_fall_reports_directional_base_rates_not_win_rate(self):
        ticks = [{"epoch": i, "quote": str(100 + i)} for i in range(201)]
        result = backtest_digital_contract("TEST", ticks, "UPORDOWN", 1)
        self.assertEqual(result["status"], "DIRECTIONAL BASE-RATE ONLY")
        self.assertEqual(result["up_move_frequency_percent"], 100.0)
        self.assertIsNone(result["historical_win_rate_percent"])




    def test_digit_engine_uses_expiry_specific_conditional_transition_and_stays_no_trade(self):
        rows = [{"epoch": i, "quote": f"100.0{(i % 2)}"} for i in range(1000)]
        result = analyze_digit_contract("TEST", rows, "DIGITMATCH", 1, digit=0, pip_size=2)
        self.assertEqual(result["signal"], "NO TRADE")
        self.assertEqual(result["expiry_ticks"], 1)
        self.assertEqual(result["current_last_digit"], 1)
        self.assertEqual(result["candidate_status"], "CANDIDATE EDGE — OUT-OF-SAMPLE TEST REQUIRED")
        self.assertIsNone(result["estimated_win_probability"])

    def test_digit_engine_requires_adequate_tick_history(self):
        rows = [{"epoch": i, "quote": "100.01"} for i in range(200)]
        result = analyze_digit_contract("TEST", rows, "DIGITODD", 1, pip_size=2)
        self.assertEqual(result["signal"], "NO TRADE")
        self.assertEqual(result["candidate_status"], "INSUFFICIENT HISTORY")

    def test_digit_holdout_uses_unseen_chronological_segment(self):
        rows = [{"epoch": i, "quote": f"100.0{i % 2}"} for i in range(1000)]
        result = backtest_digit_strategy("TEST", rows, "DIGITMATCH", 1, digit=1, pip_size=2)
        self.assertEqual(result["training_ticks"], 700)
        self.assertEqual(result["holdout_ticks"], 300)
        self.assertGreaterEqual(result["signals_tested"], 100)
        self.assertTrue(result["validated_edge"])
        self.assertEqual(result["historical_win_rate_percent"], 100.0)
        self.assertIn("unseen holdout", result["method"])

    def test_digit_holdout_hides_rate_when_signal_sample_is_small(self):
        rows = [{"epoch": i, "quote": f"100.0{i % 10}"} for i in range(500)]
        result = backtest_digit_strategy("TEST", rows, "DIGITMATCH", 1, digit=1, pip_size=1)
        self.assertIsNone(result["historical_win_rate_percent"])
        self.assertFalse(result["validated_edge"])


    def test_higher_lower_holdout_engine_reports_no_edge_on_flat_market(self):
        ticks = [{"epoch": i, "quote": "100.00"} for i in range(800)]
        result = backtest_higher_lower_strategy("TEST", ticks, "CALL", 5, 0.0, 2)
        self.assertEqual(result["status"], "NO VALIDATED EDGE")
        self.assertIsNone(result["strategy_win_rate_percent"])
        self.assertEqual(result["signals_tested"], 0)

    def test_higher_lower_rejects_wrong_barrier_side(self):
        ticks = [{"epoch": i, "quote": str(100 + i * 0.01)} for i in range(800)]
        with self.assertRaisesRegex(ValueError, "Barrier offset"):
            backtest_higher_lower_strategy("TEST", ticks, "CALL", 5, -0.1, 2)

    def test_higher_lower_requires_timestamped_ticks(self):
        with self.assertRaisesRegex(ValueError, "timestamped ticks"):
            backtest_higher_lower_strategy("TEST", [], "PUT", 5, 0.0, 2)


class DigitWalkForwardTests(unittest.TestCase):
    def test_walk_forward_uses_three_ordered_expanding_folds(self):
        from app.research import backtest_digit_walk_forward
        ticks=[{"epoch":i,"quote":f"100.0{i % 2}"} for i in range(1200)]
        result=backtest_digit_walk_forward("TEST",ticks,"DIGITMATCH",1,1,2)
        self.assertEqual(len(result["folds"]),3)
        self.assertEqual([f["fold"] for f in result["folds"]],[1,2,3])
        self.assertEqual(result["evaluation_windows"],
                         sum(f["evaluation_windows"] for f in result["folds"]))
        self.assertEqual(result["qualified_signals"]+result["skipped_windows"],
                         result["evaluation_windows"])
        self.assertEqual(result["mode"],"research_only")
        self.assertEqual(result["signal"],"NO TRADE")
        if result["qualified_signals"] < 100:
            self.assertIsNone(result["historical_win_rate_percent"])
        else:
            self.assertIsNotNone(result["historical_win_rate_percent"])
            self.assertGreaterEqual(result["historical_win_rate_percent"], 0)


if __name__ == "__main__":
    unittest.main()


class DigitHoldoutDiagnosticsTests(unittest.TestCase):
    def test_digit_holdout_reports_windows_separately_from_qualified_signals(self):
        from app.research import backtest_digit_strategy
        # Deterministic, varied digits; the test is about honest sample accounting,
        # not about manufacturing a profitable signal.
        ticks=[{"quote":f"100.{((i * 7 + i // 10) % 100):02d}","epoch":i} for i in range(1200)]
        result=backtest_digit_strategy("1HZ100V",ticks,"DIGITOVER",5,5,2)
        self.assertEqual(result["holdout_windows"],
                         len(range(result["training_ticks"],len(ticks)-5,6)))
        self.assertEqual(result["qualified_signals"],result["signals_tested"])
        self.assertEqual(result["holdout_windows"],
                         result["qualified_signals"]+result["skipped_holdout_cases"])
        self.assertEqual(sum(result["skip_reasons"].values()),
                         result["skipped_holdout_cases"])
        self.assertEqual(result["mode"],"research_only")



class DigitArchiveValidationTests(unittest.TestCase):
    def _ticks(self, start, count=600):
        return [{"epoch":start+i,"quote":f"100.0{i % 2}"} for i in range(count)]

    def test_archive_sessions_exclude_overlaps_and_keep_later_test_separate(self):
        from app.research import backtest_digit_archive_sessions
        captures=[
            {"id":1,"symbol":"TEST","pip_size":2,"start_epoch":0,"end_epoch":599,"ticks":self._ticks(0)},
            {"id":2,"symbol":"TEST","pip_size":2,"start_epoch":500,"end_epoch":1099,"ticks":self._ticks(500)},
            {"id":3,"symbol":"TEST","pip_size":2,"start_epoch":1100,"end_epoch":1699,"ticks":self._ticks(1100)},
        ]
        result=backtest_digit_archive_sessions("TEST",captures,"DIGITMATCH",1,1,2)
        self.assertEqual(result["accepted_collection_ids"],[1,3])
        self.assertEqual(result["excluded_capture_count"],1)
        self.assertEqual(result["excluded_collections"][0]["reason"],"overlaps an earlier accepted capture")
        self.assertEqual(result["sessions"][0]["training_transitions"],0)
        self.assertEqual(result["sessions"][1]["training_capture_count"],1)
        self.assertEqual(result["signal"],"NO TRADE")
        self.assertEqual(result["mode"],"research_only")

    def test_archive_validator_excludes_mismatched_market_and_precision(self):
        from app.research import backtest_digit_archive_sessions
        captures=[
            {"id":1,"symbol":"OTHER","pip_size":2,"ticks":self._ticks(0)},
            {"id":2,"symbol":"TEST","pip_size":3,"ticks":self._ticks(700)},
        ]
        result=backtest_digit_archive_sessions("TEST",captures,"DIGITMATCH",1,1,2)
        self.assertEqual(result["accepted_capture_count"],0)
        self.assertEqual(result["excluded_capture_count"],2)
        self.assertEqual(result["status"],"INSUFFICIENT ARCHIVE — NEED MORE NON-OVERLAPPING CAPTURES")

    def test_archive_validator_hides_rate_below_minimum_sample(self):
        from app.research import backtest_digit_archive_sessions
        captures=[
            {"id":1,"symbol":"TEST","pip_size":2,"ticks":self._ticks(0,120)},
            {"id":2,"symbol":"TEST","pip_size":2,"ticks":self._ticks(200,120)},
        ]
        result=backtest_digit_archive_sessions("TEST",captures,"DIGITMATCH",1,1,2)
        self.assertIsNone(result["historical_win_rate_percent"])
        self.assertEqual(result["signal"],"NO TRADE")

class DigitProbabilityValidationTests(unittest.TestCase):
    def test_probability_validation_scores_model_against_same_window_baseline(self):
        from app.research import backtest_digit_probability_validation
        ticks=[{"epoch":i,"quote":f"100.0{i % 10}"} for i in range(1800)]
        result=backtest_digit_probability_validation("TEST",ticks,"DIGITOVER",5,5,2)
        self.assertEqual(len(result["folds"]),3)
        self.assertGreater(result["scored_windows"],0)
        self.assertEqual(result["signal"],"NO TRADE")
        self.assertIsNone(result["estimated_win_probability"])
        self.assertIsNotNone(result["model_brier_score"])
        self.assertIsNotNone(result["baseline_brier_score"])
        self.assertEqual(result["mode"],"research_only")

    def test_probability_validation_rejects_unsupported_contract(self):
        from app.research import backtest_digit_probability_validation
        ticks=[{"epoch":i,"quote":"100.01"} for i in range(700)]
        with self.assertRaisesRegex(ValueError,"digit contracts only"):
            backtest_digit_probability_validation("TEST",ticks,"CALL",1,pip_size=2)

    def test_probability_validation_requires_large_enough_history(self):
        from app.research import backtest_digit_probability_validation
        ticks=[{"epoch":i,"quote":"100.01"} for i in range(200)]
        with self.assertRaisesRegex(ValueError,"At least 500"):
            backtest_digit_probability_validation("TEST",ticks,"DIGITODD",1,pip_size=2)


class SixDigitContractScannerTests(unittest.TestCase):
    def test_scans_each_digit_contract_separately_and_fails_closed(self):
        from app.research import scan_digit_contracts
        ticks = [{"epoch": i, "quote": f"100.{i % 10:02d}"} for i in range(1600)]
        result = scan_digit_contracts("TEST", ticks, 5, 5, 2)
        expected = {"DIGITOVER", "DIGITUNDER", "DIGITMATCH", "DIGITDIFF", "DIGITODD", "DIGITEVEN"}
        self.assertEqual(set(result["results"]), expected)
        self.assertEqual(set(result["contracts_tested"]), expected)
        self.assertEqual(result["signal"], "NO TRADE")
        self.assertIsNone(result["estimated_win_probability"])
        self.assertFalse(result["execution_enabled"])
        for contract, diagnostic in result["results"].items():
            self.assertEqual(diagnostic["contract_type"], contract)
            self.assertEqual(diagnostic["signal"], "NO TRADE")
            self.assertIsNone(diagnostic["estimated_win_probability"])
            self.assertEqual(diagnostic["expiry_ticks"], 5)
        self.assertIsNone(result["results"]["DIGITODD"]["selected_digit"])
        self.assertIsNone(result["results"]["DIGITEVEN"]["selected_digit"])

    def test_scanner_rejects_missing_digit_barrier_for_barrier_contracts(self):
        from app.research import scan_digit_contracts
        ticks = [{"epoch": i, "quote": "100.01"} for i in range(400)]
        with self.assertRaisesRegex(ValueError, "Select a digit"):
            scan_digit_contracts("TEST", ticks, 2, None, 2)
