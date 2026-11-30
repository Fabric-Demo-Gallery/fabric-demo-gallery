import asyncio
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_authoring import approved_project, architecture, package_for
from test_authoring_runtime import CAPACITY, ready_project

from app.authoring import DemoPackage
from app.authoring_build import (
    GeneratedData,
    PackageBuilder,
    check_python,
    validate_artifacts,
    validate_generated_data,
)
from app.authoring_store import ProjectStore
from app.config import Settings, get_settings
from app.fabric_client import FabricError
from app.routers import authoring


class AuthoringApiTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = ProjectStore(Path(temporary.name) / "projects.sqlite3")
        self.owner = "a" * 64
        self.app = FastAPI()
        self.app.include_router(authoring.router)
        self.app.dependency_overrides[authoring.require_authoring_owner] = lambda: self.owner
        self.app.dependency_overrides[authoring.get_store] = lambda: self.store
        self.app.dependency_overrides[get_settings] = lambda: Settings(_env_file=None, authoring_enabled=True)
        limiter = patch.object(authoring, "consume_limit", new=AsyncMock())
        limiter.start()
        self.addCleanup(limiter.stop)

    def reviewed(self):
        project = self.store.create(self.owner, "Show shipment quality")
        return self.store.update(self.owner, project.id, lambda saved: saved.publish_architecture(saved.operation_id, architecture(), "Initial", ["architect"]))

    def test_project_responses_hide_owner_and_checkpoints(self):
        project = self.reviewed()
        with TestClient(self.app) as client:
            response = client.get(f"/api/authoring/projects/{project.id}")
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json()["can_deploy"])
            self.assertNotIn("owner", response.json())
            self.assertNotIn("checkpoints", response.json())
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.app.dependency_overrides[authoring.require_authoring_owner] = lambda: "b" * 64
            self.assertEqual(client.get(f"/api/authoring/projects/{project.id}").status_code, 404)

    def test_approval_is_persisted_before_builder_runs(self):
        project = self.reviewed()
        started = threading.Event()
        observations = []

        async def prepare(instance, snapshot):
            saved = self.store.get(self.owner, project.id)
            observations.append((saved.approval.revision, saved.status, saved.current.fingerprint))
            started.set()

        with patch.object(PackageBuilder, "run", new=prepare), TestClient(self.app) as client:
            response = client.post(f"/api/authoring/projects/{project.id}/approve", json={"revision": 1, "fingerprint": project.current.fingerprint})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["status"], "preparing")
            self.assertTrue(started.wait(3))
        self.assertEqual(observations, [(1, "preparing", project.current.fingerprint)])

    def test_stale_approval_and_direct_deployment_are_rejected(self):
        project = self.reviewed()
        with patch.object(PackageBuilder, "run", new=AsyncMock()) as builder, TestClient(self.app) as client:
            response = client.post(f"/api/authoring/projects/{project.id}/approve", json={"revision": 1, "fingerprint": "f" * 64})
            self.assertEqual(response.status_code, 409)
            builder.assert_not_called()
            response = client.post(f"/api/authoring/projects/{project.id}/deploy", json={
                "revision": 1, "fingerprint": project.current.fingerprint, "build_id": "not-approved",
                "package_fingerprint": "a" * 64, "workspace_name": "Test", "capacity_id": "unused",
            })
            self.assertEqual(response.status_code, 409)
            self.assertEqual(client.get(f"/api/authoring/projects/{project.id}/package").status_code, 409)

    def test_validation_errors_never_echo_submitted_values(self):
        with TestClient(self.app) as client:
            response = client.post("/api/authoring/projects", json={"brief": "token=secret-test", "owner": self.owner})
            self.assertEqual(response.status_code, 422)
            self.assertNotIn("secret-test", response.text)
            response = client.post("/api/authoring/projects", content="x" * 64001, headers={"Content-Type": "application/json"})
            self.assertEqual(response.status_code, 413)

    def test_disabled_feature_is_unavailable_before_authentication(self):
        self.app.dependency_overrides.pop(authoring.require_authoring_owner)
        self.app.dependency_overrides[get_settings] = lambda: Settings(_env_file=None, authoring_enabled=False)
        with patch.object(authoring, "require_fabby_user", new=AsyncMock()) as authenticate, TestClient(self.app) as client:
            self.assertEqual(client.get("/api/authoring/projects").status_code, 404)
            authenticate.assert_not_called()

    def test_production_requires_complete_services_and_respects_owner_allowlist(self):
        from test_authoring_sandbox import ENDPOINT, RESOURCE
        self.app.dependency_overrides.pop(authoring.require_authoring_owner)
        async def authenticated(request):
            request.state.fabby_user_hash = self.owner
        with patch.object(authoring, "is_production", return_value=True), patch.object(authoring, "require_fabby_user", new=authenticated), TestClient(self.app) as client:
            self.assertEqual(client.get("/api/authoring/projects").status_code, 503)
            settings = Settings(
                _env_file=None, authoring_enabled=True,
                authoring_database_url="postgresql://identity@database.example/authoring?sslmode=verify-full",
                authoring_database_managed_identity_client_id=CAPACITY,
                authoring_session_pool_endpoint=ENDPOINT, authoring_session_pool_resource_id=RESOURCE,
                authoring_sandbox_managed_identity_client_id=CAPACITY,
                authoring_allowed_owners=[self.owner],
                fabby_azure_openai_endpoint="https://model.openai.azure.com/", fabby_azure_openai_deployment="test",
            )
            self.app.dependency_overrides[get_settings] = lambda: settings
            self.assertEqual(client.get("/api/authoring/projects").status_code, 200)
            settings.authoring_allowed_owners = ["b" * 64]
            self.assertEqual(client.get("/api/authoring/projects").status_code, 403)

    def test_production_storage_cannot_fall_back_to_sqlite(self):
        with self.assertRaisesRegex(Exception, "cannot use local SQLite"):
            authoring.project_store("", production=True)

    def test_readiness_is_operator_only_and_does_not_require_feature_enablement(self):
        settings = Settings(_env_file=None, authoring_enabled=False)
        self.app.dependency_overrides[get_settings] = lambda: settings
        async def authenticated(request):
            request.state.fabby_user_hash = self.owner
        sandbox = AsyncMock(return_value=GeneratedData.model_validate({"tables": [{"name": "readiness", "columns": [{"name": "value", "type": "long"}], "rows": [{"value": 1}]}]}))
        with patch.object(authoring, "require_fabby_user", new=authenticated), patch.object(authoring, "require_production_configuration"), patch.object(authoring, "get_store", return_value=self.store), patch.object(authoring, "SessionSandbox", return_value=sandbox), patch("app.authoring_runtime._managed_client", new=AsyncMock(side_effect=AssertionError("Readiness must not access Fabric"))) as managed, patch.object(authoring, "FabricClient", side_effect=AssertionError("Readiness must not access Fabric")) as fabric, TestClient(self.app) as http:
            self.assertEqual(http.post("/api/authoring/readiness", json={}).status_code, 404)
            settings.authoring_allowed_owners = ["b" * 64]
            self.assertEqual(http.post("/api/authoring/readiness", json={}).status_code, 403)
            settings.authoring_allowed_owners = [self.owner]
            result = http.post("/api/authoring/readiness", json={})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["fabric_access"], "not_required")
            self.assertFalse(result.json()["authoring_enabled"])
            sandbox.assert_awaited_once()
            managed.assert_not_awaited()
            fabric.assert_not_called()
            self.assertNotIn("workspace", sandbox.await_args.args[0])

    def test_preparation_ignores_legacy_fabric_validation_settings(self):
        project = self.reviewed()
        def prepare(saved):
            saved.approve(saved.current.number, saved.current.fingerprint)
            saved.begin_preparation()
        project = self.store.update(self.owner, project.id, prepare)
        settings = Settings(_env_file=None, authoring_validation_enabled=True)
        with patch.object(authoring, "AuthoringModel") as model, patch.object(authoring, "PackageBuilder") as builder, patch("app.authoring_runtime._managed_client", new=AsyncMock(side_effect=AssertionError("Preparation must not access Fabric"))) as managed, patch.object(authoring, "FabricClient", side_effect=AssertionError("Preparation must not access Fabric")) as fabric:
            builder.return_value.run = AsyncMock()
            asyncio.run(authoring.run_operation(self.store, project, settings))
            builder.assert_called_once_with(self.store, model.return_value, settings.authoring_sandbox_image, data_executor=None)
            builder.return_value.run.assert_awaited_once_with(project)
            managed.assert_not_awaited()
            fabric.assert_not_called()

    def test_readiness_reports_failed_stage_without_private_exception_details(self):
        settings = Settings(_env_file=None, authoring_enabled=False, authoring_allowed_owners=[self.owner])
        self.app.dependency_overrides[get_settings] = lambda: settings
        async def authenticated(request):
            request.state.fabby_user_hash = self.owner
        private = "private-database-credential-must-not-appear"
        for stage in ("database", "isolated execution"):
            failure = ModuleNotFoundError(private)
            with self.subTest(stage=stage), patch.object(authoring, "require_fabby_user", new=authenticated), patch.object(authoring, "require_production_configuration"), patch.object(authoring, "get_store", side_effect=failure if stage == "database" else None, return_value=self.store), patch.object(authoring, "SessionSandbox", return_value=AsyncMock(side_effect=failure)), TestClient(self.app) as client:
                response = client.post("/api/authoring/readiness", json={})
                self.assertEqual(response.status_code, 503)
                self.assertIn(stage, response.json()["detail"])
                self.assertIn("ModuleNotFoundError", response.json()["detail"])
                self.assertNotIn(private, response.text)

    def test_failed_operation_does_not_relabel_completed_progress(self):
        from app.authoring import AgentProgress, AuthoringError
        project = self.reviewed()

        def prepare(saved):
            saved.approve(saved.current.number, saved.current.fingerprint)
            saved.begin_preparation()
            saved.progress = [
                AgentProgress(role="data", status="running", detail="Started data"),
                AgentProgress(role="data", status="completed", detail="Data complete"),
                AgentProgress(role="notebook", status="running", detail="Started notebook"),
            ]

        project = self.store.update(self.owner, project.id, prepare)
        with patch.object(authoring, "AuthoringModel"), patch.object(authoring.PackageBuilder, "run", new=AsyncMock(side_effect=AuthoringError(422, "Notebook failed"))):
            asyncio.run(authoring.run_operation(self.store, project, Settings(_env_file=None)))
        saved = self.store.get(self.owner, project.id)
        self.assertEqual([entry.status for entry in saved.progress], ["running", "completed", "failed"])
        self.assertEqual(saved.progress[1].detail, "Data complete")
        self.assertEqual(saved.status, "failed")

    def test_deploy_pins_once_and_duplicate_click_returns_existing_job(self):
        prepared = ready_project()
        created = self.store.create(self.owner, prepared.brief)

        def prepared_state(saved):
            for name in ("revisions", "approval", "builds", "executions", "status", "operation_id", "operation_kind"):
                setattr(saved, name, getattr(prepared, name))

        project = self.store.update(self.owner, created.id, prepared_state)
        job_id = str(uuid4())
        body = {"revision": 1, "fingerprint": project.current.fingerprint,
                "build_id": project.builds[-1].id, "package_fingerprint": project.builds[-1].fingerprint,
                "workspace_name": "Test deployment", "capacity_id": CAPACITY}
        with patch.object(authoring, "FabricClient"), patch.object(authoring, "get_user_id", return_value="verified-user"), \
             patch.object(authoring, "job_store") as jobs, patch.object(authoring, "run_deployment", new=AsyncMock()) as deploy, \
             TestClient(self.app) as client:
            jobs.create_job.return_value = SimpleNamespace(job_id=job_id)
            headers = {"Authorization": "Bearer local-test-token", "X-Storage-Token": "local-test-storage"}
            first = client.post(f"/api/authoring/projects/{project.id}/deploy", json=body, headers=headers)
            second = client.post(f"/api/authoring/projects/{project.id}/deploy", json=body, headers=headers)
            self.assertEqual(first.status_code, 200, first.text)
            self.assertEqual(second.json(), {"job_id": job_id})
            jobs.create_job.assert_called_once()
            deploy.assert_called_once()
            conflict = client.post(f"/api/authoring/projects/{project.id}/deploy", json={**body, "workspace_name": "Other"}, headers=headers)
            self.assertEqual(conflict.status_code, 409)

    def test_prepared_package_is_ready_without_fabric_execution(self):
        from test_authoring import passed_checks
        project = approved_project()
        project.begin_preparation()
        checks = [check for check in passed_checks() if check.name != "execution"]
        project.publish_build(project.operation_id, package_for(project), checks)
        self.assertTrue(project.can_deploy)
        self.assertEqual(project.executions, [])
        self.assertTrue(authoring.project_detail(project)["can_deploy"])

    def test_retry_reconciles_deleted_target_without_regenerating_or_deploying(self):
        prepared = ready_project()
        created = self.store.create(self.owner, prepared.brief)
        def failed_target(saved):
            for name in ("revisions", "approval", "builds", "executions", "status", "operation_id", "operation_kind"):
                setattr(saved, name, getattr(prepared, name))
            saved.begin_deployment(1, saved.current.fingerprint, saved.builds[-1].id, saved.builds[-1].fingerprint, "Failed target", CAPACITY, str(uuid4()))
            saved.executions[-1].workspace_id = str(uuid4())
            saved.executions[-1].workspace_owned = True
            saved.executions[-1].create_attempted = True
            saved.executions[-1].status = "failed"
            saved.status = "failed"
            saved.operation_id = saved.operation_kind = None
        project = self.store.update(self.owner, created.id, failed_target)
        fabric = SimpleNamespace(get_workspace=AsyncMock(), close=AsyncMock())
        with patch.object(authoring, "FabricClient", return_value=fabric), patch.object(PackageBuilder, "run", new=AsyncMock()) as build, TestClient(self.app) as client:
            url = f"/api/authoring/projects/{project.id}/retry"
            headers = {"Authorization": "Bearer local-test-token"}
            exists = client.post(url, json={}, headers=headers)
            self.assertEqual(exists.status_code, 409)
            fabric.get_workspace.side_effect = FabricError(404, "Not found")
            deleted = client.post(url, json={}, headers=headers)
            self.assertEqual(deleted.status_code, 200, deleted.text)
            self.assertTrue(deleted.json()["can_deploy"])
            self.assertIsNone(deleted.json()["deployment_job_id"])
            self.assertTrue(deleted.json()["executions"][-1]["cleaned"])
            build.assert_not_called()


