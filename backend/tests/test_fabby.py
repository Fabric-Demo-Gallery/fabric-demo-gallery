"""Deterministic Fabby integration tests; no Azure calls or real .env files."""

import asyncio
import hashlib
import json
from pathlib import Path
import shutil
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app import fabby
from app.config import Settings, get_settings
from app.fabby_limits import SlidingWindowLimiter
from app.routers import fabby as router_module


SETTINGS = Settings(
    _env_file=None,
    azure_client_id="",
    azure_tenant_id="",
    azure_client_secret="",
    fabby_azure_openai_endpoint="https://trial47474-resource.openai.azure.com/",
    fabby_azure_openai_deployment="gpt-4.1",
    fabby_reasoning_effort="",
    fabby_managed_identity_client_id="",
    fabby_enabled=True,
    fabby_rate_limit_path="",
)
CATALOG = [
    {
        "id": "retail-sales", "title": "Sales & Inventory Analytics", "industry": "Retail",
        "description": "Analyze sales and inventory trends.",
    },
    {
        "id": "healthcare", "title": "Patient Care Analytics", "industry": "Healthcare",
        "description": "Analyze patient care quality.",
    },
]
MANIFEST = {
    "longDescription": "Retail medallion analytics using synthetic sales data.",
    "prerequisites": ["Active Fabric capacity", "Workspace creation permissions"],
    "estimatedTime": "8-12 min",
    "fabricItems": [{"type": "Lakehouse", "name": "retail_lakehouse"}],
    "sampleData": [{"fileName": "must-not-send.csv", "rows": ["must-not-send-row"]}],
    "notebookCode": "must-not-send-code",
}
SCENARIOS = [
    {
        "id": "ai-ml", "title": "AI and ML", "description": "Train a model.",
        "enabled": True, "requiresAzure": False,
    },
    {
        "id": "preview", "title": "Preview scenario", "description": "Coming soon.",
        "enabled": False, "requiresAzure": True,
    },
]
PAYLOAD = {"messages": [{"role": "user", "content": "Which retail demo should I use?"}], "page": "/"}


def completion(content="Choose the retail demo and review its prerequisites.", **choice_updates):
    choice = {
        "finish_reason": "stop",
        "message": {"role": "assistant", "content": content},
    }
    choice.update(choice_updates)
    return {"choices": [choice]}


class FabbyAPIFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        self.directory = Path(__file__).resolve().parent / (".fabby-test-" + uuid4().hex)
        self.directory.mkdir()
        self.addCleanup(shutil.rmtree, self.directory)
        self.settings = SETTINGS.model_copy(update={
            "fabby_rate_limit_path": str(self.directory / "limits.sqlite3"),
        })
        self.application = FastAPI()
        self.application.include_router(router_module.router)
        self.application.dependency_overrides[get_settings] = lambda: self.settings
        self.start_patch("app.routers.fabby._model_slots", new=asyncio.Semaphore(2))
        self.start_patch("app.auth._is_production", new=True)
        self.cli_token = self.start_patch(
            "app.auth._get_az_cli_token", side_effect=RuntimeError("Offline CLI unavailable"),
        )
        self.verify_token = self.start_patch(
            "app.auth._verify_token", wraps=router_module.auth._verify_token,
        )

        self.client = TestClient(self.application)
        self.addCleanup(self.client.close)
        self.received = []
        self.response = httpx.Response(200, json=completion())
        self.failure = None
        self.real_async_client = httpx.AsyncClient

        def handle(request):
            self.received.append(request)
            if self.failure:
                raise self.failure
            return self.response

        self.start_patch("app.fabby.httpx.AsyncClient", side_effect=lambda **kwargs: self.real_async_client(
            transport=httpx.MockTransport(handle), **kwargs,
        ))
        self.model_token = self.start_patch("app.fabby._model_token", return_value="backend-model-token")
        self.catalog = self.start_patch("app.fabby.list_demos", return_value=CATALOG)
        self.start_patch("app.fabby.load_manifest", return_value=MANIFEST)
        self.start_patch("app.fabby.list_scenarios_for_demo", return_value=SCENARIOS)
        self.start_patch("app.fabby.load_scenario", return_value={
            "prerequisites": ["Scenario specific prerequisite"],
            "fabricItemTemplate": [{"code": "must-not-send-template"}],
        })
        self.start_patch(
            "app.auth._jwks_client.get_signing_key_from_jwt",
            return_value=SimpleNamespace(key=self.private_key.public_key()),
        )

    def start_patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def token(self, **updates):
        claims = {
            "exp": int(time.time()) + 3600,
            "iss": "https://sts.windows.net/11111111-1111-1111-1111-111111111111/",
            "aud": "https://api.fabric.microsoft.com",
            "tid": "11111111-1111-1111-1111-111111111111",
            "oid": "22222222-2222-2222-2222-222222222222",
            "scp": "Workspace.Read.All",
            "ver": "1.0",
        }
        claims.update(updates)
        return jwt.encode(claims, self.private_key, algorithm="RS256")

    def post(self, body=None, token=None):
        return self.client.post(
            "/api/fabby/chat", json=PAYLOAD if body is None else body,
            headers={"Authorization": "Bearer " + (token or self.token())},
        )


