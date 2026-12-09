import importlib
import os
import sys
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient


class ApplicationHealthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.modules.pop("app.main", None)
        cls.env = patch.dict(os.environ, {
            "DATABASE_URL": "sqlite:///:memory:",
            "SESSION_SECRET": "health-test-only",
        })
        cls.env.start()
        cls.module = importlib.import_module("app.main")
        cls.client = TestClient(cls.module.app)

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        cls.module.engine.dispose()
        sys.modules.pop("app.main", None)
        cls.env.stop()

    def test_health_is_public_and_confirms_database(self):
        response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["database"], "connected")
        self.assertFalse(payload["live_trading_enabled"])
        self.assertFalse(payload["execution_enabled"])

    def test_health_alias_is_available_for_platform_probes(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["service"], "777 GODMODE AI")

    def test_database_failure_is_reported_without_leaking_details(self):
        with patch.object(self.module.engine, "connect", side_effect=RuntimeError("secret connection string")):
            response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 503)
        payload = response.json()
        self.assertEqual(payload["status"], "degraded")
        self.assertEqual(payload["database"], "unavailable")
        self.assertNotIn("secret", response.text.lower())


if __name__ == "__main__":
    unittest.main()
