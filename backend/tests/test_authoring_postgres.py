import ipaddress
import os
import runpy
import secrets
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote
from unittest.mock import MagicMock, patch
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from app.authoring import AuthoringError
from app.authoring_store import PostgresProjectStore
from test_authoring import architecture


class DatabaseBootstrapTests(unittest.TestCase):
    def bootstrap(self, existing=None):
        namespace = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "authoring_db.py"))
        role = MagicMock()
        role.__enter__.return_value = role
        role.execute.return_value.fetchone.return_value = existing
        schema = MagicMock()
        schema.__enter__.return_value = schema
        grants = MagicMock()
        grants.__enter__.return_value = grants
        return namespace["initialize"], role, schema, grants

    def test_entra_role_mapping_uses_postgres_and_application_grants_use_authoring(self):
        initialize, role, schema, grants = self.bootstrap()
        with patch("psycopg.connect", side_effect=[role, schema, grants]) as connect:
            initialize("example.postgres.database.azure.com", "authoring", "admin@example.com", "11111111-1111-4111-8111-111111111111", "app-identity", "22222222-2222-4222-8222-222222222222", access_token="test-operator-token")
        self.assertIn("/postgres?sslmode=verify-full", connect.call_args_list[0].args[0])
        self.assertIn("/authoring?sslmode=verify-full", connect.call_args_list[1].args[0])
        self.assertIn("WHERE rolname = %s", role.execute.call_args_list[0].args[0])
        self.assertEqual(role.execute.call_args_list[1].args[1], ("app-identity", "22222222-2222-4222-8222-222222222222"))
        self.assertEqual(grants.execute.call_count, 3)
        self.assertTrue(all("test-operator-token" not in call.args[0] for call in connect.call_args_list))

    def test_existing_role_cannot_be_reassigned_to_another_identity(self):
        initialize, role, schema, grants = self.bootstrap({"objectId": "33333333-3333-4333-8333-333333333333"})
        with patch("psycopg.connect", return_value=role) as connect, self.assertRaisesRegex(ValueError, "another identity"):
            initialize("example.postgres.database.azure.com", "authoring", "admin@example.com", "11111111-1111-4111-8111-111111111111", "app-identity", "22222222-2222-4222-8222-222222222222", access_token="test-operator-token")
        self.assertEqual(connect.call_count, 1)
        grants.execute.assert_not_called()


