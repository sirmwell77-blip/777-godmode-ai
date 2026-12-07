import unittest

from app.tick_collector import complete_batch_prefix, assess_tick_quality


class TickCollectorBatchTests(unittest.TestCase):
    def test_full_batch_flushes_only_when_next_epoch_is_later(self):
        rows = [{"epoch": i // 2, "quote": str(100 + i)} for i in range(5000)]
        # Last archived epoch is 2499; next epoch 2500 begins a new time window.
        batch, remainder = complete_batch_prefix(rows, 2500)
        self.assertEqual(len(batch), 5000)
        self.assertEqual(remainder, [])

    def test_same_second_boundary_does_not_split_overlapping_windows(self):
        rows = [{"epoch": 100, "quote": str(100 + i)} for i in range(5000)]
        batch, remainder = complete_batch_prefix(rows, 100)
        self.assertEqual(batch, [])
        self.assertEqual(len(remainder), 5000)

    def test_incomplete_batch_is_retained(self):
        rows = [{"epoch": i, "quote": str(100 + i)} for i in range(4999)]
        batch, remainder = complete_batch_prefix(rows, 5000)
        self.assertEqual(batch, [])
        self.assertEqual(remainder, rows)

    def test_quality_flags_adjacent_duplicate_ticks(self):
        result=assess_tick_quality([
            {"epoch":1,"quote":"100.1"},
            {"epoch":1,"quote":"100.1"},
            {"epoch":2,"quote":"100.2"},
        ])
        self.assertEqual(result["status"],"CHECK")
        self.assertEqual(result["duplicate_pairs"],1)

    def test_quality_flags_timestamp_gaps(self):
        result=assess_tick_quality([
            {"epoch":1,"quote":"100.1"},
            {"epoch":4,"quote":"100.2"},
        ])
        self.assertEqual(result["gap_count"],1)
        self.assertEqual(result["max_gap_seconds"],3)

    def test_quality_clean_batch(self):
        result=assess_tick_quality([
            {"epoch":1,"quote":"100.1"},
            {"epoch":2,"quote":"100.2"},
        ])
        self.assertEqual(result["status"],"OK")
        self.assertEqual(result["duplicate_pairs"],0)


if __name__ == "__main__":
    unittest.main()
