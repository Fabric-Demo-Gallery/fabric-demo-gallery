import math
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, urlsplit

from app.authoring import AuthoringError, DemoProject, timestamp


class ProjectStore:
    def __init__(self, path: Path):
        normalized = str(path.resolve()).replace("\\", "/").lower()
        if not path.is_absolute() or normalized.startswith(("//", "/home/")) or normalized == "/home":
            raise ValueError("Authoring SQLite storage requires an absolute local disk path, not a shared home directory")
        self.path = path
        with self._connection() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS projects "
                "(id TEXT PRIMARY KEY, owner TEXT NOT NULL, payload TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            connection.execute("CREATE INDEX IF NOT EXISTS projects_owner ON projects(owner)")

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=3, isolation_level=None)
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except sqlite3.Error:
            connection.rollback()
            raise AuthoringError(503, "Authoring storage is unavailable. No operation was started.") from None
        finally:
            connection.close()

    @staticmethod
    def _owner(owner: str) -> None:
        if not re.fullmatch(r"[0-9a-f]{64}", owner):
            raise AuthoringError(401, "A verified user identity is required.")

    @staticmethod
    def _decode(payload: str) -> DemoProject:
        try:
            return DemoProject.model_validate_json(payload)
        except ValueError:
            raise AuthoringError(503, "The saved project needs repair. It has not been overwritten.") from None

    def create(self, owner: str, brief: str) -> DemoProject:
        self._owner(owner)
        if not brief.strip():
            raise AuthoringError(422, "Describe the demo you want to create.")
        project = DemoProject(owner=owner, brief=brief.strip())
        with self._connection() as connection:
            count = connection.execute("SELECT COUNT(*) FROM projects WHERE owner = ?", (owner,)).fetchone()[0]
            if count >= 20:
                raise AuthoringError(429, "The authoring project limit has been reached.")
            connection.execute(
                "INSERT INTO projects(id, owner, payload, updated_at) VALUES (?, ?, ?, ?)",
                (project.id, owner, project.model_dump_json(), project.updated_at),
            )
        return project

    def get(self, owner: str, project_id: str) -> DemoProject:
        self._owner(owner)
        with self._connection() as connection:
            row = connection.execute("SELECT payload FROM projects WHERE id = ? AND owner = ?", (project_id, owner)).fetchone()
        if not row:
            raise AuthoringError(404, "Project not found.")
        return self._decode(row[0])

    def list(self, owner: str) -> list[DemoProject]:
        self._owner(owner)
        with self._connection() as connection:
            rows = connection.execute("SELECT payload FROM projects WHERE owner = ? ORDER BY updated_at DESC", (owner,)).fetchall()
        return [self._decode(row[0]) for row in rows]

    def update(self, owner: str, project_id: str, change: Callable[[DemoProject], None]) -> DemoProject:
        self._owner(owner)
        with self._connection() as connection:
            row = connection.execute("SELECT payload FROM projects WHERE id = ? AND owner = ?", (project_id, owner)).fetchone()
            if not row:
                raise AuthoringError(404, "Project not found.")
            project = self._decode(row[0])
            change(project)
            if project.id != project_id or project.owner != owner:
                raise AuthoringError(409, "Project identity cannot change.")
            project.updated_at = timestamp()
            payload = DemoProject.model_validate(project.model_dump()).model_dump_json()
            if len(payload.encode()) > 12_000_000 or len(project.revisions) > 40:
                raise AuthoringError(409, "This project's history limit has been reached. Start a new project.")
            connection.execute("UPDATE projects SET payload = ?, updated_at = ? WHERE id = ? AND owner = ?", (payload, project.updated_at, project_id, owner))
        return project

    def recover_interrupted(self) -> int:
        recovered = 0
        with self._connection() as connection:
            rows = connection.execute("SELECT id, payload FROM projects").fetchall()
            for identifier, payload in rows:
                project = self._decode(payload)
                if not project.operation_id and not any(run.active for run in project.executions):
                    continue
                project.status = "interrupted"
                project.error = "Interrupted by a service restart. Completed authoring stages were retained. Any deployment requires resource reconciliation before retry."
                project.operation_id = project.operation_kind = None
                project.updated_at = timestamp()
                for run in project.executions:
                    if run.active:
                        run.status = "interrupted"
                        run.error = run.error or project.error
                        run.finished_at = project.updated_at
                connection.execute("UPDATE projects SET payload = ?, updated_at = ? WHERE id = ?", (project.model_dump_json(), project.updated_at, identifier))
                recovered += 1
        return recovered


