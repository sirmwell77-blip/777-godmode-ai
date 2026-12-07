import importlib
import os
import sys
import unittest
from unittest.mock import patch

from sqlalchemy import inspect


class FreshDatabaseBootstrapTests(unittest.TestCase):
    def test_fresh_sqlite_database_creates_paper_and_archive_tables(self):
        sys.modules.pop("app.main", None)
        with patch.dict(os.environ, {"DATABASE_URL": "sqlite:///:memory:", "SESSION_SECRET": "test-only"}):
            module = importlib.import_module("app.main")
            try:
                tables = set(inspect(module.engine).get_table_names())
                self.assertIn("bot_paper_rounds", tables)
                self.assertIn("market_tick_collections", tables)
                self.assertIn("market_archive_ticks", tables)
                self.assertIn("tick_collector_subscriptions", tables)
                self.assertIn("tick_collector_state", tables)
                columns = {item["name"] for item in inspect(module.engine).get_columns("bot_paper_rounds")}
                self.assertTrue({"ask_price", "payout", "currency", "net_profit"}.issubset(columns))
            finally:
                module.engine.dispose()
                sys.modules.pop("app.main", None)


if __name__ == "__main__":
    unittest.main()
