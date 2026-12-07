import unittest

from app.paper_engine import evaluate_contract, last_digit, session_stop_reason


class PaperEngineTests(unittest.TestCase):
    def test_last_digit_uses_decimal_precision(self):
        self.assertEqual(last_digit("123.456", 3), 6)
        self.assertEqual(last_digit("123.450", 3), 0)

    def test_digit_over_and_under(self):
        self.assertEqual(evaluate_contract("DIGITOVER", "1", "123.456", target_digit=5, pip_size=3)["outcome"], "WIN")
        self.assertEqual(evaluate_contract("DIGITUNDER", "1", "123.454", target_digit=5, pip_size=3)["outcome"], "WIN")

    def test_digit_match_and_differs(self):
        self.assertEqual(evaluate_contract("DIGITMATCH", "1", "123.456", target_digit=6, pip_size=3)["outcome"], "WIN")
        self.assertEqual(evaluate_contract("DIGITDIFF", "1", "123.456", target_digit=5, pip_size=3)["outcome"], "WIN")

    def test_call_and_put_compare_expiry_to_entry(self):
        self.assertEqual(evaluate_contract("CALL", "100", "101")["outcome"], "WIN")
        self.assertEqual(evaluate_contract("PUT", "100", "99")["outcome"], "WIN")
        self.assertEqual(evaluate_contract("CALL", "100", "100")["outcome"], "LOSS")

    def test_unsupported_direction_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "no direction configured"):
            evaluate_contract("UPORDOWN", "100", "101")

    def test_invalid_precision_rejected(self):
        with self.assertRaises(ValueError):
            last_digit("100.1", 12)

    def test_session_stops_at_take_profit(self):
        self.assertIn("Take-profit", session_stop_reason(3, 3, 3, 3, 10))

    def test_session_stops_at_loss_limit(self):
        self.assertIn("loss limit", session_stop_reason(-3, 3, 3, 5, 10))

    def test_session_stops_at_round_limit(self):
        self.assertIn("Maximum paper rounds", session_stop_reason(0, 5, 3, 3, 5))

    def test_session_continues_inside_limits(self):
        self.assertIsNone(session_stop_reason(1, 2, 3, 3, 5))


if __name__ == "__main__":
    unittest.main()


class PayoutAwarePaperTests(unittest.TestCase):
    def test_win_is_payout_less_ask(self):
        from app.paper_engine import payout_aware_result
        r=payout_aware_result("WIN",1,1.85,1)
        self.assertAlmostEqual(r["net_profit"],0.85)

    def test_loss_is_full_ask_price(self):
        from app.paper_engine import payout_aware_result
        r=payout_aware_result("LOSS",1,1.85,1)
        self.assertAlmostEqual(r["net_profit"],-1)

    def test_result_is_normalized_by_stake(self):
        from app.paper_engine import payout_aware_result
        self.assertAlmostEqual(payout_aware_result("WIN",2,3.5,0.5)["result_r"],3)

    def test_invalid_proposal_is_rejected(self):
        from app.paper_engine import payout_aware_result
        for args in [("WIN",0,1,1),("WIN",2,1,1),("LOSS",1,2,0)]:
            with self.assertRaises(ValueError):payout_aware_result(*args)


class DirectionalHoldoutTests(unittest.TestCase):
    def test_directional_holdout_splits_chronologically_and_hides_small_rate(self):
        from app.paper_engine import backtest_bot_directional_baseline
        ticks=[{"quote":str(100+i),"epoch":i} for i in range(200)]
        result=backtest_bot_directional_baseline("R_100",ticks,"CALL",5,2)
        self.assertEqual(result["training_ticks"],140)
        self.assertEqual(result["holdout_ticks"],60)
        self.assertIsNone(result["historical_win_rate_percent"])
        self.assertEqual(result["signal"],"NO TRADE")
        self.assertFalse(result["strategy_edge_validated"])

    def test_directional_holdout_rejects_bad_order(self):
        from app.paper_engine import backtest_bot_directional_baseline
        ticks=[{"quote":"1","epoch":2},{"quote":"2","epoch":1}]
        with self.assertRaises(ValueError): backtest_bot_directional_baseline("R_100",ticks,"CALL",1,2)