class PostgresProjectStore(ProjectStore):
    def __init__(self, dsn: str, *, connection_factory=None, credential=None):
        try:
            parsed = urlsplit(dsn)
            secure = parse_qs(parsed.query).get("sslmode") == ["verify-full"]
            if parsed.scheme != "postgresql" or not parsed.hostname or not parsed.username or not parsed.path.strip("/") or not secure or parsed.fragment:
                raise ValueError
            if credential is not None and parsed.password is not None:
                raise ValueError
        except ValueError:
            raise ValueError("Authoring PostgreSQL requires a named database, user, and sslmode=verify-full.") from None
        self._dsn = dsn
        self._credential = credential
        self._factory = connection_factory or self._connect
        self._runner = None
        self._runner_lock = Lock()

    def _connect(self):
        import certifi
        import psycopg

        authentication = {}
        if "sslrootcert" not in parse_qs(urlsplit(self._dsn).query):
            authentication["sslrootcert"] = certifi.where()
        if self._credential is not None:
            authentication["password"] = self._credential.get_token("https://ossrdbms-aad.database.windows.net/.default").token
        return psycopg.connect(
            self._dsn, connect_timeout=5,
            options="-c lock_timeout=3000 -c statement_timeout=5000",
            **authentication,
        )

    @contextmanager
    def _connection(self):
        try:
            if self._runner is not None:
                with self._runner_lock:
                    self._runner.execute("SELECT 1")
            with self._factory() as connection:
                yield connection
        except AuthoringError:
            raise
        except Exception:
            raise AuthoringError(503, "Authoring database is unavailable. No state change was confirmed.") from None

    def initialize_schema(self) -> None:
        with self._connection() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS authoring_projects "
                "(id TEXT PRIMARY KEY, owner TEXT NOT NULL, payload TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            connection.execute("CREATE INDEX IF NOT EXISTS authoring_projects_owner ON authoring_projects(owner)")
            connection.execute("CREATE TABLE IF NOT EXISTS authoring_requests (owner TEXT NOT NULL, occurred_at TIMESTAMPTZ NOT NULL)")
            connection.execute("CREATE INDEX IF NOT EXISTS authoring_requests_time ON authoring_requests(occurred_at)")
            connection.execute("CREATE INDEX IF NOT EXISTS authoring_requests_owner_time ON authoring_requests(owner, occurred_at)")

    def acquire_runner(self) -> None:
        with self._runner_lock:
            if self._runner is not None:
                return
            connection = None
            try:
                connection = self._factory()
                connection.autocommit = True
                acquired = connection.execute("SELECT pg_try_advisory_lock(714723940180)").fetchone()[0]
                if not acquired:
                    raise AuthoringError(503, "Another authoring runner is active. Only one runner may recover or execute saved operations.")
                self._runner = connection
            except Exception:
                if connection is not None:
                    connection.close()
                raise

    def close(self) -> None:
        with self._runner_lock:
            if self._runner is not None:
                self._runner.close()
            if self._credential is not None:
                self._credential.close()

    def consume_request(self, owner: str) -> int:
        self._owner(owner)
        with self._connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("fdg.authoring.limit:" + owner,))
            connection.execute("DELETE FROM authoring_requests WHERE occurred_at <= CURRENT_TIMESTAMP - INTERVAL '1 hour'")
            now = connection.execute("SELECT CURRENT_TIMESTAMP").fetchone()[0]
            records = connection.execute("SELECT occurred_at FROM authoring_requests WHERE owner = %s ORDER BY occurred_at", (owner,)).fetchall()
            ages = [(now - record[0]).total_seconds() for record in records]
            recent = [age for age in ages if age < 60]
            retry = max(
                math.ceil(60 - recent[-10]) if len(recent) >= 10 else 0,
                math.ceil(3600 - ages[-60]) if len(ages) >= 60 else 0,
            )
            if retry:
                return max(1, retry)
            connection.execute("INSERT INTO authoring_requests(owner, occurred_at) VALUES (%s, %s)", (owner, now))
        return 0

    def create(self, owner: str, brief: str) -> DemoProject:
        self._owner(owner)
        if not brief.strip():
            raise AuthoringError(422, "Describe the demo you want to create.")
        project = DemoProject(owner=owner, brief=brief.strip())
        with self._connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("fdg.authoring.owner:" + owner,))
            count = connection.execute("SELECT COUNT(*) FROM authoring_projects WHERE owner = %s", (owner,)).fetchone()[0]
            if count >= 20:
                raise AuthoringError(429, "The authoring project limit has been reached.")
            connection.execute(
                "INSERT INTO authoring_projects(id, owner, payload, updated_at) VALUES (%s, %s, %s, %s)",
                (project.id, owner, project.model_dump_json(), project.updated_at),
            )
        return project

    def get(self, owner: str, project_id: str) -> DemoProject:
        self._owner(owner)
        with self._connection() as connection:
            row = connection.execute("SELECT payload FROM authoring_projects WHERE id = %s AND owner = %s", (project_id, owner)).fetchone()
        if not row:
            raise AuthoringError(404, "Project not found.")
        return self._decode(row[0])

    def list(self, owner: str) -> list[DemoProject]:
        self._owner(owner)
        with self._connection() as connection:
            rows = connection.execute("SELECT payload FROM authoring_projects WHERE owner = %s ORDER BY updated_at DESC", (owner,)).fetchall()
        return [self._decode(row[0]) for row in rows]

    def update(self, owner: str, project_id: str, change: Callable[[DemoProject], None]) -> DemoProject:
        self._owner(owner)
        with self._connection() as connection:
            row = connection.execute("SELECT payload FROM authoring_projects WHERE id = %s AND owner = %s FOR UPDATE", (project_id, owner)).fetchone()
            if not row:
                raise AuthoringError(404, "Project not found.")
            project = self._decode(row[0])
            change(project)
            if project.id != project_id or project.owner != owner:
                raise AuthoringError(409, "Project identity cannot change.")
            project.updated_at = timestamp()
            payload = DemoProject.model_validate(project.model_dump()).model_dump_json()
            if len(payload.encode()) > 12_000_000 or len(project.revisions) > 40:
                raise AuthoringError(409, "This project's history limit has been reached. Start a new project.")
            connection.execute("UPDATE authoring_projects SET payload = %s, updated_at = %s WHERE id = %s AND owner = %s", (payload, project.updated_at, project.id, project.owner))
        return project

    def recover_interrupted(self) -> int:
        if self._runner is None:
            raise AuthoringError(503, "Recovery requires the exclusive authoring runner lease.")
        recovered = 0
        with self._connection() as connection:
            rows = connection.execute("SELECT id, payload FROM authoring_projects FOR UPDATE").fetchall()
            for identifier, payload in rows:
                project = self._decode(payload)
                if not project.operation_id and not any(run.active for run in project.executions):
                    continue
                project.status = "interrupted"
                project.error = "Interrupted by a service restart. Completed authoring stages were retained. Any deployment requires resource reconciliation before retry."
                project.operation_id = project.operation_kind = None
                project.updated_at = timestamp()
                for run in project.executions:
                    if run.active:
                        run.status = "interrupted"
                        run.error = run.error or project.error
                        run.finished_at = project.updated_at
                connection.execute("UPDATE authoring_projects SET payload = %s, updated_at = %s WHERE id = %s", (project.model_dump_json(), project.updated_at, identifier))
                recovered += 1
        return recovered
