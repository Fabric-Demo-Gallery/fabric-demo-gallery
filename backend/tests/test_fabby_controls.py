"""Offline production guardrails, including two independent SQLite writers."""

import asyncio
from contextlib import closing
import hashlib
import multiprocessing
from pathlib import Path
import shutil
import sqlite3
import time
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import jwt

from app import fabby
from app.config import Settings
from app.fabby_limits import SlidingWindowLimiter, rate_limit_path
from app.routers import fabby as router_module
from test_fabby import FabbyAPIFixture, PAYLOAD


def consume_in_process(path, ready, results):
    limiter = SlidingWindowLimiter(Path(path), clock=lambda: 10_000.0)
    ready.wait(10)
    try:
        results.put([limiter.consume("a" * 64) for _ in range(10)])
    except Exception as exc:
        results.put(type(exc).__name__)


class SlidingWindowTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(__file__).resolve().parent / (".fabby-test-" + uuid4().hex)
        self.directory.mkdir()
        self.addCleanup(shutil.rmtree, self.directory)
        self.path = self.directory / "limits.sqlite3"
        self.now = 10_000.0
        self.limiter = SlidingWindowLimiter(self.path, clock=lambda: self.now)

    def test_ten_per_minute_exact_boundary_and_retry_rounding(self):
        self.assertEqual([self.limiter.consume("a" * 64) for _ in range(10)], [0] * 10)
        self.assertEqual(self.limiter.consume("a" * 64), 60)
        self.now += 59.1
        self.assertEqual(self.limiter.consume("a" * 64), 1)
        self.now += 0.9
        self.assertEqual(self.limiter.consume("a" * 64), 0)

    def test_sixty_per_hour_exact_boundary(self):
        for minute in range(6):
            self.now = 10_000.0 + minute * 60
            self.assertEqual([self.limiter.consume("a" * 64) for _ in range(10)], [0] * 10)
        self.now = 10_360.0
        self.assertEqual(self.limiter.consume("a" * 64), 3240)
        self.now = 13_599.1
        self.assertEqual(self.limiter.consume("a" * 64), 1)
        self.now = 13_600.0
        self.assertEqual([self.limiter.consume("a" * 64) for _ in range(10)], [0] * 10)
        self.assertEqual(self.limiter.consume("a" * 64), 60)

    def test_connections_share_quota_but_users_do_not(self):
        second = SlidingWindowLimiter(self.path, clock=lambda: self.now)
        for _ in range(5):
            self.assertEqual(self.limiter.consume("a" * 64), 0)
            self.assertEqual(second.consume("a" * 64), 0)
        self.assertEqual(second.consume("a" * 64), 60)
        self.assertEqual(second.consume("b" * 64), 0)

    def test_two_processes_atomically_share_ten_reservations(self):
        context = multiprocessing.get_context("spawn")
        ready = context.Event()
        results = context.Queue()
        processes = [
            context.Process(target=consume_in_process, args=(str(self.path), ready, results))
            for _ in range(2)
        ]
        try:
            for process in processes:
                process.start()
            ready.set()
            batches = [results.get(timeout=25) for _ in processes]
            for process in processes:
                process.join(timeout=10)
                self.assertEqual(process.exitcode, 0)
            self.assertTrue(all(isinstance(batch, list) for batch in batches), batches)
            values = [value for batch in batches for value in batch]
            self.assertEqual(values.count(0), 10)
            self.assertEqual(values.count(60), 10)
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=10)
            results.close()
            results.join_thread()

    def test_lock_contention_has_bounded_timeout(self):
        self.limiter.consume("a" * 64)
        connection = sqlite3.connect(self.path)
        try:
            connection.execute("BEGIN IMMEDIATE")
            started = time.monotonic()
            with self.assertRaises(sqlite3.OperationalError):
                self.limiter.consume("a" * 64)
            self.assertLess(time.monotonic() - started, 1.5)
        finally:
            connection.close()
        self.assertEqual(self.limiter.consume("a" * 64), 0)

    def test_purge_and_storage_contain_only_hash_and_time(self):
        self.limiter.consume("a" * 64)
        self.now += 3600
        self.limiter.consume("b" * 64)
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(
                [row[1] for row in connection.execute("PRAGMA table_info(attempts)")],
                ["user_hash", "attempted_at"],
            )
            self.assertEqual(
                connection.execute("SELECT * FROM attempts").fetchall(), [("b" * 64, self.now)],
            )
        with self.assertRaises(ValueError):
            self.limiter.consume("raw-user@example.com")

    def test_default_location_and_unsafe_overrides(self):
        with patch("app.fabby_limits.tempfile.gettempdir", return_value=str(self.directory)):
            self.assertEqual(
                rate_limit_path(), self.directory / "fabric-demo-gallery" / "fabby-limits.sqlite3",
            )
        self.assertEqual(rate_limit_path(str(self.path)), self.path)
        for path in ["relative.sqlite3", "/home/limits.sqlite3", r"\\server\share\limits.sqlite3"]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                rate_limit_path(path)