class PayoutEconomicsTests(unittest.TestCase):
    def test_break_even_probability_from_proposal(self):
        from app.paper_engine import payout_economics
        result=payout_economics(1.0,1.85,1.0)
        self.assertAlmostEqual(result["currency_break_even_probability"],1/1.85)
        self.assertAlmostEqual(result["currency_break_even_percent"],54.0541,places=3)
        self.assertAlmostEqual(result["net_profit_if_win"],0.85)
        self.assertAlmostEqual(result["net_profit_if_loss"],-1.0)

    def test_no_unvalidated_expected_value_is_published(self):
        from app.paper_engine import payout_economics
        result=payout_economics(2.0,3.5,2.0)
        self.assertIsNone(result["expected_value"])
        self.assertFalse(result["validated_probability_available"])
        self.assertIn("NOT VALIDATED",result["status"])

    def test_invalid_or_even_money_proposal_rejected(self):
        from app.paper_engine import payout_economics
        for args in [(0,1.5,1),(1,1,1),(1,0,1),(1,2,0),(float("nan"),2,1)]:
            with self.assertRaises(ValueError): payout_economics(*args)

class PayoutHistorySummaryTests(unittest.TestCase):
    def test_pairs_historical_proposal_prices_with_paper_outcomes(self):
        from app.paper_engine import summarize_payout_history
        rows=[{"ask_price":1,"payout":1.85,"net_profit":.85,"stake":1,"outcome":"WIN"},
              {"ask_price":1,"payout":1.85,"net_profit":-1,"stake":1,"outcome":"LOSS"}]*50
        result=summarize_payout_history(rows)
        self.assertEqual(result["sample_count"],100)
        self.assertAlmostEqual(result["observed_win_rate_percent"],50)
        self.assertAlmostEqual(result["break_even_probability_percent"],100/1.85,places=3)
        self.assertAlmostEqual(result["realized_net_profit"],-7.5)
        self.assertIsNone(result["forward_expected_value"])

    def test_hides_rate_and_roi_below_minimum_sample(self):
        from app.paper_engine import summarize_payout_history
        rows=[{"ask_price":1,"payout":2,"net_profit":1,"stake":1,"outcome":"WIN"}]*99
        result=summarize_payout_history(rows)
        self.assertIsNone(result["observed_win_rate_percent"])
        self.assertIsNone(result["realized_roi_percent"])
        self.assertEqual(result["historical_result"],"INSUFFICIENT SAMPLE — RESULT NOT QUALIFIED")

    def test_ignores_invalid_unpaired_rows(self):
        from app.paper_engine import summarize_payout_history
        rows=[{"ask_price":1,"payout":1,"net_profit":0,"stake":1,"outcome":"WIN"}]
        self.assertEqual(summarize_payout_history(rows)["sample_count"],0)

class StrategyHistoryComparisonTests(unittest.TestCase):
    def test_ranks_only_within_matching_market_expiry_currency(self):
        from app.paper_engine import compare_strategy_histories
        records=[]
        for bot_id,name,contract,expiry,net,outcome in [
            (1,"Better","DIGITDIFF",5,.85,"WIN"),
            (2,"Worse","DIGITMATCH",5,-1,"LOSS"),
            (3,"Other expiry","DIGITDIFF",10,.85,"WIN")]:
            for _ in range(100):
                records.append({"bot_id":bot_id,"name":name,"market":"R_100",
                    "contract":contract,"expiry_ticks":expiry,"currency":"USD","stake":1,
                    "ask_price":1,"payout":1.85,"net_profit":net,"outcome":outcome})
        result=compare_strategy_histories(records)
        self.assertEqual(len(result["cohorts"]),2)
        cohort=next(x for x in result["cohorts"] if x["expiry_ticks"]==5)
        self.assertEqual(cohort["qualified_strategy_count"],2)
        ranked=[x for x in cohort["strategies"] if x["rank"] is not None]
        self.assertEqual(ranked[0]["name"],"Better")
        self.assertEqual(ranked[0]["rank"],1)
        self.assertEqual(result["signal"],"NO TRADE")
        self.assertIsNone(result["forward_expected_value"])

    def test_does_not_rank_strategy_below_minimum_sample(self):
        from app.paper_engine import compare_strategy_histories
        rows=[{"bot_id":7,"name":"Small","market":"R_10","contract":"CALL",
            "expiry_ticks":3,"currency":"USD","stake":1,"ask_price":1,
            "payout":2,"net_profit":1,"outcome":"WIN"}]*99
        result=compare_strategy_histories(rows)
        self.assertEqual(result["cohorts"][0]["qualified_strategy_count"],0)
        self.assertIsNone(result["cohorts"][0]["strategies"][0]["rank"])

    def test_currency_and_market_are_separate_cohorts(self):
        from app.paper_engine import compare_strategy_histories
        base={"bot_id":1,"name":"A","market":"R_10","contract":"CALL",
            "expiry_ticks":3,"currency":"USD","stake":1,"ask_price":1,
            "payout":2,"net_profit":1,"outcome":"WIN"}
        rows=[base,{**base,"bot_id":2,"market":"R_25"},{**base,"bot_id":3,"currency":"EUR"}]
        self.assertEqual(len(compare_strategy_histories(rows)["cohorts"]),3)


