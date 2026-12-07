import unittest
from sqlalchemy import create_engine, text

from app.tick_archive import create_tick_archive_tables, save_tick_collection


class TickArchiveTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        with self.engine.begin() as connection:
            create_tick_archive_tables(connection, "INTEGER PRIMARY KEY AUTOINCREMENT")

    def tearDown(self):
        self.engine.dispose()

    def test_saves_capture_metadata_and_all_ticks(self):
        ticks = [
            {"epoch": 100, "quote": "100.01"},
            {"epoch": 101, "quote": "100.02"},
            {"epoch": 101, "quote": "100.02"},
            {"epoch": 103, "quote": "100.04"},
        ]
        with self.engine.begin() as connection:
            record = save_tick_collection(
                connection, "1HZ100V", ticks, 2,
                "Deriv public ticks_history", "2026-12-07T08:00:00+00:00"
            )
            stored = connection.execute(text(
                "SELECT COUNT(*) FROM market_archive_ticks WHERE collection_id=:id"
            ), {"id": record["collection_id"]}).scalar_one()
        self.assertEqual(record["tick_count"], 4)
        self.assertEqual(record["duplicate_rows"], 1)
        self.assertEqual(stored, 4)
        self.assertEqual(record["start_epoch"], 100)
        self.assertEqual(record["end_epoch"], 103)
        self.assertEqual(len(record["content_sha256"]), 64)
        self.assertFalse(record["independent_session_verified"])

    def test_rejects_out_of_order_ticks(self):
        ticks = [{"epoch": 101, "quote": "100.01"},
                 {"epoch": 100, "quote": "100.02"}]
        with self.engine.begin() as connection:
            with self.assertRaisesRegex(ValueError, "non-decreasing"):
                save_tick_collection(connection, "1HZ100V", ticks, 2, "Deriv", "now")

    def test_rejects_non_finite_or_non_positive_quotes(self):
        for quote in ("NaN", "Infinity", "0", "-1"):
            with self.subTest(quote=quote):
                with self.engine.begin() as connection:
                    with self.assertRaises(ValueError):
                        save_tick_collection(
                            connection, "1HZ100V",
                            [{"epoch": 100, "quote": quote}], 2, "Deriv", "now"
                        )

    def test_rejects_fractional_epoch_and_bad_precision(self):
        with self.engine.begin() as connection:
            with self.assertRaisesRegex(ValueError, "whole Unix seconds"):
                save_tick_collection(
                    connection, "1HZ100V",
                    [{"epoch": 100.5, "quote": "100.01"}], 2, "Deriv", "now"
                )
            with self.assertRaisesRegex(ValueError, "pip precision"):
                save_tick_collection(
                    connection, "1HZ100V",
                    [{"epoch": 100, "quote": "100.01"}], 11, "Deriv", "now"
                )

    def test_each_capture_is_separate_and_hash_is_repeatable(self):
        ticks = [{"epoch": 100, "quote": "100.01"},
                 {"epoch": 101, "quote": "100.02"}]
        with self.engine.begin() as connection:
            first = save_tick_collection(connection, "1HZ100V", ticks, 2, "Deriv", "capture-1")
            second = save_tick_collection(connection, "1HZ100V", ticks, 2, "Deriv", "capture-2")
        self.assertNotEqual(first["collection_id"], second["collection_id"])
        self.assertEqual(first["content_sha256"], second["content_sha256"])


if __name__ == "__main__":
    unittest.main()
