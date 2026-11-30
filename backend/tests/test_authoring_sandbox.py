import asyncio
import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from app.authoring import AuthoringError
from app.authoring_sandbox import ARM_SCOPE, SESSION_SCOPE, SessionSandbox

RESOURCE = "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/test/providers/Microsoft.App/sessionPools/testpool"
ENDPOINT = "https://westeurope.dynamicsessions.io/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/test/sessionPools/testpool"
DATA = {"tables": [{"name": "readings", "columns": [{"name": "value", "type": "long"}], "rows": [{"value": 1}]}]}


def safe_pool():
    return {
        "id": RESOURCE, "identity": {"type": "None"},
        "properties": {
            "poolManagementEndpoint": ENDPOINT, "containerType": "PythonLTS",
            "sessionNetworkConfiguration": {"status": "EgressDisabled"},
            "scaleConfiguration": {"maxConcurrentSessions": 5},
            "dynamicPoolConfiguration": {"lifecycleConfiguration": {"lifecycleType": "Timed", "cooldownPeriodInSeconds": 300}},
        },
    }


class SessionSandboxTests(unittest.IsolatedAsyncioTestCase):
    def runner(self, handler):
        self.credential = AsyncMock()
        self.credential.__aenter__.return_value = self.credential
        self.credential.get_token.return_value = SimpleNamespace(token="isolated-runner-test-token")
        return SessionSandbox(ENDPOINT, RESOURCE, credential_factory=lambda: self.credential, transport=httpx.MockTransport(handler))

    async def test_verified_pool_fresh_sessions_and_cleanup(self):
        requests = []

        def handler(request):
            requests.append(request)
            if request.url.host == "management.azure.com":
                return httpx.Response(200, json=safe_pool())
            if request.method == "DELETE":
                return httpx.Response(204)
            self.assertNotIn("isolated-runner-test-token", request.content.decode())
            return httpx.Response(200, json={"properties": {"status": "Success", "stdout": json.dumps(DATA), "stderr": "", "executionResult": "", "executionTimeInMilliseconds": 5}})

        runner = self.runner(handler)
        self.assertEqual((await runner("print('test')")).model_dump(), DATA)
        await runner("print('test')")
        posts = [request for request in requests if request.method == "POST"]
        deletes = [request for request in requests if request.method == "DELETE"]
        self.assertNotEqual(posts[0].url.params["identifier"], posts[1].url.params["identifier"])
        self.assertEqual([request.url.params["identifier"] for request in posts], [request.url.params["identifier"] for request in deletes])
        self.assertEqual([call.args[0] for call in self.credential.get_token.call_args_list], [ARM_SCOPE, SESSION_SCOPE, ARM_SCOPE, SESSION_SCOPE])

    async def test_unsafe_pool_configuration_prevents_execution(self):
        for change in ("egress", "identity", "secrets", "endpoint", "lifetime", "concurrency"):
            pool = copy.deepcopy(safe_pool())
            if change == "egress":
                pool["properties"]["sessionNetworkConfiguration"]["status"] = "EgressEnabled"
            elif change == "identity":
                pool["identity"]["type"] = "SystemAssigned"
            elif change == "secrets":
                pool["properties"]["secrets"] = [{"name": "unexpected"}]
            elif change == "endpoint":
                pool["properties"]["poolManagementEndpoint"] = "https://other.example"
            elif change == "lifetime":
                pool["properties"]["dynamicPoolConfiguration"]["lifecycleConfiguration"]["cooldownPeriodInSeconds"] = 1000
            else:
                pool["properties"]["scaleConfiguration"]["maxConcurrentSessions"] = 20
            requests = []

            def handler(request):
                requests.append(request)
                return httpx.Response(200, json=pool)

            with self.subTest(change=change), self.assertRaises(AuthoringError):
                await self.runner(handler)("print('test')")
            self.assertEqual(len(requests), 1)

    async def test_failed_output_and_cleanup_never_return_data(self):
        for defect in ("stderr", "invalid_json", "schema", "cleanup"):
            deleted = []

            def handler(request):
                if request.url.host == "management.azure.com":
                    return httpx.Response(200, json=safe_pool())
                if request.method == "DELETE":
                    deleted.append(True)
                    return httpx.Response(503, json={"error": {"code": "Unavailable"}}) if defect == "cleanup" else httpx.Response(204)
                output = "not json" if defect == "invalid_json" else json.dumps({} if defect == "schema" else DATA)
                return httpx.Response(200, json={"properties": {"status": "Success", "stdout": output, "stderr": "Failure" if defect == "stderr" else ""}})

            with self.subTest(defect=defect), self.assertRaises(AuthoringError):
                await self.runner(handler)("print('test')")
            self.assertEqual(deleted, [True])

    async def test_incomplete_or_malformed_execution_never_returns_data(self):
        results = [
            {"status": status, "stdout": json.dumps(DATA), "stderr": ""}
            for status in (None, "Running", "Failure")
        ]
        results.extend([None, {"status": "Success", "result": {"stdout": json.dumps(DATA), "stderr": ""}}])
        for properties in results:
            deleted = []

            def handler(request):
                if request.url.host == "management.azure.com":
                    return httpx.Response(200, json=safe_pool())
                if request.method == "DELETE":
                    deleted.append(True)
                    return httpx.Response(204)
                return httpx.Response(200, json={"properties": properties})

            with self.subTest(properties=properties), self.assertRaises(AuthoringError):
                await self.runner(handler)("print('test')")
            self.assertEqual(deleted, [True])

    async def test_execution_failure_diagnostics_do_not_echo_output(self):
        private = "private-execution-output"
        def handler(request):
            if request.url.host == "management.azure.com":
                return httpx.Response(200, json=safe_pool())
            if request.method == "DELETE":
                return httpx.Response(204)
            return httpx.Response(200, json={"properties": {"status": "Failure", "stdout": private, "stderr": private}})
        with self.assertRaises(AuthoringError) as caught:
            await self.runner(handler)("print('test')")
        self.assertIn("status=Failure", caught.exception.detail)
        self.assertIn("stdout=str", caught.exception.detail)
        self.assertNotIn(private, caught.exception.detail)

    async def test_data_schema_details_survive_hosted_runner_cleanup(self):
        deleted = []
        data = copy.deepcopy(DATA)
        data["tables"][0]["rows"][0] = {"unexpected": "private-row-content"}

        def handler(request):
            if request.url.host == "management.azure.com":
                return httpx.Response(200, json=safe_pool())
            if request.method == "DELETE":
                deleted.append(True)
                return httpx.Response(204)
            return httpx.Response(200, json={"properties": {"status": "Success", "stdout": json.dumps(data), "stderr": ""}})

        with self.assertRaises(AuthoringError) as caught:
            await self.runner(handler)("print('test')")
        self.assertIn("readings row 1", caught.exception.detail)
        self.assertIn("value", caught.exception.detail)
        self.assertIn("unexpected", caught.exception.detail)
        self.assertNotIn("private-row-content", caught.exception.detail)
        self.assertEqual(deleted, [True])

    async def test_cancellation_terminates_the_allocated_session(self):
        started = asyncio.Event()
        hold = asyncio.Event()
        deleted = []

        async def handler(request):
            if request.url.host == "management.azure.com":
                return httpx.Response(200, json=safe_pool())
            if request.method == "DELETE":
                deleted.append(request.url.params["identifier"])
                return httpx.Response(204)
            started.set()
            await hold.wait()

        task = asyncio.create_task(self.runner(handler)("print('test')"))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(len(deleted), 1)

    def test_endpoint_and_production_identity_fail_closed(self):
        for endpoint in (ENDPOINT.replace("https:", "http:"), ENDPOINT + "?redirect=1", ENDPOINT.replace("westeurope.dynamicsessions.io", "attacker.example")):
            with self.subTest(endpoint=endpoint), self.assertRaises(AuthoringError):
                SessionSandbox(endpoint, RESOURCE)
        runner = SessionSandbox(ENDPOINT, RESOURCE)
        with patch("app.authoring_sandbox.is_production", return_value=True), patch("app.authoring_sandbox.AzureCliCredential") as cli:
            with self.assertRaises(AuthoringError):
                runner._credential()
        cli.assert_not_called()


if __name__ == "__main__":
    unittest.main()