class PaperEntryGateTests(unittest.TestCase):
    def test_unvalidated_entry_rules_fail_closed(self):
        from app.paper_engine import paper_entry_gate
        result = paper_entry_gate()
        self.assertFalse(result["allowed"])
        self.assertEqual(result["signal"], "NO TRADE")
        self.assertFalse(result["execution_enabled"])
        self.assertFalse(result["live_trading_enabled"])
        self.assertIn("entry-rule notes are descriptive only", result["reason"])


class PayoutAwareHoldoutEvaluationTests(unittest.TestCase):
    def test_calculates_break_even_and_holdout_ev_interval(self):
        from app.paper_engine import payout_aware_holdout_evaluation
        holdout = {"wins":90,"losses":10,"confidence_interval_95_percent":[82.0,95.0]}
        result = payout_aware_holdout_evaluation(holdout,1.0,1.39,1.0)
        self.assertEqual(result["break_even_win_rate_percent"],71.9424)
        self.assertEqual(result["observed_holdout_win_rate_percent"],90.0)
        self.assertGreater(result["holdout_ev_per_contract_at_current_quote"],0)
        self.assertGreater(result["ev_confidence_interval_per_contract"][0],0)
        self.assertIn("POSITIVE HOLDOUT EV",result["status"])
        self.assertIsNone(result["forward_expected_value"])
        self.assertEqual(result["signal"],"NO TRADE")

    def test_uncertainty_interval_crossing_zero_does_not_claim_positive_edge(self):
        from app.paper_engine import payout_aware_holdout_evaluation
        holdout = {"wins":75,"losses":25,"confidence_interval_95_percent":[66.0,82.0]}
        result = payout_aware_holdout_evaluation(holdout,1.0,1.39,1.0)
        self.assertEqual(result["status"],"NO CLEAR PAYOUT-ADJUSTED EDGE")

    def test_hides_holdout_ev_below_minimum_sample(self):
        from app.paper_engine import payout_aware_holdout_evaluation
        result = payout_aware_holdout_evaluation(
            {"wins":90,"losses":9,"confidence_interval_95_percent":[80,96]},1,1.39,1)
        self.assertIsNone(result["observed_holdout_win_rate_percent"])
        self.assertIsNone(result["holdout_ev_per_contract_at_current_quote"])
        self.assertEqual(result["status"],"INSUFFICIENT HOLDOUT SAMPLE")

    def test_rejects_invalid_proposal_values(self):
        from app.paper_engine import payout_aware_holdout_evaluation
        with self.assertRaisesRegex(ValueError,"valid proposal"):
            payout_aware_holdout_evaluation({"wins":50,"losses":50},1,1,1)


class WilsonIntervalTests(unittest.TestCase):
    def test_wilson_interval_is_bounded_and_contains_observed_rate(self):
        from app.paper_engine import wilson_confidence_interval_percent
        low, high = wilson_confidence_interval_percent(60, 40)
        self.assertLess(low, 60.0)
        self.assertGreater(high, 60.0)
        self.assertGreaterEqual(low, 0.0)
        self.assertLessEqual(high, 100.0)

    def test_wilson_interval_requires_valid_counts(self):
        from app.paper_engine import wilson_confidence_interval_percent
        self.assertIsNone(wilson_confidence_interval_percent(0, 0))
        with self.assertRaises(ValueError):
            wilson_confidence_interval_percent(-1, 4)
        with self.assertRaises(ValueError):
            wilson_confidence_interval_percent(1.5, 4)