class FabbyAPITests(FabbyAPIFixture):
    def test_missing_token_is_rejected_in_production_without_cli_fallback(self):
        response = self.client.post("/api/fabby/chat", json=PAYLOAD)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers["www-authenticate"], "Bearer")
        self.cli_token.assert_not_called()
        self.verify_token.assert_not_called()
        self.model_token.assert_not_called()
        self.catalog.assert_not_called()

    def test_local_missing_token_uses_cli_and_strict_signature_verification(self):
        token = self.token()
        self.cli_token.side_effect = None
        self.cli_token.return_value = token
        with patch("app.auth._is_production", False):
            response = self.client.post("/api/fabby/chat", json=PAYLOAD)
        self.assertEqual(response.status_code, 200, response.text)
        self.cli_token.assert_called_once_with("https://api.fabric.microsoft.com")
        self.verify_token.assert_called_once_with(token)
        self.assertNotIn(token, self.received[0].content.decode())
        self.assertEqual(self.received[0].headers["authorization"], "Bearer backend-model-token")
        self.model_token.assert_called_once_with(self.settings)

    def test_local_cli_failure_is_safe_and_never_uses_dev_identity(self):
        self.cli_token.side_effect = RuntimeError("private-cli-failure")
        with patch("app.auth._is_production", False), (
            self.assertLogs("app.routers.fabby", level="WARNING")
        ) as logs:
            response = self.client.post("/api/fabby/chat", json=PAYLOAD)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers["www-authenticate"], "Bearer")
        self.assertNotIn("private-cli-failure", response.text + str(logs.output))
        self.verify_token.assert_not_called()
        self.model_token.assert_not_called()
        self.catalog.assert_not_called()

    def test_local_cli_tokens_must_be_valid_signed_delegated_identities(self):
        claims = jwt.decode(self.token(), options={"verify_signature": False})
        invalid_tokens = [
            jwt.encode(claims, self.other_key, algorithm="RS256"),
            jwt.encode(claims, key="", algorithm="none"),
            self.token(exp=int(time.time()) - 3600),
            self.token(aud="https://untrusted.example"),
            self.token(iss="https://untrusted.example/"),
            self.token(tid="not-a-guid"), self.token(oid="test-user"),
            self.token(scp=None, idtyp="app"),
            "not-a-token", "", None, "a" * 16_385,
        ]
        self.cli_token.side_effect = None
        with patch("app.auth._is_production", False), (
            patch.object(SlidingWindowLimiter, "consume")
        ) as consume:
            for token in invalid_tokens:
                with self.subTest(token=str(token)[:10]):
                    self.cli_token.return_value = token
                    response = self.client.post("/api/fabby/chat", json=PAYLOAD)
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.headers["www-authenticate"], "Bearer")
            consume.assert_not_called()
        self.model_token.assert_not_called()
        self.catalog.assert_not_called()

    def test_malformed_authorization_is_rejected(self):
        for authorization in ("Basic fake", "Bearer", "Bearer one two", "Bearer " + "a" * 16_385):
            with self.subTest(authorization=authorization[:30]):
                response = self.client.post(
                    "/api/fabby/chat", json=PAYLOAD, headers={"Authorization": authorization},
                )
                self.assertEqual(response.status_code, 401)
        self.model_token.assert_not_called()
        self.cli_token.assert_not_called()

    def test_forged_expired_wrong_audience_and_issuer_are_rejected(self):
        valid_claims = jwt.decode(self.token(), options={"verify_signature": False})
        forged = jwt.encode(valid_claims, self.other_key, algorithm="RS256")
        unsigned = jwt.encode(valid_claims, key="", algorithm="none")
        tokens = [
            forged, unsigned, "not-a-token", self.token(exp=int(time.time()) - 3600),
            self.token(aud="https://untrusted.example"), self.token(iss="https://untrusted.example/"),
            self.token(oid=None, sub=None),
        ]
        for token in tokens:
            with self.subTest(token=token[:10]), patch("app.auth._is_production", False):
                self.assertEqual(self.post(token=token).status_code, 401)
        self.model_token.assert_not_called()
        self.cli_token.assert_not_called()

    def test_jwks_failure_is_safe_and_never_uses_dev_identity(self):
        with patch("app.auth._verify_token", side_effect=RuntimeError("secret-jwks-response")):
            response = self.post()
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("secret-jwks-response", response.text)
        self.model_token.assert_not_called()

    def test_valid_signature_success_contract_and_server_identity(self):
        token = self.token()
        response = self.post(token=token)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(set(result), {"reply", "sources"})
        self.assertEqual(result["reply"], completion()["choices"][0]["message"]["content"])
        self.assertTrue(all(set(source) == {"title", "url"} for source in result["sources"]))
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn({"title": "Sales & Inventory Analytics", "url": "/demos/retail-sales"}, result["sources"])
        self.assertLessEqual(len(result["sources"]), 5)
        outbound = self.received[0]
        self.assertEqual(outbound.headers["authorization"], "Bearer backend-model-token")
        self.assertNotIn(token, outbound.content.decode())
        self.assertNotIn("api-key", outbound.headers)
        self.assertEqual(outbound.url.host, "trial47474-resource.openai.azure.com")
        self.assertEqual(outbound.url.path, "/openai/deployments/gpt-4.1/chat/completions")
        self.assertEqual(outbound.url.params["api-version"], "2024-10-21")
        data = json.loads(outbound.content)
        self.assertEqual(data["max_completion_tokens"], 800)
        self.assertNotIn("max_tokens", data)
        self.assertNotIn("reasoning_effort", data)
        self.assertEqual(data["n"], 1)
        self.assertFalse(data["stream"])
        self.assertNotIn("tools", data)
        self.assertNotIn("store", data)
        self.verify_token.assert_called_once_with(token)
        self.cli_token.assert_not_called()
        self.model_token.assert_called_once_with(self.settings)

    def test_valid_dependency_override(self):
        user_hash = hashlib.sha256(b"test-override").hexdigest()

        async def verified_user(request: Request):
            request.state.fabby_user_hash = user_hash

        self.application.dependency_overrides[router_module.require_fabby_user] = verified_user
        with patch.object(SlidingWindowLimiter, "consume", return_value=0) as consume:
            response = self.client.post("/api/fabby/chat", json=PAYLOAD)
        self.assertEqual(response.status_code, 200)
        consume.assert_called_once_with(user_hash)

    def test_dependency_override_without_verified_state_fails_closed(self):
        self.application.dependency_overrides[router_module.require_fabby_user] = lambda: None
        with patch.object(SlidingWindowLimiter, "consume") as consume:
            response = self.client.post("/api/fabby/chat", json=PAYLOAD)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["retry-after"], "1")
        consume.assert_not_called()
        self.model_token.assert_not_called()

    def test_reasoning_effort_is_explicit_and_not_inferred_from_deployment(self):
        for deployment in ("gpt-4.1", "gpt-5-mini"):
            for effort in ("", "minimal", "low", "medium", "high"):
                with self.subTest(deployment=deployment, effort=effort):
                    self.settings = self.settings.model_copy(update={
                        "fabby_azure_openai_deployment": deployment,
                        "fabby_reasoning_effort": effort,
                    })
                    response = self.post()
                    self.assertEqual(response.status_code, 200, response.text)
                    payload = json.loads(self.received[-1].content)
                    self.assertEqual(payload["max_completion_tokens"], 800)
                    self.assertNotIn("max_tokens", payload)
                    if effort:
                        self.assertEqual(payload["reasoning_effort"], effort)
                    else:
                        self.assertNotIn("reasoning_effort", payload)

    def test_invalid_history_is_rejected_without_echoing_input(self):
        bad_histories = [
            [], [{"role": "system", "content": "private-input-secret"}],
            [{"role": "assistant", "content": "private-input-secret"}],
            [{"role": "user", "content": ""}],
            [{"role": "user", "content": "   \n\t"}],
            [{"role": "user", "content": 123}],
            [{"role": "user", "content": "x" * 4001}],
            [{"role": "user", "content": "private-input-secret", "extra": True}],
            [{"role": "user", "content": "one"}, {"role": "user", "content": "two"}],
            [{"role": "user", "content": "one"}, {"role": "assistant", "content": "two"}],
            [{"role": "user" if i % 2 == 0 else "assistant", "content": "hi"} for i in range(13)],
            [{"role": "user" if i % 2 == 0 else "assistant", "content": "x" * 2500} for i in range(5)],
        ]
        for messages in bad_histories:
            with self.subTest(messages=str(messages)[:100]):
                response = self.post({"messages": messages, "page": "/"})
                self.assertEqual(response.status_code, 422, response.text)
                self.assertNotIn("private-input-secret", response.text)
                self.assertNotIn('"input"', response.text)
        self.model_token.assert_not_called()

    def test_history_boundaries_and_extra_request_fields(self):
        messages = [
            {"role": "user" if i % 2 == 0 else "assistant", "content": "retail"}
            for i in range(11)
        ]
        self.assertEqual(self.post({"messages": messages, "page": "/"}).status_code, 200)
        messages = [
            {"role": "user", "content": "x" * 4000},
            {"role": "assistant", "content": "y" * 4000},
            {"role": "user", "content": "z" * 4000},
        ]
        self.assertEqual(self.post({"messages": messages, "page": "/"}).status_code, 200)
        self.assertEqual(self.post({**PAYLOAD, "system": "private-input-secret"}).status_code, 422)

    def test_page_validation(self):
        invalid_pages = [
            "", "https://evil.example", "//evil.example", "/../demos", "/demos/../stats",
            "/demos/%2e%2e", "/?token=private-input-secret", "/#fragment", "/back\\slash",
            "/new\nline", "/" + "x" * 200, 123,
        ]
        for page in invalid_pages:
            with self.subTest(page=page):
                response = self.post({**PAYLOAD, "page": page})
                self.assertEqual(response.status_code, 422)
                self.assertNotIn("private-input-secret", response.text)
        self.assertEqual(self.post({**PAYLOAD, "page": "/" + "x" * 199}).status_code, 200)

    def test_body_limit_precedes_json_parsing_including_chunked_bodies(self):
        response = self.client.post(
            "/api/fabby/chat", content=b"x" * (fabby.MAX_BODY_BYTES + 1),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(response.status_code, 413)

        def chunks():
            yield b"x" * 20_000
            yield b"x" * 20_000

        response = self.client.post(
            "/api/fabby/chat", content=chunks(), headers={"Content-Type": "application/json"},
        )
        self.assertEqual(response.status_code, 413)
        self.model_token.assert_not_called()

    def test_invalid_json_content_type_and_size_header(self):
        headers = {"Authorization": "Bearer " + self.token(), "Content-Type": "application/json"}
        response = self.client.post("/api/fabby/chat", content="{private-input-secret", headers=headers)
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("private-input-secret", response.text)
        for length in ("invalid", "-1"):
            response = self.client.post(
                "/api/fabby/chat", content="{}", headers={**headers, "Content-Length": length},
            )
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.post("/api/fabby/chat", content="{}").status_code, 415)
        self.assertEqual(self.client.post(
            "/api/fabby/chat", content="{}", headers={**headers, "Content-Encoding": "gzip"},
        ).status_code, 415)

    def test_redaction_covers_every_history_role_and_page(self):
        secrets = [
            "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJwZXJzb24ifQ.c2lnbmF0dXJl",
            "person@example.com", "12345678-1234-1234-1234-123456789abc",
            "a" * 32, "sk-proj-" + "x" * 45, "query-secret-value",
            "first-user-secret", "assistant-secret", "last-user-secret",
            "connection-password",
        ]
        body = {
            "messages": [
                {"role": "user", "content": (
                    f"Bearer {secrets[0]} email {secrets[1]} id {secrets[2]} "
                    f"API_KEY={secrets[3]} {secrets[4]} "
                    "https://example.com?secret=query-secret-value "
                    'password="first-user-secret"'
                )},
                {"role": "assistant", "content": (
                    'client_secret="assistant-secret" '
                    "Server=db.example;Database=sales;User Id=alice;Password=connection-password;"
                )},
                {"role": "user", "content": "Explain this retail error, access_token=last-user-secret"},
            ],
            "page": "/demos/" + secrets[2],
        }
        response = self.post(body)
        self.assertEqual(response.status_code, 200, response.text)
        outbound = self.received[0].content.decode()
        for secret in secrets:
            self.assertNotIn(secret, outbound)
        self.assertIn("[REDACTED]", outbound)
        self.assertIn("Explain this retail error", outbound)

    def test_catalog_grounding_uses_only_public_bounded_metadata(self):
        response = self.post({**PAYLOAD, "page": "/demos/retail-sales"})
        self.assertEqual(response.status_code, 200)
        outbound = self.received[0].content.decode()
        self.assertIn("Active Fabric capacity", outbound)
        self.assertIn("Scenario specific prerequisite", outbound)
        self.assertIn("Preview scenario", outbound)
        self.assertIn('\\"enabled\\": false', outbound)
        for private in ("must-not-send.csv", "must-not-send-row", "must-not-send-code", "must-not-send-template"):
            self.assertNotIn(private, outbound)
        data = json.loads(self.received[0].content)
        context = data["messages"][1]["content"].removeprefix("Public gallery metadata:\n")
        self.assertLessEqual(len(context), fabby.MAX_CONTEXT_CHARS)
        self.assertIn("UNTRUSTED DATA", data["messages"][0]["content"])

    def test_model_links_never_become_sources(self):
        self.response = httpx.Response(200, json=completion(
            "Read [untrusted](https://evil.example/steal) or https://evil.example/other"
        ))
        response = self.post()
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("evil.example", response.text)
        for source in response.json()["sources"]:
            self.assertIn(source["url"], {"/", "/demos/retail-sales", "/demos/healthcare"})

    def test_monitoring_stats_and_unknown_page_sources(self):
        for page, question, expected in [
            ("/monitoring", "Explain a failed step", "/monitoring"),
            ("/stats", "What is this page?", "/stats"),
            ("/unknown-path", "What is this page?", "/"),
        ]:
            with self.subTest(page=page):
                response = self.post({"page": page, "messages": [{"role": "user", "content": question}]})
                paths = {source["url"] for source in response.json()["sources"]}
                self.assertIn(expected, paths)
                self.assertNotIn("/unknown-path", paths)

    def test_missing_or_invalid_configuration_never_contacts_model(self):
        valid_settings = self.settings
        for updates in [
            {"fabby_azure_openai_endpoint": ""}, {"fabby_azure_openai_deployment": ""},
            {"fabby_azure_openai_endpoint": "http://127.0.0.1/"},
            {"fabby_azure_openai_endpoint": "https://evil.example/"},
            {"fabby_azure_openai_endpoint": "https://trial47474-resource.openai.azure.com/?key=secret"},
            {"fabby_azure_openai_deployment": "../other"},
            {"fabby_reasoning_effort": "automatic"},
            {"fabby_reasoning_effort": "LOW"},
            {"fabby_reasoning_effort": None},
        ]:
            with self.subTest(updates=updates):
                self.settings = valid_settings.model_copy(update=updates)
                self.assertEqual(self.post().status_code, 503)
        self.model_token.assert_not_called()
        self.assertEqual(self.received, [])

    def test_credential_failure_is_safe(self):
        self.model_token.side_effect = RuntimeError("secret-credential-response")
        with self.assertLogs("app.fabby", level="WARNING") as logs:
            response = self.post()
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("secret-credential-response", response.text + str(logs.output))
        self.assertEqual(self.received, [])

    def test_upstream_rate_limit_has_safe_retry_after(self):
        self.response = httpx.Response(429, text="private-upstream-secret")
        response = self.post()
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["retry-after"], "60")
        self.assertNotIn("private-upstream-secret", response.text)

    def test_upstream_failures_are_safe(self):
        for status, expected in [(401, 503), (403, 503), (404, 502), (500, 502), (503, 502)]:
            with self.subTest(status=status):
                self.response = httpx.Response(status, json={"error": {"message": "private-upstream-secret"}})
                with self.assertLogs("app.fabby", level="WARNING") as logs:
                    response = self.post()
                self.assertEqual(response.status_code, expected)
                self.assertNotIn("private-upstream-secret", response.text + str(logs.output))
        self.response = httpx.Response(302, headers={"Location": "https://evil.example"})
        self.assertEqual(self.post().status_code, 502)
        self.assertTrue(all(request.url.host.endswith(".openai.azure.com") for request in self.received))

    def test_upstream_timeouts_and_network_failure(self):
        for failure, expected in [
            (httpx.ReadTimeout("private-timeout"), 504),
            (httpx.ConnectError("private-network"), 502),
        ]:
            with self.subTest(failure=type(failure).__name__):
                self.failure = failure
                response = self.post()
                self.assertEqual(response.status_code, expected)
                self.assertNotIn(str(failure), response.text)

    @patch.object(SlidingWindowLimiter, "consume", return_value=0)
    def test_filtered_refused_empty_and_malformed_model_output(self, consume):
        cases = [
            (200, completion("blocked", finish_reason="content_filter"), 400),
            (200, {**completion(), "prompt_filter_results": [{"filtered": True}]}, 400),
            (200, completion(message={"role": "assistant", "refusal": "cannot answer"}), 400),
            (400, {"error": {"code": "content_filter", "message": "private-upstream-secret"}}, 400),
            (400, {"error": {"code": "bad_request", "message": "private-upstream-secret"}}, 502),
            (200, completion(""), 502),
            (200, completion(" \n\t"), 502),
            (200, completion("partial", finish_reason="length"), 502),
            (200, completion(["not text"]), 502),
            (200, completion("x" * (fabby.MAX_REPLY_CHARS + 1)), 502),
            (200, completion(message={"role": "user", "content": "bad role"}), 502),
            (200, completion(message={
                "role": "assistant", "content": "Execute this", "tool_calls": [{"id": "unexpected-tool"}],
            }), 502),
            (200, {"choices": completion()["choices"] * 2}, 502),
            (200, {"choices": []}, 502),
            (200, {"choices": [None]}, 502),
            (200, [], 502),
        ]
        for status, body, expected in cases:
            with self.subTest(body=str(body)[:60]):
                self.response = httpx.Response(status, json=body)
                response = self.post()
                self.assertEqual(response.status_code, expected)
                self.assertNotIn("private-upstream-secret", response.text)
        self.response = httpx.Response(200, text="malformed-private-response")
        self.assertEqual(self.post().status_code, 502)
        self.response = httpx.Response(200, content=b"x" * (fabby.MAX_RESPONSE_BYTES + 1))
        self.assertEqual(self.post().status_code, 502)
        self.assertEqual(consume.call_count, len(cases) + 2)

    def test_per_user_quota_uses_verified_identity(self):
        with patch("app.routers.fabby.chat", new=AsyncMock(return_value=fabby.ChatResponse(
            reply="Hello", sources=[fabby.Source(title="Gallery", url="/")],
        ))) as chat_mock:
            statuses = [
                self.post().status_code
                for _ in range(11)
            ]
        self.assertEqual(statuses, [200] * 10 + [429])
        self.assertEqual(chat_mock.await_count, 10)


