import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app.deployer import _friendly_capacity_error, _is_transient_run_error
from app.fabric_client import FabricClient, FabricError


class DeploymentGuidanceTests(unittest.TestCase):
    def test_statement_failure_preserves_diagnostics_without_retry_or_overclaim(self):
        detail = "System_Cancelled_Session_Statements_Failed: KeyError: performance_rank"
        friendly = _friendly_capacity_error(detail)
        self.assertIn("does not identify", friendly)
        self.assertIn("KeyError: performance_rank", friendly)
        self.assertFalse(_is_transient_run_error(detail))
        self.assertNotIn("not a capacity, permission", friendly)

    def test_timeout_does_not_claim_that_remote_job_was_cancelled(self):
        friendly = _friendly_capacity_error("Operation did not finish within 1800s")
        self.assertIn("does not cancel the Fabric job", friendly)
        self.assertIn("before cleanup or retry", friendly)
        self.assertNotIn("was stopped", friendly)

    def test_capacity_guidance_describes_actual_sequential_sessions(self):
        friendly = _friendly_capacity_error("TooManyRequestsForCapacity HTTP 430")
        self.assertIn("fresh Spark session", friendly)
        self.assertNotIn("single, minimal", friendly)
        self.assertNotIn("cancel any", friendly)


class FabricFeatureGuidanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_unavailable_feature_recommends_paid_f2_capacity(self):
        client = FabricClient("test-token")
        response = httpx.Response(403, json={"message": "The feature is not available"})
        try:
            with patch.object(client, "_send", AsyncMock(return_value=response)):
                with self.assertRaises(FabricError) as caught:
                    await client._request("POST", "/workspaces")
        finally:
            await client.close()

        detail = caught.exception.detail
        self.assertIn("paid Fabric F2 or higher (F2+)", detail)
        self.assertIn("Premium Per User (PPU) does not support non-Power BI Fabric items", detail)
        self.assertIn("Trial capacities do not support data agents and some AI features", detail)
        self.assertIn("tenant setting is enabled", detail)
        self.assertNotIn("start a free Fabric trial", detail)


if __name__ == "__main__":
    unittest.main()
