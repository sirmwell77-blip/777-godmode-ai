import importlib
import os
import sys
import unittest
from unittest.mock import patch


class SavedStrategyEditRouteTests(unittest.TestCase):
    def test_private_update_route_is_registered(self):
        sys.modules.pop("app.main", None)
        with patch.dict(os.environ, {"DATABASE_URL": "sqlite:///:memory:", "SESSION_SECRET": "test-only"}):
            module = importlib.import_module("app.main")
            try:
                routes = {
                    (route.path, method)
                    for route in module.app.routes
                    for method in (getattr(route, "methods", None) or set())
                }
                self.assertIn(("/api/bots/{bot_id}", "PUT"), routes)
                self.assertIn(("/api/bots/{bot_id}", "DELETE"), routes)
                self.assertIn(("/api/bots/{bot_id}/digit-scan", "POST"), routes)
                self.assertIn(("/api/bots/{bot_id}/digit-comparison", "POST"), routes)
            finally:
                module.engine.dispose()
                sys.modules.pop("app.main", None)


if __name__ == "__main__":
    unittest.main()