@unittest.skipUnless(os.environ.get("RUN_POSTGRES_INTEGRATION") == "1", "Requires the explicit local PostgreSQL integration run")
class PostgresIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory(prefix="fdg-postgres-test-")
        cls.addClassCleanup(directory.cleanup)
        root = Path(directory.name)
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
        now = datetime.now(timezone.utc)
        certificate = (
            x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256())
        )
        (root / "server.crt").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        (root / "server.key").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        name = "fdg-postgres-test-" + uuid4().hex
        password = secrets.token_urlsafe(32)
        environment = {**os.environ, "POSTGRES_PASSWORD": password}
        subprocess.run([
            "docker", "run", "--rm", "--detach", "--name", name,
            "--publish", "127.0.0.1::5432", "--env", "POSTGRES_PASSWORD",
            "--env", "POSTGRES_USER=fdg_test", "--env", "POSTGRES_DB=fdg_authoring_test",
            "--mount", f"type=bind,source={root},target=/tls,readonly",
            "postgres:17-alpine", "sh", "-c",
            "cp /tls/server.key /tmp/server.key && chown postgres /tmp/server.key && chmod 600 /tmp/server.key && "
            "exec docker-entrypoint.sh postgres -c ssl=on -c ssl_cert_file=/tls/server.crt -c ssl_key_file=/tmp/server.key",
        ], check=True, capture_output=True, text=True, env=environment)
        cls.addClassCleanup(lambda: subprocess.run(["docker", "stop", "--time", "5", name], capture_output=True, timeout=20))
        ready = threading.Event()
        logs = subprocess.Popen(["docker", "logs", "--follow", name], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

        def watch_startup():
            initialized = False
            for line in logs.stdout:
                if "PostgreSQL init process complete" in line:
                    initialized = True
                if initialized and "database system is ready to accept connections" in line:
                    ready.set()
                    return

        watcher = threading.Thread(target=watch_startup, daemon=True)
        watcher.start()
        try:
            if not ready.wait(60):
                raise RuntimeError("The isolated PostgreSQL server did not become ready.")
        finally:
            logs.terminate()
            logs.wait(timeout=10)
            watcher.join(timeout=5)
            logs.stdout.close()
        port = subprocess.run(["docker", "port", name, "5432"], check=True, capture_output=True, text=True).stdout.strip().rsplit(":", 1)[1]
        cls.dsn = f"postgresql://fdg_test:{quote(password, safe='')}@localhost:{port}/fdg_authoring_test?sslmode=verify-full&sslrootcert={quote(str(root / 'server.crt'), safe='')}"
        PostgresProjectStore(cls.dsn).initialize_schema()

    def setUp(self):
        self.owner = secrets.token_hex(32)
        self.store = PostgresProjectStore(self.dsn)
        self.addCleanup(self.store.close)
        self.project = self.store.create(self.owner, "Production storage regression")

    def test_tls_connection_owner_isolation_and_reload(self):
        with self.store._connection() as connection:
            self.assertTrue(connection.execute("SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()").fetchone()[0])
        reloaded = PostgresProjectStore(self.dsn).get(self.owner, self.project.id)
        self.assertEqual(reloaded.model_dump(), self.project.model_dump())
        with self.assertRaises(AuthoringError) as caught:
            self.store.get(secrets.token_hex(32), self.project.id)
        self.assertEqual(caught.exception.status_code, 404)

    def test_concurrent_approvals_commit_only_once(self):
        published = self.store.update(self.owner, self.project.id, lambda saved: saved.publish_architecture(saved.operation_id, architecture(), "Initial", ["architect"]))

        def approve_once():
            try:
                PostgresProjectStore(self.dsn).update(self.owner, self.project.id, lambda saved: saved.approve(1, published.current.fingerprint))
                return "approved"
            except AuthoringError as error:
                return error.status_code

        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(lambda unused: approve_once(), range(4)))
        self.assertCountEqual(results, ["approved", 409, 409, 409])

    def test_failed_update_rolls_back(self):
        def rejected(saved):
            saved.brief = "Must not persist"
            raise AuthoringError(409, "Rejected")

        with self.assertRaises(AuthoringError):
            self.store.update(self.owner, self.project.id, rejected)
        self.assertEqual(self.store.get(self.owner, self.project.id).model_dump(), self.project.model_dump())

    def test_request_limits_persist_across_connections(self):
        for unused in range(10):
            self.assertEqual(self.store.consume_request(self.owner), 0)
        self.assertGreater(self.store.consume_request(self.owner), 0)
        self.assertGreater(PostgresProjectStore(self.dsn).consume_request(self.owner), 0)
        self.assertEqual(self.store.consume_request(secrets.token_hex(32)), 0)

    def test_concurrent_creation_cannot_exceed_owner_limit(self):
        def create_once():
            try:
                PostgresProjectStore(self.dsn).create(self.owner, "Concurrent brief")
                return "created"
            except AuthoringError as error:
                return error.status_code

        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(lambda unused: create_once(), range(24)))
        self.assertEqual(results.count("created"), 19)
        self.assertEqual(results.count(429), 5)
        self.assertEqual(len(self.store.list(self.owner)), 20)

    def test_recovery_requires_exclusive_runner_and_rejects_old_operations(self):
        with self.assertRaises(AuthoringError):
            self.store.recover_interrupted()
        self.store.acquire_runner()
        competing = PostgresProjectStore(self.dsn)
        self.addCleanup(competing.close)
        with self.assertRaises(AuthoringError):
            competing.acquire_runner()
        self.store.recover_interrupted()
        with self.assertRaises(AuthoringError):
            self.store.update(self.owner, self.project.id, lambda saved: saved.publish_architecture(self.project.operation_id, architecture(), "Stale", ["architect"]))
        self.store.close()
        competing.acquire_runner()
        self.assertEqual(competing.recover_interrupted(), 0)

    def test_lost_runner_connection_fails_closed(self):
        self.store.acquire_runner()
        pid = self.store._runner.info.backend_pid
        with PostgresProjectStore(self.dsn)._connection() as connection:
            connection.execute("SELECT pg_terminate_backend(%s)", (pid,))
        with self.assertRaises(AuthoringError) as caught:
            self.store.get(self.owner, self.project.id)
        self.assertEqual(caught.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()