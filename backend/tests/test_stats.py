import io
import json
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import analytics
from app.routers.stats import router


class StatsFailureDetailsTests(unittest.TestCase):
    def setUp(self):
        self.error = (
            "Fabric API 403: The feature is not available. "
            + "Deployment diagnostics. " * 30
            + "Final diagnostic."
        )
        self.record = {
            "ts": "2026-09-24T12:00:00+00:00",
            "event": "deploy_failed",
            "demo_id": "financial-services",
            "scenario_id": "standard",
            "user": "abcdef123456",
            "email": "private@example.com",
            "error": self.error,
            "failed_step": "create:lakehouse",
        }
        log = self.enterContext(patch.object(analytics, "ANALYTICS_PATH"))
        log.exists.return_value = True
        log.open.side_effect = lambda **kwargs: io.StringIO(json.dumps(self.record) + "\n")
        self.enterContext(patch.dict("os.environ", {"STATS_DETAIL_SECRET": "stats-test-key"}))
        app = FastAPI()
        app.include_router(router)
        self.client = self.enterContext(TestClient(app))

    def test_authorized_dashboard_receives_full_recorded_failure(self):
        response = self.client.get("/api/stats", headers={"X-Stats-Detail": "stats-test-key"})
        self.assertEqual(response.status_code, 200)
        event = response.json()["recent"][0]
        self.assertEqual(event["error"], self.error)
        self.assertEqual(event["failed_step"], "create:lakehouse")
        self.assertNotIn("email", event)
        self.assertEqual(event["user"], "abcdef")

    def test_public_and_incorrect_keys_never_receive_failure_text(self):
        for headers in ({}, {"X-Stats-Detail": "wrong-key"}):
            with self.subTest(headers=headers):
                response = self.client.get("/api/stats", headers=headers)
                self.assertEqual(response.status_code, 200)
                event = response.json()["recent"][0]
                self.assertEqual(event["fault"], "user")
                self.assertNotIn("error", event)
                self.assertNotIn("failed_step", event)
                self.assertNotIn("email", event)

    def test_unconfigured_backend_keeps_failure_text_private(self):
        with patch.dict("os.environ", {"STATS_DETAIL_SECRET": ""}):
            response = self.client.get("/api/stats", headers={"X-Stats-Detail": "stats-test-key"})
        event = response.json()["recent"][0]
        self.assertNotIn("error", event)
        self.assertNotIn("failed_step", event)

    def test_failure_details_do_not_exceed_recording_limit(self):
        self.record["error"] = "diagnostic " * 150
        response = self.client.get("/api/stats", headers={"X-Stats-Detail": "stats-test-key"})
        self.assertEqual(response.json()["recent"][0]["error"], self.record["error"][:1000])


if __name__ == "__main__":
    unittest.main()