class PackageValidationTests(unittest.TestCase):
    def test_generated_values_must_match_declared_types(self):
        for kind, value, valid in [
            ("long", 2005, True), ("long", "2005", False), ("long", True, False),
            ("bool", False, True), ("bool", "false", False), ("real", 1.5, True),
            ("real", float("inf"), False), ("datetime", "2026-10-02T12:00:00Z", True),
            ("datetime", "2026-10-02T12:00:00", False), ("datetime", "2005", False),
        ]:
            generated = GeneratedData.model_validate({"tables": [{"name": "events", "columns": [{"name": "value", "type": kind}], "rows": [{"value": value}]}]})
            with self.subTest(kind=kind, value=value):
                if valid:
                    validate_generated_data(generated)
                else:
                    with self.assertRaises(ValueError):
                        validate_generated_data(generated)

    def test_generators_cannot_depend_on_the_current_clock(self):
        with self.assertRaises(ValueError):
            check_python("import datetime\nprint(datetime.datetime.now())", generator=True)

    def test_missing_generator_and_item_code_fail_structure(self):
        project = approved_project()
        checks = validate_artifacts(project, package_for(project))
        self.assertEqual(next(check for check in checks if check.name == "structure").status, "failed")

    def test_notebook_syntax_and_unsafe_generator_are_rejected(self):
        project = approved_project()
        package = DemoPackage.model_validate({
            "architecture_fingerprint": project.current.fingerprint,
            "presenter_steps": ["Inspect outputs"],
            "artifacts": [
                {"path": "data/generate.py", "item_id": "", "kind": "python", "content": "import os\nos.system('echo unsafe')"},
                {"path": "notebooks/analysis.ipynb", "item_id": "analysis", "kind": "notebook", "content": '{"nbformat":4,"cells":[{"cell_type":"code","metadata":{"language":"python"},"source":["if :"]}]}'},
            ],
        })
        checks = {check.name: check for check in validate_artifacts(project, package)}
        self.assertEqual(checks["safety"].status, "failed")
        self.assertEqual(checks["syntax"].status, "failed")


if __name__ == "__main__":
    unittest.main()