class ConfiguredExpiryAndBarrierTests(unittest.TestCase):
    def test_call_put_use_same_entry_relative_barrier_threshold(self):
        from app.paper_engine import evaluate_contract
        self.assertEqual(evaluate_contract("CALL","100","100.5",barrier_offset=0.25)["outcome"],"WIN")
        self.assertEqual(evaluate_contract("CALL","100","100.2",barrier_offset=0.25)["outcome"],"LOSS")
        self.assertEqual(evaluate_contract("PUT","100","99.5",barrier_offset=-0.25)["outcome"],"WIN")
        self.assertEqual(evaluate_contract("PUT","100","99.9",barrier_offset=-0.25)["outcome"],"LOSS")

    def test_digit_contract_rejects_directional_barrier_offset(self):
        from app.paper_engine import evaluate_contract
        with self.assertRaisesRegex(ValueError,"not supported for digit contracts"):
            evaluate_contract("DIGITMATCH","100","100.01",target_digit=1,barrier_offset=0.1)

    def test_timed_expiry_resolves_first_tick_at_or_after_target(self):
        from app.paper_engine import backtest_bot_directional_baseline
        ticks=[{"quote":str(100+i),"epoch":i} for i in range(200)]
        result=backtest_bot_directional_baseline("R_100",ticks,"CALL",5,2,"s",2)
        self.assertEqual(result["expiry_value"],5)
        self.assertEqual(result["expiry_unit"],"s")
        self.assertEqual(result["barrier_offset"],2.0)
        self.assertEqual(result["training_windows"],27)
        self.assertEqual(result["holdout_windows"],11)
        self.assertEqual(result["signal"],"NO TRADE")
        self.assertFalse(result["strategy_edge_validated"])

    def test_tick_expiry_remains_backward_compatible(self):
        from app.paper_engine import backtest_bot_directional_baseline
        ticks=[{"quote":str(100+i),"epoch":i} for i in range(200)]
        result=backtest_bot_directional_baseline("R_100",ticks,"CALL",5,2)
        self.assertEqual(result["expiry_ticks"],5)
        self.assertEqual(result["expiry_unit"],"t")

    def test_time_expiry_rejects_unsupported_units_and_bounds(self):
        from app.paper_engine import backtest_bot_directional_baseline
        ticks=[{"quote":str(100+i),"epoch":i} for i in range(200)]
        with self.assertRaisesRegex(ValueError,"Expiry"):
            backtest_bot_directional_baseline("R_100",ticks,"CALL",1,2,"w",0)
        with self.assertRaisesRegex(ValueError,"Expiry"):
            backtest_bot_directional_baseline("R_100",ticks,"CALL",86401,2,"s",0)


class ExpiryCohortComparisonTests(unittest.TestCase):
    def test_tick_and_seconds_expiries_are_never_compared_together(self):
        from app.paper_engine import compare_strategy_histories
        base={"market":"R_100","contract":"CALL","currency":"USD","stake":1,
              "ask_price":1,"payout":2,"net_profit":1,"outcome":"WIN"}
        rows=[
            {**base,"bot_id":1,"name":"Five ticks","expiry_ticks":5,"expiry_unit":"t"},
            {**base,"bot_id":2,"name":"Five seconds","expiry_ticks":5,"expiry_unit":"s"},
            {**base,"bot_id":3,"name":"Five seconds with barrier","expiry_ticks":5,"expiry_unit":"s","barrier_offset":0.1},
        ]
        result=compare_strategy_histories(rows)
        self.assertEqual(len(result["cohorts"]),3)
        self.assertEqual({x["expiry_unit"] for x in result["cohorts"]},{"t","s"})
        self.assertEqual(len({(x["expiry_unit"],x["barrier_offset"]) for x in result["cohorts"]}),3)


class HigherLowerBarrierTests(unittest.TestCase):
    def test_higher_lower_compare_expiry_quote_to_signed_entry_barrier(self):
        from app.paper_engine import evaluate_contract
        self.assertEqual(evaluate_contract("HIGHER","100","100.5",barrier_offset=0.25)["outcome"],"WIN")
        self.assertEqual(evaluate_contract("HIGHER","100","100.2",barrier_offset=0.25)["outcome"],"LOSS")
        self.assertEqual(evaluate_contract("LOWER","100","99.5",barrier_offset=-0.25)["outcome"],"WIN")
        self.assertEqual(evaluate_contract("LOWER","100","99.9",barrier_offset=-0.25)["outcome"],"LOSS")

    def test_higher_lower_require_non_zero_offset_in_runner_and_backtest(self):
        from app.paper_engine import evaluate_contract, backtest_bot_directional_baseline
        with self.assertRaisesRegex(ValueError,"non-zero barrier"):
            evaluate_contract("HIGHER","100","101",barrier_offset=0)
        ticks=[{"quote":str(100+i),"epoch":i} for i in range(200)]
        with self.assertRaisesRegex(ValueError,"non-zero barrier"):
            backtest_bot_directional_baseline("R_100",ticks,"LOWER",5,2,"t",0)

    def test_higher_lower_time_expiry_and_barrier_are_shared_by_backtest(self):
        from app.paper_engine import backtest_bot_directional_baseline
        ticks=[{"quote":str(100+i),"epoch":i} for i in range(200)]
        result=backtest_bot_directional_baseline("R_100",ticks,"HIGHER",5,2,"s",2)
        self.assertEqual(result["expiry_unit"],"s")
        self.assertEqual(result["barrier_offset"],2.0)
        self.assertEqual(result["training_windows"],27)