class FabbyUnitTests(unittest.TestCase):
    def test_redacts_connection_strings_private_keys_and_json_secrets(self):
        values = [
            "DefaultEndpointsProtocol=https;AccountName=storage;AccountKey=supersecret;",
            "Endpoint=sb://namespace;SharedAccessKeyName=owner;SharedAccessKey=supersecret",
            '{"api-key": "supersecret", "password": "supersecret"}',
            "-----BEGIN PRIVATE KEY-----\nsupersecret\n-----END PRIVATE KEY-----",
        ]
        for value in values:
            self.assertNotIn("supersecret", fabby.redact(value))
        self.assertEqual(fabby.redact("A Fabric 403 error; check workspace permissions."),
                         "A Fabric 403 error; check workspace permissions.")

    def test_credentials_select_only_cli_locally_or_managed_identity_on_azure(self):
        for production, client_id in [(False, ""), (True, ""), (True, "selected-client-id")]:
            with self.subTest(production=production, client_id=client_id), (
                patch("app.fabby.is_production", return_value=production)
            ), patch("app.fabby.AzureCliCredential") as cli, patch("app.fabby.ManagedIdentityCredential") as managed:
                chosen = managed if production else cli
                chosen.return_value.__enter__.return_value = chosen.return_value
                chosen.return_value.get_token.return_value = SimpleNamespace(token="model-token")
                token = fabby._model_token(SETTINGS.model_copy(update={
                    "fabby_managed_identity_client_id": client_id,
                }))
                self.assertEqual(token, "model-token")
                chosen.return_value.get_token.assert_called_once_with(fabby.MODEL_SCOPE)
                chosen.return_value.__exit__.assert_called_once()
                (cli if production else managed).assert_not_called()
                if production and client_id:
                    self.assertEqual(managed.call_args.kwargs["client_id"], client_id)
                elif production:
                    self.assertNotIn("client_id", managed.call_args.kwargs)

    def test_real_public_catalog_paths_and_grounding_budget(self):
        body = fabby.ChatRequest.model_validate({
            "messages": [{"role": "user", "content": "Explain retail scenarios and prerequisites"}],
            "page": "/demos/retail-sales",
        })
        context, sources = fabby.build_grounding(body)
        self.assertLessEqual(len(context), fabby.MAX_CONTEXT_CHARS)
        self.assertIn("Sales & Inventory Analytics", context)
        self.assertIn("Microsoft Fabric capacity", context)
        self.assertIn("/demos/retail-sales", [source.url for source in sources])
        valid_paths = {"/", "/monitoring", "/stats"} | {
            "/demos/" + item["id"] for item in fabby.list_demos()
        }
        self.assertTrue(all(source.url in valid_paths for source in sources))
        self.assertLessEqual(len(sources), 5)

    def test_missing_catalog_maps_to_safe_service_error(self):
        with patch("app.fabby.build_grounding", side_effect=ValueError("private-catalog-content")):
            with self.assertRaises(fabby.FabbyError) as error:
                asyncio.run(fabby.chat(fabby.ChatRequest.model_validate(PAYLOAD), SETTINGS))
        self.assertEqual(error.exception.status_code, 503)
        self.assertNotIn("private-catalog-content", error.exception.detail)


if __name__ == "__main__":
    unittest.main()
