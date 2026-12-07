import unittest
from datetime import datetime, timezone

from app.research_readiness import assess_market_readiness


def capture(cid, start, end, count=600, pip=2, duplicates=0):
    return {"id":cid,"symbol":"1HZ100V","start_epoch":start,"end_epoch":end,
            "tick_count":count,"pip_size":pip,"duplicate_rows":duplicates}


def ticks(start, count=600, gap_at=None):
    rows=[]
    epoch=start
    for index in range(count):
        if gap_at is not None and index==gap_at:
            epoch+=5
        rows.append({"epoch":epoch,"quote":str(100+index/1000)})
        epoch+=1
    return rows


class ResearchReadinessTests(unittest.TestCase):
    def test_insufficient_history_when_too_few_non_overlapping_captures(self):
        rows=[capture(1,100,699),capture(2,700,1299)]
        result=assess_market_readiness(rows,{1:ticks(100),2:ticks(700)},now=datetime(2026,12,7,tzinfo=timezone.utc))
        self.assertEqual(result["readiness"],"INSUFFICIENT_HISTORY")
        self.assertEqual(result["non_overlapping_capture_count"],2)

    def test_overlapping_capture_is_excluded_from_coverage(self):
        rows=[capture(1,100,699),capture(2,500,1099),capture(3,1100,1699)]
        result=assess_market_readiness(rows,{1:ticks(100),2:ticks(500),3:ticks(1100)},now=datetime(2026,12,7,tzinfo=timezone.utc))
        self.assertEqual(result["overlapping_capture_count"],1)
        self.assertEqual(result["excluded_capture_ids"],[2])
        self.assertEqual(result["non_overlapping_tick_count"],1200)
        self.assertEqual(result["readiness"],"INSUFFICIENT_HISTORY")

    def test_clean_minimum_archive_is_ready_only_for_further_research(self):
        rows=[capture(1,100,699),capture(2,700,1299),capture(3,1300,1899)]
        result=assess_market_readiness(rows,{1:ticks(100),2:ticks(700),3:ticks(1300)},now=datetime(2026,12,7,tzinfo=timezone.utc))
        self.assertEqual(result["readiness"],"READY_FOR_FURTHER_RESEARCH")
        self.assertFalse(result["live_trading_enabled"])
        self.assertTrue(any("not verified independent" in x for x in result["limitations"]))

    def test_precision_mismatch_requires_quality_review(self):
        rows=[capture(1,100,699,pip=2),capture(2,700,1299,pip=3),capture(3,1300,1899,pip=2)]
        result=assess_market_readiness(rows,{1:ticks(100),2:ticks(700),3:ticks(1300)},now=datetime(2026,12,7,tzinfo=timezone.utc))
        self.assertEqual(result["readiness"],"CHECK_DATA_QUALITY")
        self.assertEqual(result["quote_precisions"],[2,3])

    def test_timestamp_gap_requires_quality_review(self):
        rows=[capture(1,100,699),capture(2,700,1299),capture(3,1300,1899)]
        result=assess_market_readiness(rows,{1:ticks(100,gap_at=30),2:ticks(700),3:ticks(1300)},now=datetime(2026,12,7,tzinfo=timezone.utc))
        self.assertEqual(result["readiness"],"CHECK_DATA_QUALITY")
        self.assertEqual(result["timestamp_gap_count"],1)

    def test_stale_active_collector_is_flagged(self):
        rows=[capture(1,100,699),capture(2,700,1299),capture(3,1300,1899)]
        collector={"status":"RUNNING","last_tick_at":"2026-12-07T00:00:00+00:00","reconnects":2}
        result=assess_market_readiness(rows,{1:ticks(100),2:ticks(700),3:ticks(1300)},collector,
            now=datetime(2026,12,7,1,0,tzinfo=timezone.utc))
        self.assertEqual(result["readiness"],"CHECK_DATA_QUALITY")
        self.assertTrue(result["collector"]["stale"])


if __name__ == "__main__":
    unittest.main()