class FabbyControlTests(FabbyAPIFixture):
    def assert_no_store(self, response):
        self.assertEqual(response.headers.get("cache-control"), "no-store")

    def test_kill_switch_never_reserves_quota_or_calls_model(self):
        self.settings = self.settings.model_copy(update={"fabby_enabled": False})
        with patch.object(SlidingWindowLimiter, "consume") as consume:
            response = self.post()
        self.assertEqual(response.status_code, 503)
        self.assert_no_store(response)
        consume.assert_not_called()
        self.model_token.assert_not_called()
        self.catalog.assert_not_called()

    def test_settings_enable_by_default_and_support_environment_kill(self):
        self.assertTrue(Settings.model_fields["fabby_enabled"].default)
        with patch.dict("os.environ", {"FABBY_ENABLED": "false", "FABBY_RATE_LIMIT_PATH": str(self.settings.fabby_rate_limit_path)}):
            settings = Settings(_env_file=None)
        self.assertFalse(settings.fabby_enabled)
        self.assertEqual(settings.fabby_rate_limit_path, self.settings.fabby_rate_limit_path)

    def test_delegated_claims_required_before_quota_or_model(self):
        invalid = [
            {"oid": "test-user"}, {"tid": "not-a-guid"}, {"oid": None}, {"tid": None},
            {"scp": ""}, {"scp": " \t"}, {"scp": ["Workspace.Read.All"]},
            {"scp": None, "roles": ["Workspace.Read.All"], "idtyp": "app"},
            {"idtyp": "app"},
            {"tid": "33333333-3333-3333-3333-333333333333"},
            {"iss": "https://login.microsoftonline.com/11111111-1111-1111-1111-111111111111/"},
            {"ver": "2.0"},
        ]
        with patch.object(SlidingWindowLimiter, "consume") as consume:
            for updates in invalid:
                with self.subTest(updates=updates):
                    response = self.post(token=self.token(**updates))
                    self.assertEqual(response.status_code, 401)
                    self.assert_no_store(response)
            for missing in ("tid", "oid", "scp"):
                claims = jwt.decode(self.token(), options={"verify_signature": False})
                del claims[missing]
                response = self.post(token=jwt.encode(claims, self.private_key, algorithm="RS256"))
                self.assertEqual(response.status_code, 401)
        consume.assert_not_called()
        self.cli_token.assert_not_called()
        self.model_token.assert_not_called()

    def test_v2_and_custom_client_tokens_are_supported_and_hash_is_stable(self):
        token = self.token(
            ver="2.0", iss="https://login.microsoftonline.com/11111111-1111-1111-1111-111111111111/v2.0",
            azp="99999999-9999-9999-9999-999999999999",
        )
        expected = hashlib.sha256(
            b"11111111-1111-1111-1111-111111111111:22222222-2222-2222-2222-222222222222"
        ).hexdigest()
        with patch.object(SlidingWindowLimiter, "consume", return_value=0) as consume:
            self.assertEqual(self.post(token=token).status_code, 200)
            consume.assert_called_once_with(expected)
        self.assertEqual(self.post(token=self.token(appid=str(uuid4()))).status_code, 200)

    def test_rate_limit_is_per_tenant_user_not_ip_or_token(self):
        with patch("app.routers.fabby.chat", new=AsyncMock(return_value=fabby.ChatResponse(
            reply="Hello", sources=[],
        ))) as chat_mock:
            self.assertEqual([self.post().status_code for _ in range(10)], [200] * 10)
            response = self.post(token=self.token(exp=int(time.time()) + 7200))
            self.assertEqual(response.status_code, 429)
            self.assertTrue(1 <= int(response.headers["retry-after"]) <= 60)
            self.assert_no_store(response)
            self.assertEqual(self.post(token=self.token(oid=str(uuid4()))).status_code, 200)
            tenant = str(uuid4())
            self.assertEqual(self.post(token=self.token(
                tid=tenant, iss=f"https://sts.windows.net/{tenant}/",
            )).status_code, 200)
        self.assertEqual(chat_mock.await_count, 12)
        self.model_token.assert_not_called()

    def test_invalid_body_never_consumes_quota(self):
        with patch.object(SlidingWindowLimiter, "consume") as consume:
            response = self.post({"messages": [], "page": "/"})
        self.assertEqual(response.status_code, 422)
        self.assert_no_store(response)
        consume.assert_not_called()
        self.model_token.assert_not_called()

    def test_model_failures_consume_attempts_without_leaking_slots(self):
        with patch("app.routers.fabby.chat", new=AsyncMock(
            side_effect=fabby.FabbyError(502, "Safe failure"),
        )) as chat_mock:
            self.assertEqual([self.post().status_code for _ in range(10)], [502] * 10)
            self.assertEqual(self.post().status_code, 429)
        self.assertEqual(chat_mock.await_count, 10)
        self.assertEqual(router_module._model_slots._value, 2)

    def test_store_failure_fails_closed_and_logs_only_exception_class(self):
        for error in (sqlite3.OperationalError("private-path-or-sql"), OSError("private-file-path")):
            with self.subTest(error=type(error).__name__), patch.object(
                SlidingWindowLimiter, "consume", side_effect=error,
            ), self.assertLogs("app.routers.fabby", level="WARNING") as logs:
                response = self.post()
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.headers["retry-after"], "1")
            self.assert_no_store(response)
            self.assertIn(type(error).__name__, str(logs.output))
            self.assertNotIn(str(error), response.text + str(logs.output))
        self.model_token.assert_not_called()
        self.assertEqual(router_module._model_slots._value, 2)

    def test_actual_unusable_database_path_fails_closed(self):
        self.settings = self.settings.model_copy(update={
            "fabby_rate_limit_path": str(Path(self.settings.fabby_rate_limit_path).parent),
        })
        response = self.post()
        self.assertEqual(response.status_code, 503)
        self.assert_no_store(response)
        self.model_token.assert_not_called()

    def test_no_store_for_success_and_all_error_layers(self):
        cases = [
            self.post(),
            self.client.get("/api/fabby/chat"),
            self.client.post("/api/fabby/chat", content="{}"),
            self.client.post("/api/fabby/chat", content="{", headers={
                "Content-Type": "application/json", "Authorization": "Bearer " + self.token(),
            }),
            self.client.post("/api/fabby/chat", content="x" * (fabby.MAX_BODY_BYTES + 1),
                             headers={"Content-Type": "application/json"}),
        ]
        self.assertEqual([response.status_code for response in cases], [200, 405, 415, 400, 413])
        for response in cases:
            self.assert_no_store(response)
        with patch("app.routers.fabby.chat", new=AsyncMock(side_effect=RuntimeError("private-detail"))):
            response = self.post()
        self.assertEqual(response.status_code, 500)
        self.assert_no_store(response)
        self.assertNotIn("private-detail", response.text)
        self.assertEqual(router_module._model_slots._value, 2)

    def test_two_slots_reject_immediately_and_release_on_cancellation(self):
        async def scenario():
            entered = asyncio.Event()
            calls = 0

            async def blocked(*args):
                nonlocal calls
                calls += 1
                if calls == 2:
                    entered.set()
                await asyncio.Event().wait()

            with patch("app.routers.fabby.chat", new=AsyncMock(side_effect=blocked)) as model:
                async with self.real_async_client(
                    transport=httpx.ASGITransport(app=self.application), base_url="http://test",
                ) as client:
                    headers = {"Authorization": "Bearer " + self.token()}
                    tasks = [
                        asyncio.create_task(client.post("/api/fabby/chat", json=PAYLOAD, headers=headers))
                        for _ in range(2)
                    ]
                    try:
                        await asyncio.wait_for(entered.wait(), timeout=5)
                        response = await asyncio.wait_for(
                            client.post("/api/fabby/chat", json=PAYLOAD, headers=headers), timeout=0.5,
                        )
                        self.assertEqual(response.status_code, 503)
                        self.assertEqual(response.headers["retry-after"], "1")
                        self.assert_no_store(response)
                        self.assertEqual(model.await_count, 2)
                    finally:
                        for task in tasks:
                            task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
                    self.assertEqual(router_module._model_slots._value, 2)
                    model.side_effect = None
                    model.return_value = fabby.ChatResponse(reply="Recovered", sources=[])
                    response = await client.post("/api/fabby/chat", json=PAYLOAD, headers=headers)
                    self.assertEqual(response.status_code, 200)
        asyncio.run(scenario())

    def test_overall_deadline_includes_auth_credentials_and_model(self):
        self.assertLess(router_module.REQUEST_TIMEOUT_SECONDS, 45)
        self.assertEqual(router_module.BODY_TIMEOUT_SECONDS, 10)
        original_verify = router_module.auth._verify_token

        def slow_verify(token):
            time.sleep(0.04)
            return original_verify(token)

        def slow_credential(settings):
            time.sleep(0.04)
            return "fake-credential"

        async def slow_model(*args):
            await asyncio.sleep(0.08)
            return "Should not arrive"

        with patch("app.routers.fabby.REQUEST_TIMEOUT_SECONDS", 0.12), (
            patch("app.auth._verify_token", side_effect=slow_verify)
        ), patch("app.fabby._model_token", side_effect=slow_credential), (
            patch("app.fabby._completion", side_effect=slow_model)
        ):
            response = self.post()
        self.assertEqual(response.status_code, 504)
        self.assert_no_store(response)
        self.assertEqual(router_module._model_slots._value, 2)
        self.assertEqual(self.post().status_code, 200)

    def test_deadline_during_auth_never_calls_model_or_quota(self):
        async def scenario():
            def blocked_verify(token):
                time.sleep(0.2)
                return {}
            with patch("app.routers.fabby.REQUEST_TIMEOUT_SECONDS", 0.03), (
                patch("app.auth._verify_token", side_effect=blocked_verify)
            ), patch.object(SlidingWindowLimiter, "consume") as consume:
                async with self.real_async_client(
                    transport=httpx.ASGITransport(app=self.application), base_url="http://test",
                ) as client:
                    started = time.monotonic()
                    response = await client.post(
                        "/api/fabby/chat", json=PAYLOAD,
                        headers={"Authorization": "Bearer " + self.token()},
                    )
                    self.assertLess(time.monotonic() - started, 0.18)
                    self.assertEqual(response.status_code, 504)
                    self.assert_no_store(response)
                consume.assert_not_called()
            self.model_token.assert_not_called()
        asyncio.run(scenario())

    def test_slow_body_retains_408_and_no_store(self):
        async def scenario():
            async def slow_body():
                yield b"{"
                await asyncio.sleep(1)
                yield b"}"
            with patch("app.routers.fabby.BODY_TIMEOUT_SECONDS", 0.02):
                async with self.real_async_client(
                    transport=httpx.ASGITransport(app=self.application), base_url="http://test",
                ) as client:
                    response = await client.post(
                        "/api/fabby/chat", content=slow_body(), headers={"Content-Type": "application/json"},
                    )
                    self.assertEqual(response.status_code, 408)
                    self.assert_no_store(response)
        asyncio.run(scenario())
        self.model_token.assert_not_called()


if __name__ == "__main__":
    unittest.main()
